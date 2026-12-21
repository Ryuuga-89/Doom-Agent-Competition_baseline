"""Trusted host CLI for a single Human match and restart recovery."""

import argparse
from dataclasses import asdict
import json
import os
from pathlib import Path
import signal
import stat

from vizdoom_battle.container_human import endpoints
from vizdoom_battle.lifecycle import ingress_phase, ingress_state as recorded_ingress, worker_state
from vizdoom_battle.match_config import MatchConfig, resolve_match
from vizdoom_battle.match_runtime import MatchRuntime, MatchState
from vizdoom_battle.orchestrator import recover_all
from vizdoom_battle.ownership import RecoveryUnverified, StateLock, job_ownership, recovery_jobs
from vizdoom_battle.participant_control import PreparationPolicy
from vizdoom_battle.sandbox import SandboxPolicy
from vizdoom_ingress import Ingress
from vizdoom_ingress.owner import Unverified
from vizdoom_ingress.recovery import revoke_routes


def state_paths(args, *, create=False):
    match_state, ingress_state = args.state_dir.absolute(), args.ingress_state.absolute()
    if match_state.is_relative_to(ingress_state) or ingress_state.is_relative_to(match_state):
        raise ValueError('match and ingress must use separate state directories')
    if create:
        match_state.mkdir(mode=0o700, parents=True, exist_ok=True)
    value = match_state.lstat()
    if (not stat.S_ISDIR(value.st_mode) or value.st_uid != os.getuid() or value.st_mode & 0o077
            or match_state.resolve() != match_state):
        raise ValueError('match state must be a private owned directory, not a symlink')
    return match_state, ingress_state


def run_match(args):
    match = MatchConfig.model_validate_json(args.config.read_text())
    resolve_match(match)
    if not match.human_slots:
        raise ValueError('this command requires a Human Game Profile')
    if args.join_fd < 3 or not (os.isatty(args.join_fd) or stat.S_ISFIFO(os.fstat(args.join_fd).st_mode)):
        raise ValueError('join-fd requires a separate private terminal or pipe')
    policy = SandboxPolicy.model_validate_json(args.policy.read_text()) if args.policy else None
    preparation = PreparationPolicy(seconds=args.prepare_seconds)
    match_state, ingress_state = state_paths(args, create=True)
    ingress = Ingress(ingress_state, args.origin, args.cert, args.key, match_state=match_state)
    with StateLock(match_state) as root:
        binding = root / 'lock'
        if binding.stat().st_size or any(path != binding for path in root.iterdir()):
            raise ValueError('a Human CLI run requires fresh match state')
        # Claim the pair before either Ingress or the Battle worker can create resources.
        with binding.open('w') as stream:
            stream.write(str(ingress_state) + '\n')
            stream.flush()
            os.fsync(stream.fileno())
        fd = os.open(root, os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    with os.fdopen(os.dup(args.join_fd), 'w') as join, \
            ingress:
        runtime = MatchRuntime(match, assets=args.assets, server_image=args.server_image,
                               state_dir=match_state, policy=policy, preparation=preparation,
                               human_image=args.human_image, ingress=ingress)
        previous = {sig: signal.signal(sig, lambda *_: runtime.stop()) for sig in (signal.SIGTERM, signal.SIGINT)}
        try:
            runtime.prepare()
            try:
                if runtime.status() == MatchState.WAITING_READY:
                    for slot in match.human_slots:
                        print(json.dumps(asdict(runtime.get_join_info(slot))), file=join, flush=True)
            except BaseException:
                runtime.stop()
                runtime.run()
                raise
            result = runtime.run()
        finally:
            for sig, handler in previous.items():
                signal.signal(sig, handler)
    print(result.model_dump_json())
    return 0 if result.completed else 1


def recover_match(args):
    report = {'status': 'failed', 'stage': 'ownership', 'recovered_jobs': 0, 'jobs': {}}
    jobs = report['jobs']

    def outcome(job, recovery):
        jobs[job] = {key: recovery[key] for key in ('containers_remaining', 'filesystem_remaining')}
        if not any(jobs[job].values()):
            report['recovered_jobs'] += 1
        if recovery.get('error'):
            jobs[job]['error'] = recovery['error']

    try:
        match_state, ingress_state = state_paths(args)
        with StateLock(match_state) as root:
            binding = (root / 'lock').read_text()
            if binding and binding != str(ingress_state) + '\n':
                raise ValueError('match state belongs to a different ingress state')
            match_id, web_sockets, route, phase = None, None, None, None
            directories = list(recovery_jobs(root))
            if len(directories) > 1:
                raise ValueError('Human CLI recovery requires a single-match state directory')
            for directory in directories:
                labels = job_ownership(directory)
                worker_state(directory, labels)
                route, phase = recorded_ingress(directory, labels)
                match_id = labels['vizdoom.match']
                jobs[directory.name] = {'containers_remaining': ['unverified'],
                                        'filesystem_remaining': [str(directory / 'resources')]
                                        if (directory / 'resources').exists() else []}
                if route is not None:
                    if route['state'] != str(ingress_state):
                        raise ValueError('match ownership record does not match the ingress state')
                    if phase != 'unregistered':
                        web_sockets = {slot: endpoints(directory, slot)[0] for slot in route.get('slots', [1])}
            report['stage'] = 'ingress'
            with revoke_routes(ingress_state, root, match_id, web_sockets,
                               known_unregistered=phase == 'unregistered') as revocation:
                report['ingress'] = revocation
                if phase in ('registering', 'revoked'):
                    ingress_phase(directory, route, 'revoked')
                report['stage'] = 'battle'
                recover_all(root, on_result=outcome)
        report.update(status='ok', stage='complete')
    except RecoveryUnverified as exc:
        if report['stage'] == 'ownership':
            report['stage'] = exc.step
        report['error'] = str(exc)
        jobs[exc.directory.name] = exc.report()
    except Exception as exc:
        report['error'] = str(exc)
        if report['stage'] == 'ingress':
            report['ingress'] = {'state': str(args.ingress_state), 'remaining': 'unverified'}
            if isinstance(exc, Unverified):
                report['ingress'].update(step=exc.step, targets=exc.targets)
    print(json.dumps(report))
    return int(report['status'] != 'ok')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    common = argparse.ArgumentParser(add_help=False)
    for name in ('state-dir', 'ingress-state'):
        common.add_argument('--' + name, type=Path, required=True)
    commands = parser.add_subparsers(dest='command', required=True)
    run = commands.add_parser('run', parents=[common])
    for name in ('config', 'assets', 'cert', 'key'):
        run.add_argument('--' + name, type=Path, required=True)
    run.add_argument('--origin', required=True)
    run.add_argument('--server-image', required=True)
    run.add_argument('--human-image', required=True)
    run.add_argument('--join-fd', type=int, required=True)
    run.add_argument('--prepare-seconds', type=float, default=120.)
    run.add_argument('--policy', type=Path)
    recover = commands.add_parser('recover', parents=[common])
    # Old recovery invocations remain accepted; recovery does not use TLS settings.
    recover.add_argument('--origin', help=argparse.SUPPRESS)
    recover.add_argument('--cert', help=argparse.SUPPRESS)
    recover.add_argument('--key', help=argparse.SUPPRESS)
    run.set_defaults(handler=run_match)
    recover.set_defaults(handler=recover_match)
    args = parser.parse_args()
    raise SystemExit(args.handler(args))


if __name__ == '__main__':
    main()

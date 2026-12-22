"""Host FIFO scheduler with process isolation, durable ownership and restart recovery."""

import argparse
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
from threading import current_thread, main_thread
import time
import uuid

from pydantic import Field, model_validator

from vizdoom_battle.container_human import HumanLaunch
from vizdoom_battle.lifecycle import (PROTOCOL, admit_worker, close_worker, ingress_phase,
                                      permit_worker, worker_lock, worker_state)
from vizdoom_battle.match_config import MatchConfig, resolve_match
from vizdoom_battle.ownership import StateLock, atomic_json, process_identity, recover_job
from vizdoom_battle.ownership import RUNTIME, RecoveryUnverified, job_ownership, recovery_jobs, sync_directory
from vizdoom_battle.participant_control import ParticipantState, PreparationPolicy
from vizdoom_battle.profiles import COMPETITION_AI_VS_AI, StrictModel
from vizdoom_battle.results import formal_result
from vizdoom_battle.sandbox import SandboxPolicy, fail_cleanup, game_completed, run_match, validate_web_human_socket


class Job(StrictModel):
    match: MatchConfig
    policy: SandboxPolicy = SandboxPolicy()
    web_human_socket: str | None = None
    human_launch: HumanLaunch | None = None

    def reservation(self):
        humans = len(self.match.human_slots)
        ai = len(self.match.participants) - humans
        # The trusted Human host process has an admission reservation, separate from Docker cgroup limits.
        return 2 + ai * self.policy.cpus + humans, 1024**3 + ai * self.policy.memory + humans * 512 * 1024**2

    @model_validator(mode='after')
    def valid_match(self):
        profile = resolve_match(self.match)
        if (self.match.sandbox_policy.id, self.match.sandbox_policy.version) != (self.policy.id, self.policy.version):
            raise ValueError('unknown SandboxPolicy reference')
        wall_limit = self.policy.wall_limit(profile)
        if profile.pacing == 'realtime' and wall_limit < profile.rules.episode_timeout / profile.rules.ticrate + 60:
            raise ValueError('Realtime wall_seconds requires nominal duration plus 60 seconds')
        if self.human_launch is None:
            validate_web_human_socket(self.match, self.web_human_socket)
        elif not self.match.human_slots or self.web_human_socket is not None:
            raise ValueError('container Human requires Human slots and exclusive launch settings')
        return self


class Limits(StrictModel):
    max_concurrent: int = Field(default=2, ge=1, le=128)
    cpus: float = Field(default=8., gt=0, allow_inf_nan=False)
    memory: int = Field(default=4 * 1024**3, ge=1024**3)


def fits(job, active, limits):
    cpu, memory = job.reservation()
    reservations = [j.reservation() for j in active]
    return (len(active) < limits.max_concurrent and
            cpu + sum(c for c, _ in reservations) <= limits.cpus + 1e-9 and
            memory + sum(m for _, m in reservations) <= limits.memory)


def worker(directory):
    directory = Path(directory)
    labels = job_ownership(directory)
    admission, _ = worker_state(directory, labels)
    with worker_lock(directory, admission['lock_ino']):
        if sys.stdin.read(2) != 'go':
            return
        record, identity = worker_state(directory, labels)
        # Recovery may have closed the job while a delayed worker was waiting.
        if record['state'] != 'permitted' or identity != process_identity(os.getpid()):
            return
        run_worker(directory)
        close_worker(directory, labels[RUNTIME], record)


def run_worker(directory):
    request = json.loads((directory / 'request.json').read_text())
    job = Job.model_validate(request['job'])
    def ready(names):
        atomic_json(directory / 'ready.json', {'containers': names, 'at': time.time()})
    try:
        preparation = request.get('preparation')
        result = run_match(job.match, Path(request['assets']), request['server_image'],
                           policy=job.policy, on_started=ready, state_dir=directory,
                           web_human_socket=job.web_human_socket,
                           human_launch=job.human_launch,
                           prepared_images=request.get('prepared_images'),
                           preparation=PreparationPolicy.model_validate(preparation) if preparation is not None else None)
    except Exception as exc:
        result = {'completed': False, 'reason': 'runtime_error', 'failure_class': 'runtime_error',
                  'error': type(exc).__name__, 'detail': str(exc)[:1000]}
    atomic_json(directory / 'result.json', result)


def participant_snapshot(directory, *, stopping=False):
    path = directory / 'participants.json'
    if not path.exists():
        return None
    snapshot = json.loads(path.read_text())
    if stopping:
        for item in snapshot:
            if item['state'] != ParticipantState.FAILED:
                item['state'] = ParticipantState.STOPPING
        atomic_json(path, snapshot)
    return snapshot


def publish_recovered_evaluation(root, *, recovery_finished):
    """Restore a single-card result from the durable job checkpoint."""
    output = root / 'evaluation.json'
    try:
        output.lstat()
    except FileNotFoundError:
        pass
    else:
        return
    jobs = list(recovery_jobs(root))
    if len(jobs) != 1:
        return
    directory = jobs[0]
    job_ownership(directory)
    job = Job.model_validate(json.loads((directory / 'request.json').read_text())['job'])
    if resolve_match(job.match) != COMPETITION_AI_VS_AI:
        return
    result_path = directory / 'result.json'
    result = json.loads(result_path.read_text()) if result_path.exists() else {}
    execution = result.get('execution') or {}
    if not game_completed(result) and not (
            recovery_finished and (execution.get('participant_failures') or execution.get('match_started') is True)):
        return
    if not recovery_finished and not result.get('recovery'):
        result['recovery'] = {'containers_remaining': ['unverified'],
                              'filesystem_remaining': [str(directory / 'resources')]}
    formal = formal_result(job.match, result).model_dump(mode='json')
    atomic_json(output, {'schema_version': 1, 'results': {job.match.match_id: formal}})


def recover_all(root, *, on_result=None):
    outcomes = {}
    for directory in recovery_jobs(root):
        recovery = recover_job(directory)
        if on_result is not None:
            on_result(directory.name, recovery)
        participant_snapshot(directory, stopping=True)
        outcomes[directory.name] = recovery
        incomplete = bool(recovery['containers_remaining'] or recovery['filesystem_remaining'])
        result_path = directory / 'result.json'
        has_result = result_path.exists()
        if has_result or not incomplete:
            result = json.loads(result_path.read_text()) if has_result else {
                'completed': False, 'reason': 'orchestrator_restart', 'failure_class': 'interrupted'}
            if not incomplete:
                request = json.loads((directory / 'request.json').read_text())['job']['match']
                result.update({k: request[k] for k in ('match_id', 'seed', 'participants')})
            result['recovery'] = recovery
            atomic_json(result_path, result)
        if incomplete:
            detail = f": {recovery['error']}" if recovery.get('error') else ''
            raise RuntimeError(f'incomplete recovery: {directory.name}{detail}')
    return outcomes


class CleanupError(RuntimeError):
    """The host failed and could not verify removal of all owned resources."""


def _recover_worker(directory):
    try:
        return recover_job(directory)
    except RecoveryUnverified as exc:
        return exc.report()
    except Exception as exc:
        return {'containers_remaining': ['unverified'],
                'filesystem_remaining': [str(directory / 'resources')], 'error': str(exc)[:1000]}


def validate_state_path(state_dir):
    if len(str(Path(state_dir).absolute() / 'jobs' / ('f' * 32) / 'resources/0/uds/agent.sock').encode()) >= 104:
        raise ValueError('state directory path is too long for UDS; use a short private path')


def run_batch(jobs, assets, server_image, state_dir, *, limits=None, prepared_images=None,
              stop_requested=None, on_event=None, preparation=None, run_requested=None, on_participants=None,
              human_routes=None):
    """Finite FIFO queue, also used by MatchRuntime for one prepared job in a fresh root."""
    limits = limits or Limits()
    jobs = [Job.model_validate(job) for job in jobs]
    if len({j.match.match_id for j in jobs}) != len(jobs):
        raise ValueError('duplicate match ID in batch')
    web_sockets = [j.web_human_socket for j in jobs if j.web_human_socket is not None]
    if len(set(web_sockets)) != len(web_sockets):
        raise ValueError('each Web Human job requires a dedicated Gateway socket')
    if any(not fits(j, [], limits) for j in jobs):
        raise ValueError('job exceeds total CPU/RAM budget')
    if prepared_images is not None and len(jobs) != 1:
        raise ValueError('prepared images require a single job')
    automatic_start = preparation is not None and prepared_images is None and run_requested is None
    if automatic_start and any(job.match.human_slots for job in jobs):
        raise ValueError('automatic synchronized starts are for AI matches')
    if preparation is not None and not automatic_start and (prepared_images is None or run_requested is None):
        raise ValueError('synchronized start requires both prepared images and a start request')
    if preparation is None and any(job.policy.wall_buffer_seconds is not None for job in jobs):
        raise ValueError('a calculated wall limit requires separate preparation')
    if any(j.human_launch is not None for j in jobs) and (human_routes is None or preparation is None
            or len(jobs) != 1 or preparation.legacy_slots):
        raise ValueError('container Human requires single-match synchronized start and ingress')
    if not any(job.human_launch is not None for job in jobs):
        validate_state_path(state_dir)
    with StateLock(state_dir) as root:
        if prepared_images is not None and any(p.name != 'lock' for p in root.iterdir()):
            raise ValueError('MatchRuntime requires a fresh state directory')
        recovered = recover_all(root)
        (root / 'jobs').mkdir(exist_ok=True)
        owner_file = root / 'owner.json'
        if not owner_file.exists():
            atomic_json(owner_file, {'id': uuid.uuid4().hex})
        owner = json.loads(owner_file.read_text())['id']
        queue, active, outcomes, events = list(jobs), {}, {}, []
        stopping = False
        admission_blocked = False
        def interrupt(signum, frame):
            nonlocal stopping
            stopping = True
        def cancelled():
            return stopping or (stop_requested is not None and stop_requested.is_set())
        previous = ({s: signal.signal(s, interrupt) for s in (signal.SIGTERM, signal.SIGINT)}
                    if current_thread() is main_thread() else {})
        def event(job, state, **extra):
            record = {'match_id': job.match.match_id, 'state': state, 'at': time.time(), **extra}
            events.append(record)
            with (root / 'events.jsonl').open('a') as stream:
                stream.write(json.dumps(record) + '\n')
            atomic_json(root / 'status.json', {'queued': [j.match.match_id for j in queue],
                        'active': [v['job'].match.match_id for v in active.values()],
                        'finished': list(outcomes), 'stopping': cancelled(), 'updated_at': time.time()})
            if on_event is not None:
                on_event(state)

        def participant_status(value, *, stopping=False):
            snapshot = participant_snapshot(value['directory'], stopping=stopping)
            if snapshot is not None and snapshot != value.get('participants'):
                value['participants'] = snapshot
                if on_participants is not None:
                    on_participants(snapshot)

        def recover(value):
            directory = value['directory']
            if human_routes is not None:
                try:
                    human_routes.close()
                except Exception:
                    return {'containers_remaining': ['unverified_ingress'],
                            'filesystem_remaining': [str(directory / 'resources')]}
            return _recover_worker(directory)

        try:
            for job in queue:
                event(job, 'queued')
            while queue or active:
                stop_now = cancelled()
                if stop_now or admission_blocked:
                    while queue:
                        job = queue.pop(0)
                        outcomes[job.match.match_id] = {'completed': False,
                            'reason': 'cancelled' if stop_now else 'budget_held_for_cleanup',
                            'failure_class': 'interrupted' if stop_now else 'cleanup_error'}
                        event(job, 'cancelled')
                if stop_now:
                    for value in active.values():
                        if not value.get('cancelled') and value['process'].poll() is None:
                            value['process'].terminate()
                            value['cancelled'] = True
                            value['deadline'] = min(value['deadline'], time.monotonic() + 15)
                while queue and not cancelled() and not admission_blocked and fits(queue[0], [v['job'] for v in active.values()], limits):
                    job = queue.pop(0)
                    token = uuid.uuid4().hex
                    directory = root / 'jobs' / token
                    admitting = root / f'.admitting-{token}'
                    admitting.mkdir(mode=0o700)
                    request = {PROTOCOL: 1, 'job': job.model_dump(mode='json'), 'assets': str(Path(assets).resolve()),
                               'server_image': server_image}
                    if prepared_images is not None:
                        request['prepared_images'] = prepared_images
                    if preparation is not None:
                        request['preparation'] = preparation.model_dump(mode='json')
                    atomic_json(admitting / 'request.json', request)
                    runtime = f'vz-{token}-server'
                    atomic_json(admitting / 'ownership.json', {'labels': {
                        'vizdoom.owner': owner, 'vizdoom.match': job.match.match_id,
                        'vizdoom.runtime': runtime}})
                    admit_worker(admitting, runtime)
                    if human_routes is not None:
                        ingress_phase(admitting, human_routes.binding, 'unregistered')
                    # Publish both ledgers together before any worker can be spawned.
                    admitting.rename(directory)
                    sync_directory(directory.parent)
                    sync_directory(root)
                    log = (directory / 'worker.log').open('w')
                    try:
                        process = subprocess.Popen([sys.executable, '-m', 'vizdoom_battle.orchestrator', '--worker', str(directory)],
                                                   stdin=subprocess.PIPE, stdout=log, stderr=log, start_new_session=True)
                    finally:
                        log.close()
                    active[token] = {'job': job, 'directory': directory, 'process': process,
                                     'deadline': time.monotonic() + (
                                         preparation.seconds if preparation is not None else job.policy.wall_seconds
                                     ) + 120, 'wall_limit': job.policy.wall_limit(resolve_match(job.match)),
                                     'ready': False}
                    identity = process_identity(process.pid)
                    atomic_json(directory / 'worker.json', identity)
                    event(job, 'preparing' if preparation is not None else 'starting', reservation=job.reservation())
                    try:
                        with process.stdin:
                            if cancelled():
                                active[token]['cancelled'] = True
                            elif identity is not None:
                                permit_worker(directory, identity)
                                process.stdin.write(b'go')
                    except BrokenPipeError:
                        # The worker may fail before receiving the start handshake.
                        pass
                for token, value in list(active.items()):
                    process, directory, job = value['process'], value['directory'], value['job']
                    if preparation is not None:
                        participant_status(value)
                        prepared = directory / 'prepared.json'
                        if (not value.get('prepared') and not value.get('ingress_error') and prepared.exists()
                                and not cancelled() and process.poll() is None):
                            try:
                                if human_routes is not None:
                                    human_routes.open(directory, json.loads(prepared.read_text())['human_containers'])
                            except Exception:
                                value['ingress_error'] = True
                            else:
                                value['prepared'] = True
                                if resolve_match(job.match) == COMPETITION_AI_VS_AI:
                                    value['deadline'] = time.monotonic() + preparation.seconds + 60
                                event(job, 'prepared')
                        if human_routes is not None:
                            if human_routes.ingress.failed:
                                value['ingress_error'] = True
                            elif value.get('prepared') and not cancelled() and not human_routes.active():
                                # Give the worker a polling interval to report a participant exit itself.
                                lost = value.setdefault('route_lost_at', time.monotonic())
                                if process.poll() is None and time.monotonic() - lost >= 1:
                                    value['ingress_error'] = True
                        if value.get('ingress_error') and process.poll() is None and not value.get('ingress_stopped'):
                            process.terminate()
                            value['ingress_stopped'] = True
                            value['deadline'] = min(value['deadline'], time.monotonic() + 15)
                        start_requested = value.get('prepared') if automatic_start else run_requested.is_set()
                        if (not cancelled() and not value.get('ingress_error') and start_requested
                                and not value.get('run_requested')
                                and process.poll() is None):
                            atomic_json(directory / 'run.requested', {})
                            value['run_requested'] = True
                        if not value.get('starting') and (directory / 'starting.json').exists():
                            value['starting'] = True
                            if not value.get('cancelled'):
                                startup_budget = (preparation.seconds if resolve_match(job.match) == COMPETITION_AI_VS_AI
                                                  else job.policy.startup_seconds)
                                value['deadline'] = time.monotonic() + startup_budget + 60
                            event(job, 'starting')
                    if not value['ready'] and (directory / 'ready.json').exists():
                        value['ready'] = True
                        if preparation is not None and not value.get('cancelled'):
                            value['deadline'] = time.monotonic() + value['wall_limit'] + 60
                        event(job, 'running')
                    if process.poll() is None and time.monotonic() >= value['deadline']:
                        process.kill()
                        process.wait(timeout=5)
                    if process.poll() is not None:
                        event(job, 'cleaning')
                        recovery = recover(value)
                        if preparation is not None:
                            participant_status(value, stopping=True)
                        path = directory / 'result.json'
                        result = json.loads(path.read_text()) if path.exists() else {
                            'completed': False, 'reason': 'worker_crash', 'failure_class': 'worker_crash'}
                        if (prepared_images is not None and value.get('cancelled') and not result['completed']
                                and result.get('reason') != 'cleanup_error'):
                            result.update(winner_slot=None, reason='cancelled', failure_class='interrupted')
                        if value.get('ingress_error'):
                            result.update(completed=False, winner_slot=None, reason='ingress_error',
                                          failure_class='ingress_error', failure={'phase': 'ingress', 'type': 'ingress_error'})
                        result['recovery'] = recovery
                        if 'runtime' in result and (job.human_launch is not None
                                or resolve_match(job.match) == COMPETITION_AI_VS_AI):
                            result['runtime'].update({k: recovery[k] for k in
                                ('states', 'logs', 'containers_remaining', 'filesystem_remaining') if k in recovery})
                            if recovery.get('recording'):
                                result.setdefault('recording', {}).update(
                                    **recovery['recording'], partial=not result['completed'])
                        if recovery['containers_remaining'] or recovery['filesystem_remaining']:
                            fail_cleanup(result, 'cleanup_error')
                            # Do not release an unaccounted reservation or launch queued work.
                            admission_blocked = True
                        result['match_id'] = job.match.match_id
                        result['seed'] = job.match.seed
                        result['participants'] = [p.model_dump(mode='json') for p in job.match.participants]
                        atomic_json(path, result)
                        outcomes[job.match.match_id] = result
                        del active[token]
                        event(job, 'succeeded' if result['completed'] else 'failed')
                if active:
                    time.sleep(.1)
            report = {'schema_version': 1, 'limits': limits.model_dump(), 'results': outcomes,
                      'events': events, 'recovered': recovered}
            atomic_json(root / 'batch.json', report)
            return report
        except BaseException:
            # Unexpected host errors also stop only this batch's recorded workers.
            incomplete = admission_blocked
            for value in active.values():
                process = value['process']
                try:
                    if process.poll() is None:
                        process.terminate()
                        try:
                            process.wait(timeout=15)
                        except subprocess.TimeoutExpired:
                            process.kill()
                            process.wait(timeout=5)
                except Exception:
                    # PID-verified recovery below can still stop the recorded worker.
                    pass
                recovery = recover(value)
                incomplete |= bool(recovery['containers_remaining'] or recovery['filesystem_remaining'])
            if incomplete:
                raise CleanupError(f'incomplete recovery: {root}')
            raise
        finally:
            for s, handler in previous.items():
                signal.signal(s, handler)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--worker', type=Path, help=argparse.SUPPRESS)
    parser.add_argument('--state-dir', type=Path)
    parser.add_argument('--recover', action='store_true')
    parser.add_argument('--batch', type=Path, help='JSON array of host jobs with match and policy')
    parser.add_argument('--assets', type=Path)
    parser.add_argument('--server-image')
    parser.add_argument('--limits', type=Path)
    args = parser.parse_args()
    if args.worker:
        worker(args.worker)
        return
    if args.state_dir is None:
        parser.error('--state-dir is required')
    if args.recover:
        try:
            with StateLock(args.state_dir) as root:
                recovery_finished = False
                try:
                    recovered = recover_all(root)
                    recovery_finished = True
                finally:
                    publish_recovered_evaluation(root, recovery_finished=recovery_finished)
                print(json.dumps(recovered))
        except RecoveryUnverified as exc:
            print(json.dumps({'status': 'failed', 'stage': exc.step,
                              'jobs': {exc.directory.name: exc.report()}}))
            raise SystemExit(1) from None
        return
    if not all((args.batch, args.assets, args.server_image)):
        parser.error('--batch, --assets and --server-image are required')
    limits = Limits.model_validate_json(args.limits.read_text()) if args.limits else Limits()
    report = run_batch(json.loads(args.batch.read_text()), args.assets, args.server_image, args.state_dir, limits=limits)
    raise SystemExit(0 if all(r['completed'] for r in report['results'].values()) else 1)


if __name__ == '__main__':
    main()

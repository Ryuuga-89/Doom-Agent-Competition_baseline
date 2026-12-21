"""Run the #65 match lifecycle with real Docker, ViZDoom and Headless Chromium."""

import argparse
import asyncio
from contextlib import AsyncExitStack, nullcontext
from errno import EADDRINUSE
import json
import os
from pathlib import Path
import platform
import signal
import socket
import ssl
import subprocess
import sys
from tempfile import TemporaryDirectory, mkdtemp
from time import monotonic
from uuid import uuid4

import httpx

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'ingress/src'))

from vizdoom_battle.match_config import MatchConfig
from vizdoom_battle.match_runtime import MatchRuntime, MatchState
from vizdoom_battle.lifecycle import INGRESS, WORKER
from vizdoom_battle.ownership import atomic_json
from vizdoom_battle.participant_control import ParticipantState, PreparationPolicy
from vizdoom_battle.profiles import STANDARD_PROFILES
from vizdoom_battle.sandbox import docker, inspect
from vizdoom_ingress import Ingress
from vizdoom_ingress.owner import LABEL, owner_names
from validate_recovery_ownership import recover_battle


async def until(predicate, seconds=15):
    async with asyncio.timeout(seconds):
        while not predicate():
            await asyncio.sleep(.05)


class Browser:
    async def __aenter__(self):
        self.process = await asyncio.create_subprocess_exec(
            'node', str(Path(__file__).with_name('waiting_browser.mjs')),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
        return self

    async def __aexit__(self, *_):
        if self.process.returncode is None:
            self.process.stdin.close()
            try:
                await asyncio.wait_for(self.process.wait(), 3)
            except TimeoutError:
                self.process.kill()
                await self.process.wait()

    async def send(self, payload, event):
        self.process.stdin.write(json.dumps(payload).encode() + b'\n')
        await self.process.stdin.drain()
        async with asyncio.timeout(20):
            line = await self.process.stdout.readline()
        assert line, f'Chromium exited before {event}'
        response = json.loads(line)
        assert response['event'] == event, response
        return response

    async def join(self, info):
        return await self.send({'url': info.url, 'invite': info.invite}, 'ready')

    async def command(self, op):
        return await self.send({'op': op}, 'done' if op == 'finish' else op)


def containers(match_id):
    ids = docker('ps', '-aq', '--no-trunc', '--filter', f'label=vizdoom.match={match_id}').splitlines()
    return [inspect(container_id) for container_id in ids]


def container_evidence(record):
    flags = record['HostConfig']
    return {'id': record['Id'], 'name': record['Name'], 'image': record['Image'],
            'user': record['Config']['User'], 'running': record['State']['Running'],
            'network': flags['NetworkMode'], 'read_only': flags['ReadonlyRootfs'],
            'cpu_nanos': flags['NanoCpus'], 'memory_bytes': flags['Memory'], 'pids': flags['PidsLimit'],
            'no_new_privileges': flags['SecurityOpt'], 'cap_drop': flags['CapDrop'],
            'mounts': {m['Destination']: m['RW'] for m in record['Mounts']}}


def assert_actions(result, exercise):
    path = Path(result.recording['path'])
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    human = [row for row in rows if row['kind'] == 'actions' and row['slot'] == 1]
    profile = STANDARD_PROFILES.resolve('duel-human-vs-ai', '1.0.0')
    buttons = profile.io_for(1).action.buttons
    pressed = {button for row in human for button, pressed in zip(buttons, row['action']['buttons']) if pressed}
    assert {'move_forward', 'move_backward', 'move_left', 'move_right', 'attack'} <= pressed, pressed
    assert any(row['action']['turn_delta'] for row in human)
    assert any(row['action']['weapon'] == 2 for row in human)
    neutral = []
    for tic in (exercise['blurred_tic'], exercise['disconnected_tic']):
        observed = [row['action'] for row in human if tic + 3 <= row['tic'] <= tic + 7]
        assert observed and all(not any(action['buttons']) and action['turn_delta'] == 0
                                and action['weapon'] == 0 for action in observed), observed
        neutral.append(len(observed))
    return {'human_action_records': len(human), 'buttons': sorted(pressed),
            'turn_actions': sum(bool(row['action']['turn_delta']) for row in human),
            'weapon_actions': sum(row['action']['weapon'] == 2 for row in human), 'neutral_windows': neutral}


async def restart_recovery(root, origin, cert, key, tls, raw, args):
    """Restart the host CLI while its old TLS inputs and port are unavailable."""
    state, match_state = root / 'crash-ingress', root / 'crash-match'
    match_id = 'host-crash-' + uuid4().hex[:12]
    match_file = root / 'crash-match.json'
    atomic_json(match_file, raw | {'match_id': match_id})
    operator = [sys.executable, str(Path(__file__).with_name('run_human_match.py'))]
    paths = ['--state-dir', str(match_state), '--ingress-state', str(state)]
    env = os.environ | {'PYTHONPATH': os.pathsep.join(str(ROOT / part) for part in ('battle/src', 'ingress/src'))}

    def recover(state_paths=paths):
        result = subprocess.run([*operator, 'recover', *state_paths], env=env, check=False, timeout=60,
                                stdout=subprocess.PIPE, text=True)
        return result.returncode, json.loads(result.stdout)

    read_fd, write_fd = os.pipe()
    with os.fdopen(read_fd) as join_pipe:
        try:
            child = await asyncio.create_subprocess_exec(
                *operator, 'run', *paths, '--config', str(match_file), '--assets', str(args.assets),
                '--server-image', args.server_image, '--human-image', args.human_image, '--origin', origin,
                '--cert', str(cert), '--key', str(key), '--join-fd', str(write_fd), env=env,
                pass_fds=(write_fd,), stdout=asyncio.subprocess.DEVNULL)
        finally:
            os.close(write_fd)
        try:
            line = await asyncio.wait_for(asyncio.to_thread(join_pipe.readline), 20)
            if not line:
                raise RuntimeError(f'host CLI exited before publishing a route; inspect {match_state}')
            data = json.loads(line)
            async with Browser() as browser:
                ready = await browser.send({'url': data['url'], 'invite': data['invite']}, 'ready')
                frame = await browser.command('frame')
                original = {record['Id'] for record in containers(match_id)}
                assert len(original) == 3 and frame['canvas_verified']
                sockets = list(match_state.glob('jobs/*/resources/**/*.sock'))
                assert sockets and all(path.is_socket() for path in sockets)
                child.kill()
                assert await child.wait() == -signal.SIGKILL
                directory = next(match_state.glob('jobs/*/ingress.json')).parent
                marker = state / 'routes' / f'{match_id}-1' / 'active'

                def verify_hold(step, unavailable):
                    direct_code, direct = recover_battle(match_state)
                    human_code, human = recover()
                    assert direct_code == human_code == 1
                    assert direct['stage'] == human['stage'] == step
                    for report in (direct, human):
                        assert str(unavailable) in report['jobs'][directory.name]['unverified'], report
                    assert marker.exists() and {record['Id'] for record in containers(match_id)} == original
                    return {'battle': direct, 'human': human}

                route = directory / 'ingress.json'
                saved_route = route.with_suffix('.held')
                route.rename(saved_route)
                try:
                    route_hold = verify_hold('ingress', route)
                finally:
                    saved_route.rename(route)
                direct_code, direct = recover_battle(match_state)
                assert direct_code == 1 and direct['stage'] == 'ingress'
                assert str(directory / INGRESS) in direct['jobs'][directory.name]['unverified']

                identity = directory / 'worker.json'
                identity.rename(identity.with_suffix('.held'))
                lifecycle = directory / WORKER
                saved_lifecycle = lifecycle.with_suffix('.held')
                lifecycle.rename(saved_lifecycle)
                try:
                    worker_hold = verify_hold('worker', lifecycle)
                finally:
                    saved_lifecycle.rename(lifecycle)
                await browser.command('closed')
                await browser.command('finish')

            wrong = ['--state-dir', str(match_state), '--ingress-state', str(root / 'other-ingress')]
            wrong_code, wrong_report = recover(wrong)
            assert wrong_code == 1 and wrong_report['stage'] == 'ownership'
            assert {record['Id'] for record in containers(match_id)} == original

            # The crashed owner's relay/edge lease has ended. Occupy the original port
            # while removing TLS inputs from their original paths.
            saved_cert, saved_key = cert.with_suffix('.offline'), key.with_suffix('.offline')
            cert.rename(saved_cert)
            key.rename(saved_key)
            try:
                with socket.socket() as blocker:
                    blocker.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)

                    def claim_port():
                        try:
                            blocker.bind(('127.0.0.1', int(origin.rsplit(':', 1)[1])))
                        except OSError as exc:
                            if exc.errno != EADDRINUSE:
                                raise
                            return False
                        return True

                    await until(claim_port)
                    blocker.listen()
                    code, first = recover()
                    retry_code, retry = recover()
                    assert code == retry_code == 0 and first['recovered_jobs'] == retry['recovered_jobs'] == 1
                    assert all(not any(job.values()) for report in (first, retry) for job in report['jobs'].values())
            finally:
                saved_cert.rename(cert)
                saved_key.rename(key)
            assert not containers(match_id)
            assert recover_battle(match_state)[0] == 0
            assert json.loads((directory / INGRESS).read_text())['phase'] == 'revoked'
            route.rename(saved_route)
            try:
                direct_code, revoked_direct = recover_battle(match_state)
                human_code, revoked_human = recover()
                assert direct_code == human_code == 1
                for report in (revoked_direct, revoked_human):
                    assert report['stage'] == 'ingress'
                    assert report['jobs'][directory.name]['unverified'] == [str(route)]
            finally:
                saved_route.rename(route)
            assert not list(match_state.glob('jobs/*/resources'))
            assert not list(state.glob('routes/*'))
            assert (state / 'used' / match_id).exists()
            owner, _, _ = owner_names(state)
            assert not docker('ps', '-aq', '--filter', f'label={LABEL}={owner}')
            assert not docker('network', 'ls', '-q', '--filter', f'label={LABEL}={owner}')
            with Ingress(state, origin, cert, key):
                async with httpx.AsyncClient(verify=tls, trust_env=False, timeout=5) as http:
                    assert (await http.get(data['url'])).status_code == 404
            return {'host_sigkill': True, 'existing_wss_closed': True, 'recovery_interlock': True,
                    'wrong_state_exit': wrong_code, 'foreign_state_left_match_intact': True,
                    'port_occupied': True, 'tls_paths_unavailable': True, 'browser': ready['browser'],
                    'match_sockets_before': len(sockets),
                    'longest_socket_path_bytes': max(len(os.fsencode(path)) for path in sockets),
                    'stale_route_status': 404, 'containers_remaining': 0, 'resources_remaining': 0,
                    'first_recovery': first, 'repeat_recovery': retry,
                    'missing_ingress_record': route_hold, 'missing_worker_proofs': worker_hold,
                    'missing_revoked_ingress_record': {'battle': revoked_direct, 'human': revoked_human},
                    'recovery_with_worker_backup': True, 'battle_retry_after_revocation': True}
        finally:
            if child.returncode is None:
                child.kill()
                await child.wait()
            if (state / 'match-state').exists():
                code, report = recover()
                assert code == 0, report


async def main(args):
    report = {'status': 'FAIL', 'git_sha': subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip(),
              'python': platform.python_version(), 'docker': docker('version', '--format', '{{.Server.Version}}'),
              'mode': args.mode, 'cases': {}}
    args.output.parent.mkdir(exist_ok=True, parents=True)
    match_file = ROOT / 'docs/examples/match-duel-human-vs-ai.json'
    raw = json.loads(match_file.read_text())
    raw['sandbox_policy']['id'] = 'default-cpu'
    raw['participants'][0]['image'] = args.ai_image
    raw['recording'].update(actions=True, events=True)
    work = (nullcontext(mkdtemp(prefix='recovery-', dir=args.output.resolve().parent))
            if args.mode == 'recovery' else TemporaryDirectory(prefix='v65-', dir='/tmp'))
    with work as temp:
        root = Path(temp)
        cert, key = root / 'cert.pem', root / 'key.pem'
        subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                        '-subj', '/CN=127.0.0.1', '-addext', 'subjectAltName=IP:127.0.0.1',
                        '-keyout', str(key), '-out', str(cert)], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            origin = f'https://127.0.0.1:{sock.getsockname()[1]}'
        tls = ssl.create_default_context(cafile=str(cert))
        runtimes = []
        state = root / 'ingress'

        async def stop_runtimes():
            for runtime, _, _ in runtimes:
                runtime.stop()
            for runtime, _, _ in runtimes:
                await until(lambda: runtime.result() is not None, 90)

        try:
            if args.mode == 'recovery':
                report['cases']['host_restart_recovery'] = await restart_recovery(
                    root, origin, cert, key, tls, raw, args)
                report['status'] = 'PASS'
                return
            async with AsyncExitStack() as stack:
                ingress = stack.enter_context(Ingress(state, origin, cert, key))
                stack.push_async_callback(stop_runtimes)
                async with httpx.AsyncClient(verify=tls, trust_env=False, timeout=5) as http:
                    async def prepare(case, seconds=600.):
                        match = MatchConfig.model_validate(raw | {'match_id': f'{case}-{uuid4().hex[:12]}'})
                        path = root / str(len(runtimes))
                        runtime = MatchRuntime(match, assets=args.assets, server_image=args.server_image, state_dir=path,
                                               human_image=args.human_image, ingress=ingress,
                                               preparation=PreparationPolicy(seconds=seconds))
                        runtimes.append((runtime, path, match.match_id))
                        await asyncio.to_thread(runtime.prepare)
                        assert runtime.status() == MatchState.WAITING_READY, runtime.result()
                        assert runtime.participant_states()[1] == ParticipantState.PREPARING
                        info = runtime.get_join_info()
                        records = containers(match.match_id)
                        assert len(records) == 2 and all(not r['Name'].endswith('-server') for r in records)
                        return runtime, path, info

                    async def recovered(path, info, result):
                        assert not containers(info.match_id)
                        assert not list(path.glob('jobs/*/resources'))
                        assert all(route.match_id != info.match_id for route in ingress.routes())
                        try:
                            http_after = (await http.get(info.url)).status_code
                            assert http_after == 404
                        except httpx.ConnectError:
                            assert ingress.failed
                            http_after = 'connection_refused'
                        assert not result.cleanup['recovery']['containers_remaining']
                        assert not result.cleanup['recovery']['filesystem_remaining']
                        return {'reason': result.reason, 'failure_class': result.failure_class,
                                'game_tics': result.game_tics, 'cleanup': result.cleanup,
                                'http_after_recovery': http_after}

                    async def run_browser(case, mode):
                        runtime, path, info = await prepare(case)
                        outcome = report['cases'][case] = {'match_id': info.match_id}
                        async with Browser() as browser:
                            headers = {'Origin': origin, 'Authorization': 'Bearer deliberately-invalid'}
                            assert (await http.post(info.url + 'api/session', headers=headers)).status_code == 401
                            outcome['ready'] = await browser.join(info)
                            await until(lambda: runtime.participant_states()[1] == ParticipantState.READY)
                            assert len(containers(info.match_id)) == 2
                            outcome['server_absent_before_start'] = True
                            if mode == 'ready_loss':
                                await browser.command('disconnect')
                                await until(lambda: runtime.result() is not None)
                                result = runtime.result()
                                assert result.reason == 'participant_disconnected'
                                assert 'starting' not in (path / 'events.jsonl').read_text()
                            elif mode == 'stop_prepare':
                                runtime.stop()
                                result = await asyncio.to_thread(runtime.run)
                                assert result.reason == 'cancelled'
                            else:
                                run = asyncio.create_task(asyncio.to_thread(runtime.run))
                                outcome['frame'] = await browser.command('frame')
                                records = containers(info.match_id)
                                assert len(records) == 3 and all(r['State']['Running'] for r in records)
                                outcome['docker_inspect'] = [container_evidence(r) for r in records]
                                human = next(r for r in records if r['Config']['User'] == '21002:22002')
                                assert container_evidence(human)['mounts'] == {
                                    '/run/vizdoom': False, '/run/vizdoom-prepare': False, '/web': True, '/join': True}
                                if mode in ('full', 'exercise'):
                                    outcome['exercise'] = await browser.command('exercise')
                                    assert outcome['exercise']['generation'] > outcome['exercise']['previous_generation']
                                if mode == 'full':
                                    print('full: real engine started and browser controls verified', flush=True)
                                    try:
                                        samples = outcome['playback_samples'] = []
                                        async with asyncio.timeout(330):
                                            while not run.done():
                                                done, _ = await asyncio.wait((run,), timeout=20)
                                                if not done:
                                                    sample = await browser.command('sample')
                                                    # A verified completion can overlap the final sample and route removal.
                                                    if sample['status'].get('phase') == 'running':
                                                        assert sample['status']['operation_ready'], sample
                                                    samples.append(sample)
                                            result = await run
                                    except BaseException:
                                        runtime.stop()
                                        await run
                                        raise
                                    assert result.completed and result.reason == 'time_limit' and result.game_tics == 8400, result
                                    outcome['browser_end'] = await browser.command('sample')
                                    outcome['actions'] = assert_actions(result, outcome['exercise'])
                                    outcome['match_result'] = result.model_dump(mode='json')
                                else:
                                    expected = {'server': 'server_crash', 'ai': 'agent_crash', 'human': 'agent_crash',
                                                'worker': 'worker_crash', 'ingress': 'ingress_error'}
                                    if mode in ('server', 'ai', 'human'):
                                        suffix = {'server': '-server', 'ai': '-a', 'human': '-b'}[mode]
                                        victim = next(r for r in records if r['Name'].endswith(suffix))
                                        docker('kill', victim['Id'])
                                    elif mode == 'worker':
                                        worker = json.loads(next(path.glob('jobs/*/worker.json')).read_text())
                                        os.kill(worker['pid'], signal.SIGKILL)
                                    elif mode == 'ingress':
                                        docker('kill', inspect(ingress.edge)['Id'])
                                    else:
                                        runtime.stop()
                                    result = await run
                                    assert not result.completed and result.failure_class == expected.get(mode, 'interrupted'), result
                                    if mode in ('ai', 'human'):
                                        assert result.failure['slot'] == (0 if mode == 'ai' else 1), result
                                    if mode == 'exercise':
                                        outcome['actions'] = assert_actions(result, outcome['exercise'])
                            if mode != 'ready_loss':
                                outcome['wss_revocation'] = await browser.command('closed')
                            await browser.command('finish')
                        outcome.update(await recovered(path, info, result))
                        return info

                    if args.mode == 'faults':
                        runtime, path, info = await prepare('unjoined', seconds=7.)
                        headers = {'Origin': origin, 'Authorization': 'Bearer deliberately-invalid'}
                        assert (await http.post(info.url + 'api/session', headers=headers)).status_code == 401
                        result = await asyncio.to_thread(runtime.run)
                        assert result.reason == 'prepare_timeout' and not result.game_tics
                        report['cases']['unjoined'] = await recovered(path, info, result)
                        survivor, survivor_path, survivor_info = await prepare('survivor')
                        async with Browser() as browser:
                            initial = await browser.join(survivor_info)
                            previous = initial
                            survivor_ids = {r['Id'] for r in containers(survivor_info.match_id)}
                            for mode in ('ready_loss', 'stop_prepare', 'stop_run', 'worker', 'ai', 'human', 'server'):
                                print(mode, flush=True)
                                info = await run_browser(mode, mode)
                                assert info.match_id != survivor_info.match_id and info.invite != survivor_info.invite
                                assert {r['Id'] for r in containers(survivor_info.match_id)} == survivor_ids
                                sample = await browser.command('sample')
                                assert sample['generation'] == initial['generation'] and sample['closes'] == 0
                                assert sample['acks'] > previous['acks'] and sample['status']['operation_ready']
                                previous = sample
                            survivor.stop()
                            result = await asyncio.to_thread(survivor.run)
                            await browser.command('closed')
                            await browser.command('finish')
                            report['cases']['survivor'] = (await recovered(survivor_path, survivor_info, result)) | {
                                'ids_unchanged': True, 'initial_acks': initial['acks'], 'final_acks': previous['acks'],
                                'generation_unchanged': True}
                        stale = await run_browser('ingress', 'ingress')
                    else:
                        await run_browser(args.mode, 'exercise' if args.mode == 'smoke' else 'full')
            if args.mode == 'faults':
                with Ingress(state, origin, cert, key) as restarted:
                    assert not restarted.routes()
                    async with httpx.AsyncClient(verify=tls, trust_env=False, timeout=5) as http:
                        assert (await http.get(stale.url)).status_code == 404
                    assert (state / 'used' / stale.match_id).exists()
                    report['cases']['ingress_restart'] = {'stale_route_status': 404, 'used_id_preserved': True}
                print('host crash and recovery', flush=True)
                report['cases']['host_restart_recovery'] = await restart_recovery(
                    root, origin, cert, key, tls, raw, args)
            report['status'] = 'PASS'
        finally:
            if report['status'] == 'FAIL':
                report['diagnostics'] = {}
                for runtime, path, match_id in runtimes:
                    result = runtime.result()
                    details = {'reason': result.reason, 'failure_class': result.failure_class, 'failure': result.failure}
                    for result_file in path.glob('jobs/*/result.json'):
                        worker = json.loads(result_file.read_text())
                        details.update(detail=worker.get('detail'), cleanup=worker.get('cleanup'),
                                       runtime_logs=worker.get('runtime', {}).get('logs'))
                    report['diagnostics'][match_id] = details
            for case in report['cases'].values():
                if 'match_result' in case:
                    recording = case['match_result']['recording']
                    if 'path' in recording:
                        recording['path'] = str(Path(recording['path']).relative_to(root))
            atomic_json(args.output, report)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--assets', type=Path, default=ROOT / 'battle/artifacts/scenario')
    parser.add_argument('--server-image', default='vizdoom-battle:issue65')
    parser.add_argument('--ai-image', default='vizdoom-random-agent:issue65')
    parser.add_argument('--human-image', default='vizdoom-human-agent:issue65')
    parser.add_argument('--mode', choices=('smoke', 'full', 'faults', 'recovery'), required=True)
    parser.add_argument('--output', type=Path, required=True)
    asyncio.run(main(parser.parse_args()))

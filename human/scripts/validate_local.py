"""Issue #63 harness: real isolated Human container, local TLS-to-UDS relay, public I/O fixture.

Not MatchRuntime integration and not an Internet ingress. No listener binds outside loopback.
"""

import argparse
import asyncio
from contextlib import suppress
import json
import os
from pathlib import Path
import platform
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
from time import monotonic, sleep
import uuid

import httpx
from websockets.asyncio.client import unix_connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

from vizdoom_battle.agent_session import ServerSession
from vizdoom_battle.game_io import PublicObservation
from vizdoom_battle.participant_control import ParticipantControl, ParticipantState, PreparationError
from vizdoom_battle.profiles import HUMAN_VS_AI
from vizdoom_battle.sandbox import SandboxPolicy, docker, inspect, verify
from vizdoom_battle.transport import Connection


async def until(predicate, seconds=15):
    async with asyncio.timeout(seconds):
        while not (value := predicate()):
            await asyncio.sleep(.01)
        return value


class Fixture:
    def __init__(self, path, match_id):
        self.listener = socket.socket(socket.AF_UNIX)
        self.listener.bind(str(path))
        path.chmod(0o666)
        self.listener.listen(1)
        self.listener.settimeout(20)
        self.match_id = match_id
        self.stopped = threading.Event()
        self.started = threading.Event()
        self.actions = []
        self.error = None
        self.reason = None
        self.session = None

    def run(self):
        try:
            peer, _ = self.listener.accept()
            with peer:
                self.session = ServerSession(Connection(peer, 3), self.match_id, HUMAN_VS_AI, 1)
                requirements = self.session.initialize()
                assert requirements.agent_profile_id == 'web-human'
                self.session.reset()
                self.started.set()
                io = HUMAN_VS_AI.io_for(1)
                measurements = tuple((f.name, False if f.dtype == 'bool' else max(f.minimum, 0))
                                     for f in io.observation.measurements)
                tic = 0
                while not self.stopped.is_set():
                    observation = PublicObservation(tic, bytes([42]) * (640 * 480 * 3), measurements)
                    reply = self.session.exchange(observation)
                    assert reply.accepted
                    self.actions.append((monotonic(), reply.action.to_payload()))
                    tic += 1
                    sleep(1 / 35)
                self.session.finish('time_limit')
                self.reason = 'time_limit'
        except Exception as exc:
            self.error = type(exc).__name__
        finally:
            if self.session:
                self.session.close()

    def close(self):
        self.stopped.set()
        if self.session:
            self.session.close()
        self.listener.close()


async def relay(reader, writer, path):
    upstream = None
    tasks = []
    try:
        remote, upstream = await asyncio.open_unix_connection(path)
        async def copy(source, target):
            while chunk := await source.read(65536):
                target.write(chunk)
                await target.drain()
        tasks = [asyncio.create_task(copy(reader, upstream)), asyncio.create_task(copy(remote, writer))]
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    except (OSError, ssl.SSLError):
        pass
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        writer.close()
        if upstream:
            upstream.close()


async def rejected_ws(path, uri, origin, cookie=None, payload=None):
    try:
        async with unix_connect(path, uri=uri, origin=origin,
                                additional_headers={'Cookie': cookie} if cookie else {}) as ws:
            if payload is not None:
                await ws.recv()
                await ws.send(payload)
                await ws.recv()
                raise AssertionError('invalid payload accepted')
            raise AssertionError('unauthorized connection accepted')
    except InvalidStatus as exc:
        assert exc.response.status_code == 403
    except ConnectionClosed as exc:
        assert payload is not None and exc.code in (1008, 1009)


async def case(mode, args, root):
    match_id = f'v63-{uuid.uuid4().hex[:12]}'
    name = match_id + '-human'
    for part in ('web', 'join', 'game'):
        (root / part).mkdir(mode=0o777)
        (root / part).chmod(0o777)  # Only this container; host parent stays 0700.
    web_path, join_path = root / 'web/web.sock', root / 'join/join.sock'
    game_path = root / 'game/agent.sock'
    cert, key = root / 'cert.pem', root / 'key.pem'
    subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                    '-subj', '/CN=localhost', '-keyout', str(key), '-out', str(cert)],
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(cert, key)
    relay_tasks = set()
    async def connection(reader, writer):
        task = asyncio.current_task()
        relay_tasks.add(task)
        try: await relay(reader, writer, web_path)
        finally: relay_tasks.discard(task)
    proxy = await asyncio.start_server(connection, '127.0.0.1', 0, ssl=tls)
    port = proxy.sockets[0].getsockname()[1]
    origin = f'https://127.0.0.1:{port}'
    policy = SandboxPolicy(memory=512 * 1024**2, pids=64)
    result = {'status': 'FAIL', 'mode': mode}
    fixture = Fixture(game_path, match_id)
    game_task = browser = None
    secrets = []
    with ParticipantControl(1, root / 'prepare') as preparation:
        mounts = [(str(root / part), target, writable) for part, target, writable in (
            ('web', '/web', True), ('join', '/join', True), ('game', '/game', False),
            ('prepare', '/prepare', False))]
        command = ['create', '--pull', 'never', '--name', name, '--label', f'vizdoom.validation={match_id}',
                   *policy.flags(21002, 22002), '-e', 'VIZDOOM_PREPARE_SOCKET=/prepare/control.sock']
        for source, target, writable in mounts:
            command += ['--mount', f'type=bind,src={source},dst={target},readonly={str(not writable).lower()}']
        command += [args.image, '--socket', '/game/agent.sock', '--web-socket', '/web/web.sock',
                    '--join-socket', '/join/join.sock', '--match-id', match_id, '--slot', '1',
                    '--trusted-uid', str(os.getuid()), '--origin', origin,
                    '--prepare-seconds', '1' if mode == 'prepare_timeout' else '25',
                    '--invite-seconds', '1' if mode == 'invite_expired' else '30',
                    '--session-seconds', '2' if mode == 'session_expired' else '120']
        try:
            docker(*command)
            record = inspect(name)
            verify(record, policy, 21002, 22002, mounts)
            result['isolation'] = {'network': 'none', 'user': record['Config']['User'],
                'read_only': True, 'cap_drop': record['HostConfig']['CapDrop'],
                'cpus': policy.cpus, 'memory': policy.memory, 'pids': policy.pids,
                'ports': record['HostConfig']['PortBindings'],
                'mounts': [{'target': target, 'writable': writable} for _, target, writable in mounts]}
            docker('start', name)
            await until(lambda: web_path.exists() and join_path.exists())
            probe = json.loads(docker('exec', name, 'python', '-c',
                "import json,os; from pathlib import Path; "
                "print(json.dumps({'uid':os.getuid(),'status':Path('/proc/self/status').read_text(),"
                "'interfaces':os.listdir('/sys/class/net'),'docker_socket':Path('/var/run/docker.sock').exists()}))"))
            assert probe['uid'] == 21002 and probe['interfaces'] == ['lo'] and not probe['docker_socket']
            assert 'CapEff:\t0000000000000000' in probe['status'] and 'NoNewPrivs:\t1' in probe['status']
            result['isolation']['effective_uid_caps_network_verified'] = True
            def prepared():
                preparation.poll()
                return preparation.peer is not None
            await until(prepared)
            reader, writer = await asyncio.open_unix_connection(join_path)
            writer.write(b'JOIN 1\n')
            await writer.drain()
            join = json.loads(await reader.readline())
            writer.close()
            await writer.wait_closed()
            assert join['match_id'] == match_id and join['slot'] == 1
            secrets.append(join['invite'])
            http_origin = origin.replace('https:', 'http:')
            base = f'/matches/{match_id}/slots/1'
            transport = httpx.AsyncHTTPTransport(uds=str(web_path))
            async with httpx.AsyncClient(transport=transport, base_url=http_origin,
                                         headers={'origin': origin}) as http:
                assert (await http.get(base + '/')).status_code == 200
                assert (await http.get(base + '/api/status')).status_code == 401
                uri = http_origin.replace('http:', 'ws:') + base + '/ws/control'
                await rejected_ws(web_path, uri, origin)
                if mode == 'browser':
                    browser = await asyncio.create_subprocess_exec('node', str(Path(__file__).with_name('browser.mjs')),
                        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
                    browser.stdin.write(json.dumps(join).encode() + b'\n')
                    await browser.stdin.drain()
                    stages = []
                    mark = monotonic()
                    async with asyncio.timeout(90):
                        async for raw in browser.stdout:
                            event = json.loads(raw)
                            if 'stage' not in event:
                                result['browser'] = event
                                browser.stdin.close()
                                continue
                            stage = event['stage']
                            print(f'  browser: {stage}', flush=True)
                            stages.append(stage)
                            if stage == 'connected_not_ready':
                                preparation.poll()
                                assert preparation.state == ParticipantState.PREPARING and not fixture.started.is_set()
                            elif stage == 'ready':
                                def ready():
                                    preparation.poll()
                                    return preparation.state == ParticipantState.READY
                                await until(ready)
                                preparation.start()
                                game_task = asyncio.create_task(asyncio.to_thread(fixture.run))
                                await until(fixture.started.is_set)
                            elif stage == 'slow_frames':
                                assert not game_task.done()
                            elif stage == 'finish':
                                fixture.stopped.set()
                                await game_task
                                assert fixture.reason == 'time_limit' and fixture.error is None
                            else:
                                predicates = {'forward': lambda a: a['buttons'][0], 'backward': lambda a: a['buttons'][1],
                                    'left': lambda a: a['buttons'][2], 'right': lambda a: a['buttons'][3],
                                    'attack': lambda a: a['buttons'][4], 'mouse_attack': lambda a: a['buttons'][4],
                                    'speed': lambda a: a['buttons'][5], 'use': lambda a: a['buttons'][6],
                                    'before_blur': lambda a: a['buttons'][0], 'before_reconnect': lambda a: a['buttons'][0],
                                    'turn': lambda a: a['turn_delta'] != 0}
                                if stage.startswith('weapon'):
                                    predicate = lambda a: a['weapon'] == int(stage[-1])
                                elif stage.startswith('neutral') or stage == 'resume_neutral':
                                    await asyncio.sleep(.12)
                                    cutoff = monotonic()
                                    await asyncio.sleep(.1)
                                    fresh = [a for at, a in fixture.actions if at >= cutoff]
                                    assert fresh and all(not any(a['buttons']) and a['weapon'] == 0 and a['turn_delta'] == 0 for a in fresh), stage
                                    predicate = None
                                else: predicate = predicates[stage]
                                if predicate:
                                    await until(lambda: any(predicate(a) for at, a in fixture.actions if at >= mark), 4)
                            mark = monotonic()
                            browser.stdin.write(b'{}\n')
                            await browser.stdin.drain()
                        code = await browser.wait()
                        errors = (await browser.stderr.read()).decode()
                        for secret in secrets: errors = errors.replace(secret, '[REDACTED]')
                        assert code == 0, errors
                    assert result['browser']['status'] == 'PASS'
                    result.update(stages=stages, actions=len(fixture.actions), game_io='public UDS v1')
                else:
                    if mode == 'invite_expired':
                        await asyncio.sleep(1.1)
                        assert (await http.post(base + '/api/session', headers={'authorization': 'Bearer ' + join['invite']})).status_code == 401
                        docker('stop', '-t', '4', name)
                    elif mode in ('prepare_timeout', 'prepare_disconnect'):
                        if mode == 'prepare_disconnect':
                            preparation.peer.close()
                            preparation.peer = None
                        await until(lambda: not inspect(name)['State']['Running'], 10)
                        assert inspect(name)['State']['ExitCode'] == 1
                    else:
                        auth = {'authorization': 'Bearer ' + join['invite']}
                        assert (await http.post(base + '/api/session', headers=auth | {'origin': 'https://evil.test'})).status_code == 403
                        for other in ('/matches/other/slots/1', f'/matches/{match_id}/slots/0'):
                            assert (await http.post(other + '/api/session', headers=auth)).status_code == 404
                        response = await http.post(base + '/api/session', headers=auth)
                        assert response.status_code == 201
                        cookie = response.headers['set-cookie'].split(';', 1)[0]
                        secrets.append(cookie.split('=', 1)[1])
                        assert all(s in response.headers['set-cookie'] for s in ('Secure', 'HttpOnly', 'SameSite=strict'))
                        assert (await http.post(base + '/api/session', headers=auth)).status_code == 401
                        if mode == 'security':
                            pending = []
                            try:
                                # An HTTP keep-alive connection already occupies one slot.
                                for _ in range(20):
                                    pending.append(await asyncio.open_unix_connection(web_path))
                                async with asyncio.timeout(1):
                                    try: closed = await pending[-1][0].read(1)
                                    except ConnectionResetError: closed = b''
                                    assert closed == b''
                                result['pre_auth_connection_cap'] = 'PASS'
                            finally:
                                for _, pending_writer in pending: pending_writer.close()
                                await asyncio.gather(*(w.wait_closed() for _, w in pending), return_exceptions=True)
                        await rejected_ws(web_path, uri, 'https://evil.test', cookie)
                        await rejected_ws(web_path, uri + '?token=forbidden', origin, cookie)
                        await rejected_ws(web_path, uri, origin, cookie, 'x' * 1025)
                        async with unix_connect(web_path, uri=uri, origin=origin, additional_headers={'Cookie': cookie}) as control:
                            generation = json.loads(await control.recv())['generation']
                            await rejected_ws(web_path, uri, origin, cookie)
                            if mode == 'session_expired':
                                await asyncio.sleep(2.2)
                                with suppress(ConnectionClosed): await control.recv()
                                await rejected_ws(web_path, uri, origin, cookie)
                            elif mode in ('readiness_lost', 'idle_timeout', 'terminate'):
                                frames_uri = uri.removesuffix('control') + 'frames'
                                async with unix_connect(web_path, uri=frames_uri, origin=origin,
                                                        additional_headers={'Cookie': cookie}) as frames:
                                    seq = 0
                                    async def heartbeat():
                                        nonlocal seq
                                        while True:
                                            seq += 1
                                            await control.send(json.dumps(dict(generation=generation, seq=seq, active=True,
                                                keys=['w'], attack=False, dx=0., weapon=0)))
                                            await control.recv()
                                            await asyncio.sleep(.02)
                                    heart = asyncio.create_task(heartbeat())
                                    try:
                                        def ready():
                                            preparation.poll()
                                            return preparation.state == ParticipantState.READY
                                        await until(ready)
                                        if mode == 'readiness_lost':
                                            await frames.close()
                                            def failed():
                                                try: preparation.poll()
                                                except PreparationError: return True
                                                return False
                                            await until(failed)
                                        else:
                                            preparation.start()
                                            game_task = asyncio.create_task(asyncio.to_thread(fixture.run))
                                            await until(fixture.started.is_set)
                                            await until(lambda: any(a['buttons'][0] for _, a in fixture.actions))
                                            if mode == 'terminate':
                                                docker('stop', '-t', '4', name)
                                            else:
                                                start = monotonic()
                                                heart.cancel()
                                                await asyncio.gather(heart, return_exceptions=True)
                                                # Close clears held W immediately; last active input starts the 5s clock.
                                                await control.close()
                                                await game_task
                                                elapsed = monotonic() - start
                                                assert 4.5 <= elapsed <= 6.5, elapsed
                                                assert fixture.error is not None
                                                assert all(not any(a['buttons']) for at, a in fixture.actions if at > start + .3)
                                                result['input_idle_seconds'] = round(elapsed, 3)
                                    finally:
                                        heart.cancel()
                                        await asyncio.gather(heart, return_exceptions=True)
                    if inspect(name)['State']['Running']:
                        docker('stop', '-t', '4', name)
            await until(lambda: not inspect(name)['State']['Running'], 10)
            result['exit_code'] = inspect(name)['State']['ExitCode']
            logs = docker('logs', name)
            assert not any(secret in logs for secret in secrets)
            assert not web_path.exists() and not join_path.exists(), 'owned endpoint leak'
            result['secrets_in_logs'] = False
            result['status'] = 'PASS'
        finally:
            fixture.close()
            if game_task:
                await asyncio.gather(game_task, return_exceptions=True)
            if browser and browser.returncode is None:
                browser.kill()
                await browser.wait()
            existing = docker('ps', '-aq', '--filter', f'name=^/{name}$')
            if existing:
                try:
                    if inspect(name)['State']['Running']:
                        docker('stop', '-t', '4', name)
                    # Keep Docker's constraint-warning guard for all non-log commands.
                    logged = subprocess.run(['docker', 'logs', name], capture_output=True, text=True, check=True)
                    logs = logged.stdout + logged.stderr
                    leaked = any(secret in logs for secret in secrets)
                    for secret in secrets: logs = logs.replace(secret, '[REDACTED]')
                    result['logs'] = logs
                finally:
                    docker('rm', '-f', name)
                assert not leaked
            proxy.close()
            await proxy.wait_closed()
            for task in tuple(relay_tasks): task.cancel()
            await asyncio.gather(*tuple(relay_tasks), return_exceptions=True)
            assert not docker('ps', '-aq', '--filter', f'label=vizdoom.validation={match_id}')
            result['cleanup'] = {'containers': 0, 'owned_web_sockets': int(web_path.exists()) + int(join_path.exists()),
                                 'relay_tasks': len(relay_tasks)}
    return result


async def main(args):
    report = {'status': 'FAIL', 'command': sys.argv, 'git_sha': subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip(),
              'environment': {'platform': platform.platform(), 'python': platform.python_version(),
                  'docker': docker('version', '--format', '{{.Server.Version}}'), 'node': subprocess.check_output(['node', '--version'], text=True).strip()},
              'image_id': inspect(args.image)['Id'], 'cases': {}, 'unverified': ['macOS Chrome', 'public ingress (#64)', 'MatchRuntime Human integration (#65)']}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    try:
        for mode in args.cases:
            print(f'validating {mode}', flush=True)
            with tempfile.TemporaryDirectory(prefix='v63-', dir='/tmp') as directory:
                report['cases'][mode] = await case(mode, args, Path(directory))
            report['cases'][mode]['cleanup']['temporary_tree_removed'] = not Path(directory).exists()
            args.output.write_text(json.dumps(report, indent=2) + '\n')
        report['status'] = 'PASS'
    finally:
        args.output.write_text(json.dumps(report, indent=2) + '\n')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--image', default='vizdoom-human-agent:issue63')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--cases', nargs='+', choices=('browser', 'security', 'prepare_timeout', 'prepare_disconnect', 'invite_expired',
        'session_expired', 'readiness_lost', 'idle_timeout', 'terminate'), default=['browser', 'security', 'prepare_timeout', 'prepare_disconnect',
        'invite_expired', 'session_expired', 'readiness_lost', 'idle_timeout', 'terminate'])
    asyncio.run(main(parser.parse_args()))

"""Real Docker + loopback HTTPS/WSS + Chromium. No public exposure or MatchRuntime integration.

Run with the Human locked environment; production ingress itself uses only stdlib.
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
from time import monotonic, sleep
import uuid

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / 'ingress/src'), str(ROOT / 'human/scripts')]
from vizdoom_ingress import Ingress
from vizdoom_ingress.owner import IMAGE
from validate_local import Fixture, until
from vizdoom_battle.agent_session import ServerSession
from vizdoom_battle.game_io import PublicObservation
from vizdoom_battle.participant_control import ParticipantControl, ParticipantState
from vizdoom_battle.profiles import HUMAN_VS_AI
from vizdoom_battle.sandbox import SandboxPolicy, docker, inspect, verify
from vizdoom_battle.transport import Connection
import httpx
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidStatus


class ColoredFixture(Fixture):
    def __init__(self, path, match_id, tint):
        super().__init__(path, match_id)
        self.tint = tint
        self.first_observation_delay = 0.

    def run(self):
        try:
            peer, _ = self.listener.accept()
            with peer:
                self.session = ServerSession(Connection(peer, 3), self.match_id, HUMAN_VS_AI, 1)
                assert self.session.initialize().agent_profile_id == 'web-human'
                self.session.reset()
                self.started.set()
                if self.stopped.wait(self.first_observation_delay):
                    return
                io = HUMAN_VS_AI.io_for(1)
                measurements = tuple((f.name, False if f.dtype == 'bool' else max(f.minimum, 0))
                                     for f in io.observation.measurements)
                tic = 0
                while not self.stopped.is_set():
                    reply = self.session.exchange(PublicObservation(tic, bytes([self.tint]) * (640 * 480 * 3), measurements))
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


class Human:
    def __init__(self, root, origin, image, tint=42, *, prepare_seconds=120, session_seconds=120):
        self.match = 'v64-' + uuid.uuid4().hex[:12]
        self.name = self.match + '-human'
        self.root = root
        self.origin = origin
        self.image = image
        self.tint = tint
        self.prepare_seconds, self.session_seconds = prepare_seconds, session_seconds
        self.web = root / 'web/web.sock'
        self.fixture = self.preparation = self.task = None
        self.secrets = []

    async def start(self):
        self.root.mkdir()
        for part in ('web', 'join', 'game'):
            (self.root / part).mkdir(mode=0o777)
            (self.root / part).chmod(0o777)
        self.fixture = ColoredFixture(self.root / 'game/agent.sock', self.match, self.tint)
        self.preparation = ParticipantControl(1, self.root / 'prepare')
        self.preparation.__enter__()
        policy = SandboxPolicy(memory=512 * 1024**2, pids=64)
        mounts = [(str(self.root / part), target, writable) for part, target, writable in (
            ('web', '/web', True), ('join', '/join', True), ('game', '/game', False), ('prepare', '/prepare', False))]
        command = ['create', '--pull', 'never', '--name', self.name, '--label', f'vizdoom.validation64={self.match}',
                   *policy.flags(21002, 22002), '-e', 'VIZDOOM_PREPARE_SOCKET=/prepare/control.sock']
        for source, target, writable in mounts:
            command += ['--mount', f'type=bind,src={source},dst={target},readonly={str(not writable).lower()}']
        command += [self.image, '--socket', '/game/agent.sock', '--web-socket', '/web/web.sock',
                    '--join-socket', '/join/join.sock', '--match-id', self.match, '--slot', '1',
                    '--trusted-uid', str(os.getuid()), '--origin', self.origin,
                    '--prepare-seconds', str(self.prepare_seconds), '--invite-seconds', '120', '--session-seconds', str(self.session_seconds)]
        docker(*command)
        verify(inspect(self.name), policy, 21002, 22002, mounts)
        docker('start', self.name)
        await until(lambda: self.web.exists() and (self.root / 'join/join.sock').exists())
        def prepared():
            self.preparation.poll()
            return self.preparation.peer is not None
        await until(prepared)
        reader, writer = await asyncio.open_unix_connection(self.root / 'join/join.sock')
        writer.write(b'JOIN 1\n')
        await writer.drain()
        self.join = json.loads(await reader.readline())
        writer.close()
        await writer.wait_closed()
        self.secrets.append(self.join['invite'])
        return self

    async def close(self):
        if self.fixture: self.fixture.close()
        if docker('ps', '-aq', '--filter', f'name=^/{self.name}$'):
            logs = docker('logs', self.name)
            assert all(secret not in logs for secret in self.secrets)
            docker('rm', '-f', self.name)
        if self.preparation: self.preparation.__exit__(None, None, None)
        if self.task:
            await asyncio.gather(self.task, return_exceptions=True)
        # Host owns stale UDS after SIGKILL, including the inode pinned by the mount.
        import shutil
        shutil.rmtree(self.root, ignore_errors=True)


async def denied_ws(url, origin, tls, cookie=None, expected=(403,)):
    try:
        async with connect(url.replace('https:', 'wss:'), origin=origin, ssl=tls,
                           additional_headers={'Cookie': cookie} if cookie else {}, proxy=None):
            raise AssertionError('unauthorized WSS accepted')
    except InvalidStatus as exc:
        assert exc.response.status_code in expected, exc.response.status_code


async def browser(human, other, ingress, first_removed, second_holding, first, report):
    process = await asyncio.create_subprocess_exec('node', str(Path(__file__).with_name('browser.mjs')),
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    process.stdin.write(json.dumps(human.join | {'other_url': other.join['url'], 'tint': human.tint}).encode() + b'\n')
    await process.stdin.drain()
    mark = monotonic()
    stages = []
    try:
        async with asyncio.timeout(100):
            async for raw in process.stdout:
                event = json.loads(raw)
                if 'stage' not in event:
                    assert event['status'] == 'PASS'
                    report.update(event)
                    process.stdin.close()
                    continue
                stage = event['stage']
                stages.append(stage)
                print(f'browser {"A" if first else "B"}: {stage}', flush=True)
                if stage == 'connected_not_ready':
                    human.preparation.poll()
                    assert human.preparation.state == ParticipantState.PREPARING
                elif stage == 'ready':
                    def ready():
                        human.preparation.poll()
                        return human.preparation.state == ParticipantState.READY
                    await until(ready)
                    human.preparation.start()
                    human.task = asyncio.create_task(asyncio.to_thread(human.fixture.run))
                    await until(human.fixture.started.is_set)
                elif stage == 'pixels_verified':
                    assert other.web.exists()  # Two independent live Humans.
                elif stage == 'forward' and not first:
                    await until(lambda: bool(human.fixture.actions) and human.fixture.actions[-1][1]["buttons"][0])
                    await asyncio.sleep(.15)
                    second_holding.set()
                    # Keep B's WSS + W heartbeat active while A completes and is revoked.
                    await first_removed.wait()
                    mark = monotonic()
                    await asyncio.sleep(.15)
                    held = [a for at, a in human.fixture.actions if at >= mark]
                    assert held and all(a['buttons'][0] and not any(a['buttons'][1:]) and a['weapon'] == 0 and a['turn_delta'] == 0 for a in held)
                    assert len(ingress.routes()) == 1
                    report['other_route_removal_kept_wss'] = True
                elif stage == 'finish':
                    human.fixture.stopped.set()
                    await human.task
                    assert human.fixture.reason == 'time_limit' and human.fixture.error is None
                    await until(lambda: not inspect(human.name)['State']['Running'])
                    await until(lambda: all(r.match_id != human.match for r in ingress.routes()))
                    if first:
                        first_removed.set()
                elif stage in ('slow_frames',):
                    assert not human.task.done()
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
                        fresh = [a for at, a in human.fixture.actions if at >= cutoff]
                        assert fresh and all(not any(a['buttons']) and a['weapon'] == 0 and a['turn_delta'] == 0 for a in fresh), stage
                        predicate = None
                    else: predicate = predicates.get(stage)
                    if predicate:
                        await until(lambda: any(predicate(a) for at, a in human.fixture.actions if at >= mark), 4)
                if first and stage == 'forward':
                    await second_holding.wait()
                if first and second_holding.is_set() and stage != 'finish':
                    cutoff = monotonic() - .1
                    held = [a for at, a in other.fixture.actions if at >= cutoff]
                    assert held and all(a['buttons'][0] and not any(a['buttons'][1:]) and a['weapon'] == 0 and a['turn_delta'] == 0 for a in held)
                mark = monotonic()
                process.stdin.write(b'{}\n')
                await process.stdin.drain()
            code = await process.wait()
            errors = (await process.stderr.read()).decode()
            for h in (human, other):
                for secret in h.secrets: errors = errors.replace(secret, '[REDACTED]')
            assert code == 0, errors
            assert report.get('status') == 'PASS'
            report.update(stages=stages, actions=len(human.fixture.actions), exit_code=inspect(human.name)['State']['ExitCode'])
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()


def isolation(ingress, humans):
    names = docker('ps', '-aq', '--filter', f'label=vizdoom.ingress.owner={ingress.owner}').splitlines()
    report = []
    web_sources = set()
    for name in names:
        record = inspect(name)
        targets = {m['Destination'] for m in record['Mounts']}
        edge = record['Name'] == '/' + ingress.edge
        expected = {'/etc/nginx/nginx.conf', '/lease', '/watch.sh'} | (
            {'/routes', '/tls/cert.pem', '/tls/key.pem'} if edge else {'/human.sock', '/front'})
        assert targets == expected
        for mount in record['Mounts']:
            assert mount['RW'] == (mount['Destination'] in ('/front', '/lease'))
        assert record['HostConfig']['ReadonlyRootfs'] and record['HostConfig']['CapDrop'] == ['ALL']
        assert record['Config']['User'] == f'{os.getuid()}:{os.getgid()}'
        assert record['HostConfig']['RestartPolicy']['Name'] == 'no'
        if edge:
            assert json.loads(docker('network', 'inspect', ingress.network))[0]['Options']['com.docker.network.bridge.enable_icc'] == 'false'
            assert record['HostConfig']['PortBindings'] == {'8443/tcp': [{'HostIp': '127.0.0.1', 'HostPort': str(ingress.port)}]}
        else:
            assert record['HostConfig']['NetworkMode'] == 'none'
            source = next(m['Source'] for m in record['Mounts'] if m['Destination'] == '/human.sock')
            assert source in {str(h.web) for h in humans}
            assert source not in web_sources
            web_sources.add(source)
        # Probe protected UDS paths from each proxy's actual mount namespace.
        paths = [str(h.root / suffix) for h in humans for suffix in ('join/join.sock', 'game/agent.sock', 'prepare/control.sock')]
        paths += ['/join/join.sock', '/game/agent.sock', '/prepare/control.sock', '/var/run/docker.sock']
        probe = 'for p in "$@"; do test ! -e "$p" || exit 1; done'
        docker('exec', name, '/bin/sh', '-c', probe, 'probe', *paths)
        connect_probe = '''for p in "$@"; do
            curl --noproxy '*' --max-time 1 --unix-socket "$p" http://localhost/ -o /dev/null -s
            code=$?
            test "$code" -eq 7 || exit 1
        done'''
        docker('exec', name, '/bin/sh', '-c', connect_probe, 'probe', *paths)
        assert record['HostConfig']['LogConfig']['Type'] == 'none'
        report.append({'role': 'edge' if edge else 'route', 'mounts': sorted(targets),
                       'network': 'dedicated bridge, loopback publish' if edge else 'none',
                       'protected_socket_paths_absent': len(paths), 'protected_socket_connect_refused': len(paths), 'docker_socket_absent': True})
    assert len(report) == 3 and web_sources == {str(h.web) for h in humans}
    return report


async def main(args):
    args.output.parent.mkdir(parents=True, exist_ok=True)
    report = {'status': 'FAIL', 'git_sha': subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip(),
        'command': sys.argv, 'environment': {'platform': platform.platform(), 'python': platform.python_version(),
        'docker': docker('version', '--format', '{{.Server.Version}}')},
        'images': {args.image: inspect(args.image)['Id'], IMAGE: inspect(IMAGE)['Id']}, 'cases': {}}
    cases = report['cases']
    humans = []
    ingress = None
    temporary = tempfile.TemporaryDirectory(prefix='v64-', dir='/tmp')
    directory = temporary.name
    try:
        root = Path(directory)
        cert, key = root / 'cert.pem', root / 'key.pem'
        subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
            '-subj', '/CN=127.0.0.1', '-addext', 'subjectAltName=IP:127.0.0.1', '-keyout', str(key), '-out', str(cert)],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        with socket.socket() as reserve:
            reserve.bind(('127.0.0.1', 0))
            port = reserve.getsockname()[1]
        origin = f'https://127.0.0.1:{port}'
        tls = ssl.create_default_context(cafile=str(cert))
        ingress = Ingress(root / 'state', origin, cert, key).__enter__()
        for tint in (42, 180):
            human = Human(root / f'h{tint}', origin, args.image, tint)
            humans.append(human)
            await human.start()
            human.route = ingress.register(human.match, 1, human.web, human.name)
        a, b = humans
        cases['isolation'] = isolation(ingress, humans)
        async with httpx.AsyncClient(verify=tls, trust_env=False, timeout=5) as http:
            base = a.join['url'].rstrip('/')
            other = b.join['url'].rstrip('/')
            response = await http.get(base + '/')
            assert response.status_code == 200, (response.status_code, response.text[:200])
            for path in (f'{origin}/matches/unknown/slots/1/', base.replace('/slots/1', '/slots/0') + '/',
                         base.replace('/slots/1', '/slots/11') + '/', base.replace(a.match, a.match + 'extra') + '/'):
                assert (await http.get(path)).status_code == 404
            assert (await http.get(base + '/api/status')).status_code == 401
            await denied_ws(base + '/ws/control', origin, tls)
            await denied_ws(base + '/ws/frames', origin, tls)
            auth = {'Authorization': 'Bearer ' + a.join['invite'], 'Origin': origin}
            assert (await http.post(base + '/api/session', headers=auth | {'Origin': 'https://evil.test'})).status_code == 403
            assert (await http.post(base + '/api/session', headers=auth | {'Host': 'evil.test'})).status_code == 403
            assert (await http.post(base + '/api/session', headers=auth | {'Origin': 'http://127.0.0.1'})).status_code == 403
            assert (await http.post(base + '/api/session?invite=forbidden', headers=auth)).status_code == 403
            assert (await http.post(other + '/api/session', headers=auth)).status_code == 401
            assert (await http.post(base + '/api/session', headers={'Origin': origin, 'Authorization': 'Bearer invalid'})).status_code == 401
            # Forged forwarded headers do not repair a bad Host or Origin.
            forwarded = {'X-Forwarded-Host': ingress.host, 'X-Forwarded-Proto': 'https', 'Forwarded': f'host={ingress.host};proto=https'}
            assert (await http.post(base + '/api/session', headers=auth | forwarded | {'Host': 'evil.test'})).status_code == 403
            await denied_ws(base + '/ws/control', 'https://evil.test', tls)
            assert (await http.post(base + '/api/session', headers=auth, content=b'x' * 1025)).status_code == 413
            cases['security'] = {'status': 'PASS', 'unknown_match_slot_prefix': '404', 'no_auth_status': '401',
                'no_auth_wss_control_frames': '403', 'wrong_origin_host_query_forwarded': '403', 'wrong_invite_match': '401', 'oversize_body': '413'}
            # Duplicate registration consumes no additional route, never replaces the existing one.
            try: ingress.register(a.match, 1, a.web, a.name)
            except FileExistsError: pass
            else: raise AssertionError('duplicate ID accepted')
            assert len(ingress.routes()) == 2
            cases['two_browsers'] = {'A': {}, 'B': {}}
            first_removed = asyncio.Event()
            second_holding = asyncio.Event()
            await asyncio.gather(browser(a, b, ingress, first_removed, second_holding, True, cases['two_browsers']['A']),
                                 browser(b, a, ingress, first_removed, second_holding, False, cases['two_browsers']['B']))
            assert not ingress.routes()
            assert (await http.get(base + '/')).status_code == 404
            assert (await http.get(other + '/')).status_code == 404
            cases['normal_exit'] = {'status': 'PASS', 'routes_remaining': 0, 'revoked_status': 404}
            # Abnormal Human death with an open WSS and cookie must close and revoke it.
            killed = Human(root / 'killed', origin, args.image)
            humans.append(killed)
            await killed.start()
            killed.route = ingress.register(killed.match, 1, killed.web, killed.name)
            url = killed.join['url'].rstrip('/')
            response = await http.post(url + '/api/session', headers={'Origin': origin, 'Authorization': 'Bearer ' + killed.join['invite']})
            assert response.status_code == 201
            cookie = response.headers['set-cookie'].split(';')[0]
            killed.secrets.append(cookie.split('=', 1)[1])
            assert all(x in response.headers['set-cookie'] for x in ('Secure', 'HttpOnly', 'SameSite=strict', f'Path=/matches/{killed.match}/slots/1/'))
            await denied_ws(url + '/ws/control', 'https://evil.test', tls, cookie)
            await denied_ws(url + '/ws/frames', origin, tls, cookie.replace(cookie.split('=', 1)[1], 'invalid'))
            # Correct cookie with wrong Host is rejected during WSS handshake too.
            reader, writer = await asyncio.open_connection('127.0.0.1', port, ssl=tls, server_hostname='127.0.0.1')
            writer.write((f'GET /matches/{killed.match}/slots/1/ws/control HTTP/1.1\r\nHost: evil.test\r\nOrigin: {origin}\r\nCookie: {cookie}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\nSec-WebSocket-Version: 13\r\n\r\n').encode())
            await writer.drain()
            assert b'403' in await reader.readline()
            writer.close()
            await writer.wait_closed()
            async with connect(url.replace('https:', 'wss:') + '/ws/control', origin=origin, ssl=tls,
                               additional_headers={'Cookie': cookie}, proxy=None) as ws:
                assert json.loads(await ws.recv())['generation'] > 0
                docker('kill', killed.name)
                try:
                    async with asyncio.timeout(5): await ws.recv()
                except ConnectionClosed: pass
                else: raise AssertionError('WSS remained after kill')
            await until(lambda: not ingress.routes())
            assert (await http.get(url + '/')).status_code == 404
            assert killed.web.exists()  # SIGKILL stale inode cannot keep route live.
            cases['human_sigkill'] = {'status': 'PASS', 'routes_remaining': 0, 'stale_web_inode_present_but_inaccessible': True}
            # Keep a live unconsumed Human across ingress restart. Old IDs remain retired.
            live = Human(root / 'restart', origin, args.image)
            humans.append(live)
            await live.start()
            route = ingress.register(live.match, 1, live.web, live.name)
            assert (await http.get(route.url)).status_code == 200
            docker('restart', ingress.edge)
            await until(lambda: ingress.failed)
            await until(lambda: not docker('ps', '-aq', '--filter', f'label=vizdoom.ingress.owner={ingress.owner}'))
            ingress.close()
            ingress = Ingress(root / 'state', origin, cert, key).__enter__()
            assert not ingress.routes()
            for retired in (a, b, killed, live):
                assert (await http.get(retired.join['url'])).status_code == 404
            try: ingress.register(live.match, 1, live.web, live.name)
            except FileExistsError: pass
            else: raise AssertionError('retired ID reused after restart')
            cases['restart'] = {'status': 'PASS', 'old_routes_restored': 0, 'live_and_dead_routes_rejected': 4, 'same_id_reuse': 'rejected'}
            # A fresh route can be explicitly revoked, repeatedly, without touching Human.
            fresh = Human(root / 'fresh', origin, args.image)
            humans.append(fresh)
            await fresh.start()
            route = ingress.register(fresh.match, 1, fresh.web, fresh.name, lifetime=2)
            assert (await http.get(route.url)).status_code == 200
            await until(lambda: not ingress.routes())
            ingress.unregister(route)
            assert inspect(fresh.name)['State']['Running']
            assert (await http.get(route.url)).status_code == 404
            cases['lease_expiry'] = {'status': 'PASS', 'route_status': 404, 'human_still_running': True}
            # Test the actual proxied location: rewrite-phase 404s need no upstream work.
            limited = Human(root / 'limited', origin, args.image)
            humans.append(limited)
            await limited.start()
            limited_route = ingress.register(limited.match, 1, limited.web, limited.name)
            await asyncio.sleep(1.2)
            responses = await asyncio.gather(*(http.get(limited_route.url + 'api/status') for _ in range(120)))
            assert any(r.status_code == 429 for r in responses)
            cases['rate_limit'] = {'status': 'PASS', 'requests': 120, 'limited': sum(r.status_code == 429 for r in responses)}
            await asyncio.sleep(2)
            pending = []
            try:
                for _ in range(20):
                    reader, writer = await asyncio.open_connection('127.0.0.1', port, ssl=tls, server_hostname='127.0.0.1')
                    writer.write((f'POST /matches/{limited.match}/slots/1/api/session HTTP/1.1\r\nHost: {ingress.host}\r\nOrigin: {origin}\r\nContent-Length: 1000\r\n\r\n').encode())
                    await writer.drain()
                    pending.append((reader, writer))
                async with asyncio.timeout(1):
                    line = await pending[-1][0].readline()
                assert b'429' in line, line
                cases['connection_limit'] = {'status': 'PASS', 'opened': 20, 'excess_status': 429}
            finally:
                for _, writer in pending: writer.close()
                await asyncio.gather(*(writer.wait_closed() for _, writer in pending), return_exceptions=True)
            ingress.unregister(limited_route)
            ingress.unregister(limited_route)
            assert (await http.get(limited_route.url)).status_code == 404
            assert inspect(limited.name)['State']['Running']
            cases['explicit_unregister'] = {'status': 'PASS', 'repeated': True, 'human_still_running': True}
            # Kill the owning host process, not just a proxy. Independent leases close all transport.
            ingress.close()
            orphan = Human(root / 'orphan', origin, args.image)
            humans.append(orphan)
            await orphan.start()
            child = await asyncio.create_subprocess_exec(sys.executable, str(Path(__file__).with_name('owner_process.py')),
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            try:
                child.stdin.write(json.dumps({'state': str(root / 'state'), 'origin': origin, 'cert': str(cert), 'key': str(key),
                    'match': orphan.match, 'web': str(orphan.web), 'human': orphan.name}).encode() + b'\n')
                await child.stdin.drain()
                async with asyncio.timeout(15):
                    assert await child.stdout.readline() == b'READY\n'
                assert (await http.get(orphan.join['url'])).status_code == 200
                child.kill()
                await child.wait()
                mark = monotonic()
                def all_stopped():
                    records = docker('ps', '-q', '--filter', f'label=vizdoom.ingress.owner={ingress.owner}')
                    return not records
                await until(all_stopped, 11)
                elapsed = monotonic() - mark
                assert inspect(orphan.name)['State']['Running']
                cases['owner_sigkill'] = {'status': 'PASS', 'all_proxies_stopped_seconds': round(elapsed, 3)}
            finally:
                if child.returncode is None:
                    child.kill()
                    await child.wait()
                ingress = Ingress(root / 'state', origin, cert, key).__enter__()
            assert (await http.get(orphan.join['url'])).status_code == 404
            cases['owner_sigkill']['restart_did_not_restore'] = True
        report['status'] = 'PASS'
    finally:
        # Keep owner state mounted until Docker containers are removed, even on failure.
        if ingress: ingress.close()
        for human in reversed(humans): await human.close()
        temporary.cleanup()
        report['cleanup'] = {'human_containers': len(docker('ps', '-aq', '--filter', 'label=vizdoom.validation64').splitlines()),
            'proxy_containers': len(docker('ps', '-aq', '--filter', f'label=vizdoom.ingress.owner={ingress.owner}').splitlines()) if ingress else 0,
            'temporary_tree_removed': not Path(directory).exists()}
        args.output.write_text(json.dumps(report, indent=2) + '\n')
        assert report['cleanup'] == {'human_containers': 0, 'proxy_containers': 0, 'temporary_tree_removed': True}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--image', default='vizdoom-human-agent:issue63')
    parser.add_argument('--output', type=Path, required=True)
    asyncio.run(main(parser.parse_args()))

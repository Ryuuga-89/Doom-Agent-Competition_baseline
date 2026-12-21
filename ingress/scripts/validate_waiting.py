"""PR #71 regression: real Docker/NGINX/Chromium READY silence and prompt revocation.

Four >=25s waits, no MatchRuntime integration, no exposure beyond loopback.
"""
import argparse
import asyncio
import hashlib
import importlib.util
import json
from pathlib import Path
import platform
import socket
import ssl
import subprocess
import sys
import tempfile
from time import monotonic

ROOT = Path(__file__).resolve().parents[2]
# Load the existing ingress harness under its own name; its fixture import is human/scripts.
spec = importlib.util.spec_from_file_location('ingress_validation', Path(__file__).with_name('validate_local.py'))
existing = importlib.util.module_from_spec(spec)
spec.loader.exec_module(existing)
Human, until, Ingress = existing.Human, existing.until, existing.Ingress
ParticipantState, docker, inspect = existing.ParticipantState, existing.docker, existing.inspect
import httpx


class Browser:
    def __init__(self, human):
        self.human = human
        self.process = None
        self.initial = None

    async def read(self, seconds=10):
        async with asyncio.timeout(seconds):
            line = await self.process.stdout.readline()
        if not line:
            raise AssertionError('waiting Chromium exited before expected event')
        return json.loads(line)

    async def start(self):
        self.process = await asyncio.create_subprocess_exec('node', str(Path(__file__).with_name('waiting_browser.mjs')),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        self.process.stdin.write(json.dumps(self.human.join | {'tint': self.human.tint}).encode() + b'\n')
        await self.process.stdin.drain()
        self.initial = await self.read(20)
        assert self.initial['event'] == 'ready'
        def ready():
            self.human.preparation.poll()
            return self.human.preparation.state == ParticipantState.READY
        await until(ready)
        return self

    async def command(self, op):
        self.process.stdin.write(json.dumps({'op': op}).encode() + b'\n')
        await self.process.stdin.drain()
        result = await self.read()
        assert result['event'] == {'sample': 'sample', 'frame': 'frame', 'input': 'input', 'closed': 'closed', 'finish': 'done'}[op]
        return result

    async def ready_sample(self):
        self.human.preparation.poll()
        assert self.human.preparation.state == ParticipantState.READY
        result = await self.command('sample')
        assert result['created'] == result['opens'] == 2 and result['closes'] == 0, result
        assert result['states'] == [1, 1] and result['generation'] == self.initial['generation'], result
        assert result['status']['operation_ready'] and result['status']['phase'] == 'ready', result
        assert result['frames'] == 0 and not self.human.fixture.started.is_set()
        assert not self.human.fixture.actions
        return result

    async def close(self):
        if self.process is None:
            return
        try:
            if self.process.returncode is None:
                assert (await self.command('finish'))['status'] == 'PASS'
                self.process.stdin.close()
                async with asyncio.timeout(10):
                    assert await self.process.wait() == 0
        finally:
            if self.process.returncode is None:
                self.process.kill()
                await self.process.wait()


def origin():
    with socket.socket() as reservation:
        reservation.bind(('127.0.0.1', 0))
        return 'https://127.0.0.1:' + str(reservation.getsockname()[1])


async def hold_ready(target, survivor, seconds):
    mark = monotonic()
    samples = 0
    before = await target.ready_sample()
    while monotonic() - mark < seconds:
        await asyncio.sleep(min(1., seconds - (monotonic() - mark)))
        latest = await target.ready_sample()
        await survivor.ready_sample()
        samples += 1
    assert latest['acks'] > before['acks']
    return {'ready_wait_seconds': round(monotonic() - mark, 3), 'samples': samples,
            'created': latest['created'], 'opens': latest['opens'], 'closes': latest['closes'],
            'frames_before_start': latest['frames'], 'control_acks': latest['acks'],
            'generation_unchanged': latest['generation'] == before['generation'], 'survivor_ready': True}


async def main(args):
    args.output.parent.mkdir(parents=True, exist_ok=True)
    report = {'status': 'FAIL', 'git_sha': subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip(),
        'command': sys.argv, 'environment': {'platform': platform.platform(), 'python': platform.python_version(),
        'docker': docker('version', '--format', '{{.Server.Version}}')},
        'images': {args.image: inspect(args.image)['Id'], existing.IMAGE: inspect(existing.IMAGE)['Id']},
        'human_prepare_seconds': 600, 'route_and_session_seconds': 1200, 'cases': {}}
    owners, humans, browsers = [], [], []
    temporary = tempfile.TemporaryDirectory(prefix='v71-', dir='/tmp')
    root = Path(temporary.name)
    try:
        cert, key = root / 'cert.pem', root / 'key.pem'
        subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
            '-subj', '/CN=127.0.0.1', '-addext', 'subjectAltName=IP:127.0.0.1', '-keyout', str(key), '-out', str(cert)],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        tls = ssl.create_default_context(cafile=str(cert))
        shared = Ingress(root / 'shared', origin(), cert, key).__enter__()
        owners.append(shared)

        async def participant(name, owner, tint):
            human = Human(root / name, owner.origin, args.image, tint, prepare_seconds=600, session_seconds=1200)
            humans.append(human)
            await human.start()
            route = owner.register(human.match, 1, human.web, human.name, lifetime=1200)
            browser = Browser(human)
            browsers.append(browser)
            await browser.start()
            return human, route, browser

        survivor, survivor_route, survivor_browser = await participant('survivor', shared, 180)
        async with httpx.AsyncClient(verify=tls, trust_env=False, timeout=5) as http:
            for mode in ('delayed_start', 'unregister', 'human_sigkill', 'owner_stop'):
                print('validating READY wait: ' + mode, flush=True)
                owner = shared
                if mode == 'owner_stop':
                    # Stopping one owner's transport must not affect a different owner's match.
                    owner = Ingress(root / 'isolated', origin(), cert, key).__enter__()
                    owners.append(owner)
                human, route, browser = await participant(mode, owner, 42)
                result = await hold_ready(browser, survivor_browser, args.wait_seconds)
                result['status'] = 'FAIL'
                report['cases'][mode] = result
                configs = []
                for name in docker('ps', '-q', '--filter', f'label=vizdoom.ingress.owner={owner.owner}').splitlines():
                    text = docker('exec', name, 'nginx', '-T')
                    assert 'proxy_read_timeout 15s;' in text and 'proxy_read_timeout 1020s;' in text
                    configs.append(hashlib.sha256(text.encode()).hexdigest())
                result['running_nginx_config_sha256'] = configs
                if mode == 'delayed_start':
                    # Silence spans READY->START and a separate post-RESET observation delay.
                    human.fixture.first_observation_delay = 3.
                    mark = monotonic()
                    human.preparation.start()
                    human.task = asyncio.create_task(asyncio.to_thread(human.fixture.run))
                    await until(human.fixture.started.is_set)
                    frame = await browser.command('frame')
                    result.update(start_to_canvas_seconds=round(monotonic() - mark, 3),
                                  canvas_verified=frame['canvas_verified'], frames_after_start=frame['frames'])
                    assert frame['created'] == frame['opens'] == 2 and frame['closes'] == 0
                    cutoff = monotonic()
                    await browser.command('input')
                    await until(lambda: any(a['buttons'][0] and a['buttons'][4] for at, a in human.fixture.actions if at >= cutoff))
                    await until(lambda: any(a['turn_delta'] != 0 for at, a in human.fixture.actions if at >= cutoff))
                    result['keyboard_mouse_safe_action'] = True
                    human.fixture.stopped.set()
                    await human.task
                    assert human.fixture.error is None and human.fixture.reason == 'time_limit'
                    await until(lambda: route not in owner.routes())
                    assert inspect(human.name)['State']['ExitCode'] == 0
                else:
                    mark = monotonic()
                    if mode == 'unregister': owner.unregister(route)
                    elif mode == 'human_sigkill': docker('kill', human.name)
                    else: owner.close()
                    closed = await browser.command('closed')
                    assert closed['initial_states'] == [3, 3] and closed['open'] == 0
                    await until(lambda: route not in owner.routes())
                    result['revoke_to_both_wss_closed_seconds'] = round(monotonic() - mark, 3)
                    assert result['revoke_to_both_wss_closed_seconds'] < 5
                if mode != 'owner_stop':
                    assert (await http.get(route.url)).status_code == 404
                    result['revoked_http_status'] = 404
                else:
                    try:
                        await http.get(route.url)
                    except httpx.ConnectError:
                        result['revoked_listener'] = 'connection refused'
                    else: raise AssertionError('stopped owner still serves HTTPS')
                await survivor_browser.ready_sample()
                assert survivor_route in shared.routes() and inspect(survivor.name)['State']['Running']
                result['survivor_unchanged_after_revocation'] = True
                result['status'] = 'PASS'
                await browser.close()
                print('passed READY wait: ' + mode, flush=True)
        report['status'] = 'PASS'
    finally:
        for owner in reversed(owners): owner.close()
        for browser in reversed(browsers): await browser.close()
        for human in reversed(humans): await human.close()
        report['cleanup'] = {
            'human_containers': sum(bool(docker('ps', '-aq', '--filter', f'name=^/{h.name}$')) for h in humans),
            'proxy_containers': sum(bool(docker('ps', '-aq', '--filter', f'label=vizdoom.ingress.owner={o.owner}')) for o in owners),
            'networks': sum(bool(docker('network', 'ls', '-q', '--filter', f'label=vizdoom.ingress.owner={o.owner}')) for o in owners),
            'routes': sum(len(o.routes()) for o in owners)}
        temporary.cleanup()
        report['cleanup']['temporary_tree_removed'] = not root.exists()
        args.output.write_text(json.dumps(report, indent=2) + '\n')
        assert report['cleanup'] == {'human_containers': 0, 'proxy_containers': 0, 'networks': 0, 'routes': 0, 'temporary_tree_removed': True}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--image', default='vizdoom-human-agent:issue63')
    parser.add_argument('--wait-seconds', type=float, default=26.)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if not 25 <= args.wait_seconds <= 60:
        parser.error('each READY wait must be 25..60 seconds')
    asyncio.run(main(args))

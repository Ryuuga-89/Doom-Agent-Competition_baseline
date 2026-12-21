"""Measure and verify all human slot placements on K12 with real Docker and browsers."""

import argparse
import asyncio
from contextlib import AsyncExitStack
import json
from pathlib import Path
import socket
import ssl
import subprocess
from tempfile import TemporaryDirectory
from uuid import uuid4

import httpx

from validate_match_runtime import Browser, ROOT, container_evidence, containers, until
from vizdoom_battle.match_config import MatchConfig, resolve_match
from vizdoom_battle.match_runtime import MatchRuntime, MatchState
from vizdoom_battle.ownership import atomic_json
from vizdoom_battle.participant_control import ParticipantState
from vizdoom_battle.sandbox import docker
from vizdoom_ingress import Ingress


PROFILES = {'pair': 'duel-human-vs-human', 'reverse': 'duel-ai-vs-human', 'existing': 'duel-human-vs-ai',
            'stop': 'duel-human-vs-human', 'fault': 'duel-human-vs-human', 'isolation': 'duel-human-vs-human',
            'ai': 'duel-ai-vs-ai'}


def action_counts(result, profile):
    counts = {slot: {'move_forward': 0, 'move_right': 0} for slot in (0, 1)}
    with Path(result.recording['path']).open() as stream:
        for line in stream:
            row = json.loads(line)
            if row['kind'] == 'actions':
                per_slot = counts[row['slot']]
                for name, pressed in zip(profile.action.buttons, row['action']['buttons'], strict=True):
                    if name in per_slot:
                        per_slot[name] += pressed
    return counts


def measurements(records):
    fields = ('CPUPerc', 'MemUsage', 'MemPerc', 'PIDs')
    raw = docker('stats', '--no-stream', '--format', '{{json .}}', *(r['Id'] for r in records))
    return [dict(name=row['Name'], **{field: row[field] for field in fields})
            for row in map(json.loads, raw.splitlines())]


async def exercise(args, root, config, report):
    profile = resolve_match(config)
    state = root / 'match'
    launch = dict(assets=args.assets, server_image=args.server_image, state_dir=state)
    async with AsyncExitStack() as stack:
        if config.human_slots:
            cert, key = root / 'cert.pem', root / 'key.pem'
            subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                            '-subj', '/CN=127.0.0.1', '-addext', 'subjectAltName=IP:127.0.0.1',
                            '-keyout', str(key), '-out', str(cert)], check=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            with socket.socket() as sock:
                sock.bind(('127.0.0.1', 0))
                origin = f'https://127.0.0.1:{sock.getsockname()[1]}'
            ingress = stack.enter_context(Ingress(root / 'ingress', origin, cert, key))
            http = await stack.enter_async_context(httpx.AsyncClient(
                verify=ssl.create_default_context(cafile=str(cert)), trust_env=False, timeout=5))
            launch.update(human_image=args.human_image, ingress=ingress)
        runtime = MatchRuntime(config, **launch)

        async def ensure_cleanup():
            runtime.stop()
            await until(lambda: runtime.result() is not None, 90)

        stack.push_async_callback(ensure_cleanup)
        await asyncio.to_thread(runtime.prepare)
        assert runtime.status() == MatchState.WAITING_READY, runtime.result()
        cards = {slot: runtime.get_join_info(slot) for slot in config.human_slots}
        browsers = {slot: await stack.enter_async_context(Browser()) for slot in cards}
        if len(cards) == 2:
            assert cards[0].invite != cards[1].invite and cards[0].url != cards[1].url
            for slot in cards:
                response = await http.post(cards[slot].url + 'api/session', headers={
                    'Origin': origin, 'Authorization': 'Bearer ' + cards[1 - slot].invite,
                })
                assert response.status_code == 401
            report['cross_slot_invites_rejected'] = True
        task = asyncio.create_task(asyncio.to_thread(runtime.run))
        if not browsers:
            result = await task
        else:
            for slot, browser in browsers.items():
                report.setdefault('browser_ready', {})[slot] = await browser.join(cards[slot])
                await until(lambda: runtime.participant_states()[slot] == ParticipantState.READY)
                if len(cards) == 2 and slot == 0:
                    assert runtime.participant_states()[1] == ParticipantState.PREPARING
                    assert len(containers(config.match_id)) == 2
                    report['server_absent_before_both_ready'] = True
            await asyncio.gather(*(browser.command('frame') for browser in browsers.values()))
            records = containers(config.match_id)
            assert len(records) == 3 and all(r['State']['Running'] for r in records)
            report['containers'] = [container_evidence(r) for r in records]
            agent_records = {int(r['Config']['User'].split(':')[0]) - 21001: r
                             for r in records if not r['Name'].endswith('-server')}
            mounts = [set(m['Source'] for m in r['Mounts']) for r in agent_records.values()]
            assert len(mounts) == 2 and mounts[0].isdisjoint(mounts[1])
            report['distinct_agent_mount_sources'] = True
            await asyncio.gather(*(browser.send({'op': 'move', 'key': ('w', 'd')[slot]}, 'move')
                                   for slot, browser in browsers.items()))
            if args.case == 'isolation':
                before = await browsers[1].command('sample')
                reconnect = await browsers[0].command('exercise')
                after = await browsers[1].command('sample')
                assert reconnect['generation'] > reconnect['previous_generation']
                assert before['generation'] == after['generation'] and after['closes'] == 0
                assert after['acks'] > before['acks'] and after['frames'] > before['frames']
                report['peer_during_reconnect'] = {'before': before, 'after': after, 'reconnect': reconnect}
            if args.case == 'fault':
                docker('kill', agent_records[0]['Id'])
            elif args.case in ('stop', 'isolation'):
                runtime.stop()
            report['samples'] = []
            while not task.done():
                if args.case not in ('stop', 'fault', 'isolation') and runtime.status() == MatchState.RUNNING:
                    try:
                        usage = await asyncio.to_thread(measurements, records)
                        states = await asyncio.gather(*(browser.command('sample') for browser in browsers.values()))
                        report['samples'].append({'usage': usage, 'browsers': dict(zip(browsers, states, strict=True))})
                    except (AssertionError, RuntimeError):
                        if runtime.status() == MatchState.RUNNING:
                            raise
                await asyncio.wait((task,), timeout=10)
            result = await task
            report['wss_closed'] = await asyncio.gather(*(browser.command('closed') for browser in browsers.values()))
            responses = await asyncio.gather(*(http.get(card.url) for card in cards.values()))
            assert all(response.status_code == 404 for response in responses)
            assert not ingress.routes()
            await asyncio.gather(*(browser.command('finish') for browser in browsers.values()))

        report['result'] = result.model_dump(mode='json')
        report['result']['recording'].pop('path', None)
        assert not containers(config.match_id) and not list(state.glob('jobs/*/resources'))
        assert not result.cleanup['recovery']['containers_remaining']
        assert not result.cleanup['recovery']['filesystem_remaining']
        if args.case == 'fault':
            assert result.failure_class == 'agent_crash' and result.failure['slot'] == 0, result
        elif args.case in ('stop', 'isolation'):
            assert result.reason == 'cancelled', result
        else:
            assert result.completed and result.game_tics == 8400 and result.reason == 'time_limit', result
            if browsers:
                counts = action_counts(result, profile)
                for slot in browsers:
                    intended = ('move_forward', 'move_right')[slot]
                    assert counts[slot][intended] > 0
                    if len(cards) == 2:
                        assert counts[slot][('move_right', 'move_forward')[slot]] == 0
                report['button_counts'] = counts


async def main(args):
    raw = json.loads((ROOT / f'docs/examples/match-{PROFILES[args.case]}.json').read_text())
    raw['match_id'] = f'issue66-{args.case}-{uuid4().hex[:10]}'
    raw['sandbox_policy']['id'] = 'default-cpu'
    for participant in raw['participants']:
        if participant['kind'] == 'ai':
            participant['image'] = args.ai_image
    raw['recording']['actions'] = bool(any(p['kind'] == 'human' for p in raw['participants']))
    report = {'case': args.case, 'status': 'FAIL',
              'git_sha': subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip(),
              'docker': docker('version', '--format', '{{.Server.Version}}')}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    try:
        # Real host paths are necessary for Docker bind mounts and AF_UNIX length limits.
        with TemporaryDirectory(prefix='v66-', dir='/tmp') as directory:
            await exercise(args, Path(directory), MatchConfig.model_validate(raw), report)
        report['status'] = 'PASS'
    finally:
        atomic_json(args.output, report)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--case', choices=tuple(PROFILES), required=True)
    parser.add_argument('--assets', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--server-image', default='vizdoom-battle:issue66')
    parser.add_argument('--ai-image', default='vizdoom-random-agent:issue66')
    parser.add_argument('--human-image', default='vizdoom-human-agent:issue66')
    asyncio.run(main(parser.parse_args()))

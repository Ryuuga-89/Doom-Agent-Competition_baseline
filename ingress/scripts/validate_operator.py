"""Verify the trusted host CLI and browser handoff without persistent credentials."""

import argparse
import asyncio
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
from uuid import uuid4

from validate_match_runtime import Browser, ROOT, containers
from vizdoom_battle.ownership import atomic_json
from vizdoom_battle.profiles import HUMAN_VS_AI


def fullscreen_actions(result, probe):
    buttons = HUMAN_VS_AI.action.buttons
    actions = [row['action'] for row in map(json.loads, Path(result['recording']['path']).read_text().splitlines())
               if row['kind'] == 'actions' and row['slot'] == 1
               and probe['firstTic'] < row['tic'] <= probe['lastTic'] + 2]
    pressed = {button for action in actions for button, down in zip(buttons, action['buttons'], strict=True) if down}
    assert {'move_forward', 'move_backward', 'move_left', 'move_right', 'attack'} <= pressed
    turn_actions = sum(bool(action['turn_delta']) for action in actions)
    weapon_actions = sum(action['weapon'] == 2 for action in actions)
    assert turn_actions and weapon_actions
    return {'buttons': sorted(pressed), 'turn_actions': turn_actions, 'weapon_actions': weapon_actions}


def reconnect_actions(result, probe):
    rows = map(json.loads, Path(result['recording']['path']).read_text().splitlines())
    actions = {row['tic']: row['action'] for row in rows if row['kind'] == 'actions' and row['slot'] == 1}
    lost = probe['loss_tic']
    buttons = HUMAN_VS_AI.action.buttons
    forward, attack = buttons.index('move_forward'), buttons.index('attack')
    assert any(action['buttons'][forward] and action['buttons'][attack]
               for tic, action in actions.items() if lost - 10 <= tic <= lost + 2)
    neutral = [action for tic, action in actions.items() if lost + 3 <= tic <= lost + 7]
    assert len(neutral) == 5 and all(not any(action['buttons']) and action['turn_delta'] == 0
                                    and action['weapon'] == 0 for action in neutral), neutral
    return {'neutral_tics': len(neutral)}


async def exercise(args, root, report):
    data = json.loads((ROOT / 'docs/examples/match-duel-human-vs-ai.json').read_text())
    data['match_id'] = 'operator-' + uuid4().hex[:12]
    data['participants'][0]['image'] = args.ai_image
    data['sandbox_policy']['id'] = 'default-cpu'
    if args.fullscreen or args.reconnect:
        data['recording']['actions'] = True
    config = root / 'config.json'
    atomic_json(config, data)
    cert, key = root / 'cert.pem', root / 'key.pem'
    subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                    '-subj', '/CN=127.0.0.1', '-addext', 'subjectAltName=IP:127.0.0.1',
                    '-keyout', key, '-out', cert], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        origin = f'https://127.0.0.1:{sock.getsockname()[1]}'
    shared = ('--state-dir', root / 'match', '--ingress-state', root / 'ingress',
              '--origin', origin, '--cert', cert, '--key', key)
    cli = (sys.executable, ROOT / 'ingress/scripts/run_human_match.py')
    env = os.environ | {'PYTHONPATH': str(ROOT / 'ingress/src')}
    cancel = args.stop or args.reconnect_fault or args.preparation_status
    read_fd, write_fd = os.pipe()
    try:
        with os.fdopen(read_fd, 'rb', buffering=0) as join:
            child = await asyncio.create_subprocess_exec(
                *cli, 'run', *shared, '--config', config, '--assets', args.assets, '--server-image', args.server_image,
                '--human-image', args.human_image, '--join-fd', str(write_fd), env=env, pass_fds=(write_fd,),
                stdout=asyncio.subprocess.PIPE)
            os.close(write_fd)
            write_fd = None
            try:
                card = json.loads(await asyncio.wait_for(asyncio.to_thread(join.readline), 30))
                assert card['slot'] == 1 and card['match_id'] == data['match_id']
                async with Browser() as browser:
                    hold_first = args.reconnect_fault == 'first'
                    missing_phase = args.preparation_status == 'missing'
                    ready = await browser.send(
                        {'url': card['url'], 'invite': card['invite'], 'holdFirst': hold_first,
                         'preparationStatus': args.preparation_status},
                        'preparation-timeout' if missing_phase else 'ready')
                    if not hold_first and not missing_phase:
                        await browser.command('frame')
                    if args.reconnect or args.reconnect_fault or args.preparation_status == 'retry':
                        assert ready['operation_offered_before_frame']
                        report['operation_offered_before_frame'] = True
                    if args.preparation_status:
                        report['preparation'] = ready if missing_phase else ready['preparation']
                    if args.fullscreen:
                        report['fullscreen'] = await browser.command('fullscreen')
                    if args.reconnect:
                        report['reconnect'] = await browser.command('reconnect')
                    if args.reconnect_fault:
                        report['fault'] = await browser.send(
                            {'op': 'reconnect-fault', 'fault': args.reconnect_fault}, 'reconnect-fault')
                    if cancel:
                        child.terminate()
                    terminal, _ = await asyncio.wait_for(child.communicate(), 390)
                    assert card['invite'].encode() not in terminal
                    result = json.loads(terminal)
                    assert result['match_id'] == data['match_id']
                    if cancel:
                        assert child.returncode == 1 and result['reason'] == 'cancelled'
                    else:
                        assert child.returncode == 0 and result['completed'] and result['game_tics'] == 8400
                    if args.fullscreen:
                        report['fullscreen_actions'] = fullscreen_actions(result, report['fullscreen'])
                    if args.reconnect:
                        report['reconnect_actions'] = reconnect_actions(result, report['reconnect'])
                    if args.fullscreen or args.reconnect:
                        result['recording'].pop('path', None)
                    report['wss_closed'] = await browser.command('closed')
                    if args.reconnect:
                        report['settled'] = await browser.command('settled')
                    if args.reconnect_fault:
                        quiet = report['quiet'] = await browser.command('quiet')
                        assert quiet['attempts_at_terminal'] == report['fault']['attempts_at_timeout']
                        assert quiet['terminal_status'] == '再接続できなかったため、接続を終了しました。'
                    if missing_phase:
                        quiet = report['quiet'] = await browser.command('quiet')
                        assert quiet['preparation_checks'] == len(ready['checks'])
                        assert quiet['terminal_status'] == '再接続できなかったため、接続を終了しました。'
                    await browser.command('finish')
                report.update(chromium=ready['browser'], result=result, invite_pipe_separate=True)
            finally:
                if child.returncode is None:
                    child.terminate()
                    await asyncio.wait_for(child.wait(), 45)
    finally:
        if write_fd is not None:
            os.close(write_fd)
    assert not containers(data['match_id']) and not list((root / 'match').glob('jobs/*/resources'))
    assert not list(root.rglob('*.sock'))
    report['cleanup'] = {'match_containers': 0, 'job_resources': 0, 'sockets': 0}
    recovered = await asyncio.create_subprocess_exec(*cli, 'recover', *shared, env=env, stdout=asyncio.subprocess.PIPE)
    output, _ = await asyncio.wait_for(recovered.communicate(), 30)
    assert recovered.returncode == 0
    report['recovered_jobs'] = json.loads(output)['recovered_jobs']


async def main(args):
    report = {'status': 'FAIL', 'mode': args.preparation_status or args.reconnect_fault or ('stop' if args.stop else 'full'),
              'git_sha': subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()}
    try:
        with TemporaryDirectory(prefix='v67-', dir='/tmp') as directory:
            await exercise(args, Path(directory), report)
        report['status'] = 'PASS'
    finally:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        atomic_json(args.output, report)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--assets', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--server-image', default='vizdoom-battle:issue67')
    parser.add_argument('--ai-image', default='vizdoom-random-agent:issue67')
    parser.add_argument('--human-image', default='vizdoom-human-agent:issue67')
    parser.add_argument('--stop', action='store_true')
    parser.add_argument('--fullscreen', action='store_true')
    recovery = parser.add_mutually_exclusive_group()
    recovery.add_argument('--reconnect', action='store_true', help='verify browser recovery, neutral input and terminal retry shutdown')
    recovery.add_argument('--reconnect-fault', choices=('silent', 'invalid', 'flap', 'late', 'first'),
                          help='verify the browser deadline when replacement media never draws a frame')
    recovery.add_argument('--preparation-status', choices=('retry', 'missing'),
                          help='verify preparation on the same sockets after inconclusive status probes')
    asyncio.run(main(parser.parse_args()))

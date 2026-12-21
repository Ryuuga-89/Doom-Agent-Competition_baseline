"""Interrupt the prepared Battle worker at each isolated Docker create boundary."""

import argparse
import asyncio
from contextlib import AsyncExitStack
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
from tempfile import mkdtemp
from uuid import uuid4

from validate_match_runtime import Browser, ROOT, until
from validate_recovery_ownership import ENV, OPERATOR, recover, recover_battle, state_args
from vizdoom_battle.docker_creation import JOURNAL, OPERATION
from vizdoom_battle.ownership import OWNER, RUNTIME, atomic_json, job_ownership, process_identity
from vizdoom_battle.sandbox import docker
from vizdoom_ingress.owner import LABEL, owner_names


def inventory(label, value, *, networks=False):
    command = ('network', 'ls', '-q') if networks else ('ps', '-aq')
    return docker(*command, '--no-trunc', '--filter', f'label={label}={value}').splitlines()


def terminate_worker(match):
    for record in match.glob('jobs/*/worker.json'):
        worker = json.loads(record.read_text())
        if worker and process_identity(worker['pid']) == worker:
            try:
                os.kill(worker['pid'], signal.SIGKILL)
            except ProcessLookupError:
                pass


def controlled_docker(root, role):
    wrapper = root / 'docker'
    real = shutil.which('docker')
    wrapper.write_text(f"""#!/usr/bin/env python3
import json
import os
from pathlib import Path
import sys
from time import monotonic, sleep

args = sys.argv[1:]
if args[:1] == ['create'] and '--name' in args and any(arg.startswith({(OPERATION + '=')!r}) for arg in args):
    if args[args.index('--name') + 1].endswith({role!r}):
        receipt = Path(__file__).with_name('create-request.json')
        pending = receipt.with_suffix('.pending')
        pending.write_text(json.dumps(args))
        pending.replace(receipt)
        deadline = monotonic() + 25
        while not receipt.with_name('release').exists() and monotonic() < deadline:
            sleep(.05)
        sys.exit(1)
os.execv({real!r}, [{real!r}, *args])
""")
    wrapper.chmod(0o700)
    return ENV | {'PATH': f"{root}:{ENV['PATH']}"}


async def interrupted_create(root, role, args):
    root.mkdir(mode=0o700)
    state, match = root / 'ingress', root / 'match'
    config = root / 'config.json'
    raw = json.loads((ROOT / 'docs/examples/match-duel-human-vs-ai.json').read_text())
    raw['match_id'] = 'battle-review-' + uuid4().hex[:12]
    raw['participants'][0]['image'] = args.ai_image
    raw['sandbox_policy']['id'] = 'default-cpu'
    atomic_json(config, raw)
    cert, key = root / 'cert.pem', root / 'key.pem'
    subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                    '-subj', '/CN=127.0.0.1', '-addext', 'subjectAltName=IP:127.0.0.1',
                    '-keyout', str(key), '-out', str(cert)], check=True, capture_output=True)
    with socket.socket() as port:
        port.bind(('127.0.0.1', 0))
        origin = f'https://127.0.0.1:{port.getsockname()[1]}'
    receipt, release = root / 'create-request.json', root / 'release'
    env = controlled_docker(root, role)
    read_fd, write_fd = os.pipe()
    child = None
    labels = None
    try:
        with os.fdopen(read_fd) as join_pipe:
            try:
                child = await asyncio.create_subprocess_exec(
                    *OPERATOR, 'run', *state_args(match, state), '--config', str(config),
                    '--assets', str(args.assets), '--server-image', args.server_image, '--human-image', args.human_image,
                    '--origin', origin, '--cert', str(cert), '--key', str(key), '--join-fd', str(write_fd),
                    pass_fds=(write_fd,), env=env, stdout=asyncio.subprocess.DEVNULL)
            finally:
                os.close(write_fd)
            async with AsyncExitStack() as stack:
                browser = None
                if role == '-server':
                    line = await asyncio.wait_for(asyncio.to_thread(join_pipe.readline), 20)
                    join = json.loads(line)
                    browser = await stack.enter_async_context(Browser())
                    await browser.send({'url': join['url'], 'invite': join['invite']}, 'ready')
                await until(receipt.is_file)
                directory = next(match.glob('jobs/*/worker.json')).parent
                worker = json.loads((directory / 'worker.json').read_text())
                labels = job_ownership(directory)
                journal = directory / JOURNAL
                operation = json.loads(journal.read_text())
                assert operation['name'] == labels[RUNTIME] + (role if role != '-server' else '')
                assert process_identity(worker['pid']) == worker

                child.kill()
                assert await child.wait() == -signal.SIGKILL
                terminate_worker(match)
                before = inventory(OWNER, labels[OWNER])
                code, human = recover(match, state)
                assert code == 1 and human['stage'] == 'battle'
                assert human['jobs'][directory.name]['step'] == 'creation'
                assert str(directory / 'docker-create.lock') in human['jobs'][directory.name]['unverified']
                code, direct = recover_battle(match)
                assert code == 1 and direct['stage'] == 'creation'
                assert inventory(OWNER, labels[OWNER]) == before
                if browser:
                    await browser.command('closed')
                    await browser.command('finish')

            release.touch()
            pending = None

            def unconfirmed():
                nonlocal pending
                code, pending = recover_battle(match)
                return code == 1 and pending['jobs'][directory.name]['unverified'] == [operation['name']]

            await until(unconfirmed)
            assert journal.exists() and not inventory(OPERATION, operation['token'])
            late_id = docker(*json.loads(receipt.read_text()))
            assert inventory(OPERATION, operation['token']) == [late_id]
            code, complete = recover_battle(match) if role == '-a' else recover(match, state)
            assert code == 0 and not journal.exists() and not (directory / 'resources').exists()
            assert not inventory(OWNER, labels[OWNER])
            assert recover(match, state)[0] == 0 and recover_battle(match)[0] == 0
            return {'worker_sigkill': True, 'human_blocked_while_cli_alive': human,
                    'direct_blocked_while_cli_alive': direct, 'completion_unconfirmed': pending,
                    'late_container_id': late_id, 'recovery': complete,
                    'route_was_published': role == '-server', 'remaining': []}
    finally:
        release.touch()
        if child is not None and child.returncode is None:
            child.kill()
            await child.wait()
        terminate_worker(match)
        owner_file = match / 'owner.json'
        if owner_file.is_file():
            owner = json.loads(owner_file.read_text())['id']
            ids = inventory(OWNER, owner)
            if ids:
                docker('rm', '-f', *ids)
        owner = owner_names(state)[0]
        ids = inventory(LABEL, owner)
        if ids:
            docker('rm', '-f', *ids)
        for network in inventory(LABEL, owner, networks=True):
            docker('network', 'rm', network)
        cert.unlink()
        key.unlink()


async def main(args):
    root = Path(mkdtemp(prefix='battle-creation-', dir=args.output.resolve().parent))
    sha = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()
    report = {'status': 'FAIL', 'git_sha': sha, 'run': str(root), 'cases': {}}
    try:
        for role in ('-a', '-b', '-server'):
            report['cases'][role[1:]] = await interrupted_create(root / role[1:], role, args)
        report['status'] = 'PASS'
    finally:
        atomic_json(args.output, report)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--assets', type=Path, required=True)
    parser.add_argument('--server-image', required=True)
    parser.add_argument('--ai-image', required=True)
    parser.add_argument('--human-image', required=True)
    parser.add_argument('--output', type=Path, required=True)
    asyncio.run(main(parser.parse_args()))

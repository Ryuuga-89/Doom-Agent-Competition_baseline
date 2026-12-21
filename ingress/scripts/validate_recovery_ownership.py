"""K12 regression for recovery ownership and interrupted Ingress Docker creation."""

import argparse
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
from tempfile import mkdtemp
from time import monotonic, sleep
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'ingress/src'))

from vizdoom_battle.container_human import endpoints
from vizdoom_battle.ownership import StateLock, atomic_json
from vizdoom_battle.transport import host_socket_path
from vizdoom_ingress.owner import CREATION, IMAGE, LABEL, docker, lock_state, owner_names

OPERATOR = [sys.executable, str(ROOT / 'ingress/scripts/run_human_match.py')]
ENV = os.environ | {'PYTHONPATH': os.pathsep.join(str(ROOT / part) for part in ('battle/src', 'ingress/src'))}


def state_args(match, state):
    return ['--state-dir', str(match), '--ingress-state', str(state)]


def recover(match, state):
    result = subprocess.run([*OPERATOR, 'recover', *state_args(match, state)],
                            env=ENV, stdout=subprocess.PIPE, text=True, timeout=40)
    return result.returncode, json.loads(result.stdout)


def recover_battle(match):
    result = subprocess.run([sys.executable, '-m', 'vizdoom_battle.orchestrator',
                            '--state-dir', str(match), '--recover'], env=ENV, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, timeout=40)
    return result.returncode, json.loads(result.stdout) if result.stdout else {'error': result.stderr}


def wait_for(check, seconds=15):
    deadline = monotonic() + seconds
    while monotonic() < deadline:
        value = check()
        if value:
            return value
        sleep(.05)
    raise TimeoutError('fixture did not reach its expected state')


def state_directory(root, name):
    path = root / name
    path.mkdir(mode=0o700)
    (path / 'ingress-v1').touch()
    return path


def legacy_request_before_ownership(root):
    batch = root / 'legacy-request-only'
    batch.mkdir(mode=0o700)
    state = state_directory(root, 'legacy-request-ingress')
    owner, token = uuid4().hex, uuid4().hex
    atomic_json(batch / 'owner.json', {'id': owner})
    directory = batch / 'jobs' / token
    directory.mkdir(parents=True, mode=0o700)
    raw = json.loads((ROOT / 'docs/examples/match-duel-ai-vs-ai.json').read_text())
    raw['match_id'] = 'pre-ownership-' + uuid4().hex[:12]
    request = {'job': {'match': raw}}
    atomic_json(directory / 'request.json', request)
    original = (directory / 'request.json').read_bytes()
    direct_code, direct = recover_battle(batch)
    human_code, human = recover(batch, state)
    assert direct_code == human_code == 1 and direct['stage'] == human['stage'] == 'ownership'
    assert direct['jobs'][token]['unverified'] == [str(directory / 'ownership.json')]
    assert human['jobs'][token]['unverified'] == [str(directory / 'ownership.json')]
    with StateLock(batch):
        assert list(directory.iterdir()) == [directory / 'request.json']
        assert not docker('ps', '-aq', '--filter', f'label=vizdoom.owner={owner}')
        archived = batch / f'.unadmitted-{token}'
        directory.rename(archived)
    assert (archived / 'request.json').read_bytes() == original

    other = batch / 'jobs' / uuid4().hex
    other.mkdir(mode=0o700)
    raw['match_id'] = 'other-' + uuid4().hex[:12]
    atomic_json(other / 'request.json', request)
    atomic_json(other / 'ownership.json', {'labels': {
        'vizdoom.owner': owner, 'vizdoom.match': raw['match_id'], 'vizdoom.runtime': f'vz-{other.name}-server'}})
    code, recovered = recover_battle(batch)
    assert code == 0 and list(recovered) == [other.name]
    assert json.loads((other / 'result.json').read_text())['reason'] == 'orchestrator_restart'
    assert not (archived / 'result.json').exists()
    return {'direct': direct, 'human': human, 'preserved': str(archived), 'other_recovered': recovered}


class Fixtures:
    def __init__(self, root):
        self.root = root
        self.container_ids = set()

    def create(self, *args):
        container = docker('create', '--pull', 'never', '--network', 'none', '--read-only',
                           '--cap-drop', 'ALL', *args, IMAGE)
        self.container_ids.add(container)
        return container

    def remains(self, container):
        return bool(docker('ps', '-aq', '--no-trunc', '--filter', f'id={container}'))

    def remove(self, container):
        if self.remains(container):
            docker('rm', '-f', container)

    def job(self, state, *, record=True, paired=False):
        match_id = 'review-' + uuid4().hex[:12]
        match = self.root / match_id
        match.mkdir(mode=0o700)
        if paired:
            (state / 'match-state').write_text(str(match) + '\n')
            (match / 'lock').write_text(str(state) + '\n')
        directory = match / 'jobs' / uuid4().hex
        directory.mkdir(parents=True, mode=0o700)
        web, _ = endpoints(directory, 1)
        web.parent.mkdir(parents=True)
        with socket.socket(socket.AF_UNIX) as peer, host_socket_path(web) as address:
            peer.bind(address)
        raw = json.loads((ROOT / 'docs/examples/match-duel-human-vs-ai.json').read_text())
        raw['match_id'] = match_id
        atomic_json(directory / 'request.json', {'job': {'match': raw, 'human_launch': {'origin': 'fixture'}}})
        owner = uuid4().hex
        atomic_json(match / 'owner.json', {'id': owner})
        labels = {'vizdoom.owner': owner, 'vizdoom.match': match_id,
                  'vizdoom.runtime': f'vz-{directory.name}-server'}
        atomic_json(directory / 'ownership.json', {'labels': labels})
        atomic_json(directory / 'worker.json', {'pid': 2**30, 'start': '1', 'boot': 'fixture', 'uid': os.getuid()})
        route = {'state': str(state), 'match_id': match_id, 'slots': [1]}
        if record:
            atomic_json(directory / 'ingress.json', route)
        battle = self.create('--name', labels['vizdoom.runtime'],
                             *[item for key, value in labels.items() for item in ('--label', f'{key}={value}')])
        return match, directory, web, route, battle

    def relay(self, state, match_id, web):
        front = state / 'routes' / f'{match_id}-1'
        front.mkdir(parents=True, exist_ok=True)
        (front / 'active').touch()
        used = state / 'used' / match_id
        used.mkdir(parents=True, exist_ok=True)
        (used / '1').touch()
        owner, _, _ = owner_names(state)
        return front, self.create('--label', f'{LABEL}={owner}',
                                  '--mount', f'type=bind,src={front},dst=/front',
                                  '--mount', f'type=bind,src={web},dst=/human.sock,readonly')

    def close(self):
        for container in sorted(self.container_ids):
            self.remove(container)
        assert not any(self.remains(container) for container in self.container_ids)


def ownership_cases(root):
    fixtures = Fixtures(root)
    try:
        state = state_directory(root, 'legacy')
        match, _, web, route, battle = fixtures.job(state)
        _, _, survivor_web, survivor_route, survivor_battle = fixtures.job(state)
        survivor_front, survivor_relay = fixtures.relay(state, survivor_route['match_id'], survivor_web)
        front, wrong_relay = fixtures.relay(state, route['match_id'], survivor_web)
        code, rejected = recover(match, state)
        assert code == 1 and rejected['ingress']['step'] == 'route ownership'
        assert wrong_relay in rejected['ingress']['targets'] and (front / 'active').exists()
        assert fixtures.remains(wrong_relay) and fixtures.remains(battle)
        fixtures.remove(wrong_relay)
        _, verified_relay = fixtures.relay(state, route['match_id'], web)
        code, accepted = recover(match, state)
        assert code == 0 and not front.exists()
        assert not fixtures.remains(verified_relay) and not fixtures.remains(battle)

        early, early_dir, early_web, early_route, early_battle = fixtures.job(state, record=False)
        code, early_refusal = recover(early, state)
        direct_code, early_direct = recover_battle(early)
        assert code == direct_code == 1 and early_refusal['stage'] == early_direct['stage'] == 'ingress'
        assert fixtures.remains(early_battle)
        assert not (state / 'routes' / f"{early_route['match_id']}-1").exists()
        with StateLock(early), lock_state(state):
            for container in docker('ps', '-aq', '--no-trunc', '--filter',
                                    f'label={LABEL}={owner_names(state)[0]}').splitlines():
                record = json.loads(docker('inspect', container))[0]
                assert all(mount['Source'] != str(early_web) for mount in record['Mounts'])
            atomic_json(early_dir / 'ingress.json', early_route)
        assert recover(early, state)[0] == 0
        assert not fixtures.remains(early_battle)
        assert fixtures.remains(survivor_battle) and fixtures.remains(survivor_relay)
        assert (survivor_front / 'active').exists()

        before_relay, _, pending_web, pending_route, pending_battle = fixtures.job(state)
        empty_front = state / 'routes' / f"{pending_route['match_id']}-1"
        empty_front.mkdir()
        code, before_relay_refusal = recover(before_relay, state)
        assert code == 1 and str(empty_front) in before_relay_refusal['ingress']['targets']
        assert fixtures.remains(pending_battle) and not any(empty_front.iterdir())
        # Completed fixture commands and real Docker inventory establish the operator precondition.
        with lock_state(state):
            for container in docker('ps', '-aq', '--no-trunc', '--filter',
                                    f'label={LABEL}={owner_names(state)[0]}').splitlines():
                mounts = json.loads(docker('inspect', container))[0]['Mounts']
                assert all(mount['Source'] not in (str(empty_front), str(pending_web)) for mount in mounts)
            empty_front.rmdir()
        code, manual_recovery = recover(before_relay, state)
        assert code == 0 and not fixtures.remains(pending_battle)
        assert fixtures.remains(survivor_relay) and (survivor_front / 'active').exists()

        paired = state_directory(root, 'paired')
        match, directory, web, route, battle = fixtures.job(paired, record=False, paired=True)
        front, relay = fixtures.relay(paired, route['match_id'], web)
        code, unknown = recover(match, paired)
        assert code == 1 and str(directory / 'ingress.json') in unknown['jobs'][directory.name]['unverified']
        assert (front / 'active').exists() and fixtures.remains(relay) and fixtures.remains(battle)
        atomic_json(directory / 'ingress.json', route)
        code, resolved = recover(match, paired)
        assert code == 0 and not fixtures.remains(battle) and not fixtures.remains(relay)

        bad_ledgers = {}
        for fault in ('missing-record', 'missing-label', 'wrong-owner'):
            state_for_fault = state_directory(root, fault)
            match, directory, _, _, battle = fixtures.job(state_for_fault, paired=True)
            manifest = directory / 'ownership.json'
            original = json.loads(manifest.read_text())
            if fault == 'missing-record':
                manifest.unlink()
            else:
                invalid = dict(original['labels'])
                if fault == 'missing-label':
                    del invalid['vizdoom.runtime']
                else:
                    invalid['vizdoom.owner'] = 'b' * 32
                atomic_json(manifest, {'labels': invalid})
            direct_code, direct = recover_battle(match)
            human_code, human = recover(match, state_for_fault)
            assert direct_code == human_code == 1 and direct['stage'] == human['stage'] == 'ownership'
            for report in (direct, human):
                assert str(manifest) in report['jobs'][directory.name]['unverified']
            assert fixtures.remains(battle)
            atomic_json(manifest, original)
            assert recover(match, state_for_fault)[0] == 0 and not fixtures.remains(battle)
            bad_ledgers[fault] = {'direct': direct, 'human': human}

        return {'legacy_wrong_bind': rejected, 'legacy_verified_bind': accepted,
                'legacy_early': {'human': early_refusal, 'battle': early_direct,
                                 'operator_verified_and_recovered': True},
                'legacy_empty_route_before_create': before_relay_refusal,
                'legacy_empty_route_operator_recovered': manual_recovery,
                'shared_ingress_other_match_preserved': True,
                'paired_missing_route_record': unknown, 'paired_record_restored': resolved,
                'battle_unverified_ownership': bad_ledgers,
                'legacy_request_before_ownership': legacy_request_before_ownership(root)}
    finally:
        fixtures.close()


def creation_case(root, assets, kind):
    root.mkdir(mode=0o700)
    state, match = root / 'startup-ingress', root / 'startup-match'
    config = ROOT / 'docs/examples/match-duel-human-vs-ai.json'
    cert, key = root / 'cert.pem', root / 'key.pem'
    cert.touch()
    key.touch()  # The fault is injected before starting the edge or reading TLS files.
    prefix = ['network', 'create'] if kind == 'network' else ['create']
    with socket.socket() as port:
        port.bind(('127.0.0.1', 0))
        origin = f'https://127.0.0.1:{port.getsockname()[1]}'
    wrapper = root / 'docker'
    real_docker = shutil.which('docker')
    wrapper.write_text(f"""#!/usr/bin/env python3
import json
import os
from pathlib import Path
import sys
from time import monotonic, sleep

args = sys.argv[1:]
if args[:{len(prefix)}] == {prefix!r}:
    receipt = Path(__file__).with_name('invoked.json')
    receipt.write_text(json.dumps(args))
    deadline = monotonic() + 15
    while not receipt.with_name('release').exists() and monotonic() < deadline:
        sleep(.05)
    sys.exit(1)
os.execv({real_docker!r}, [{real_docker!r}, *args])
""")
    wrapper.chmod(0o700)
    read_fd, write_fd = os.pipe()
    operation = root / 'invoked.json'
    release = root / 'release'
    owner, edge, network = owner_names(state)
    owner_filter = ('--filter', f'label={LABEL}={owner}')
    child = None
    try:
        child = subprocess.Popen([*OPERATOR, 'run', *state_args(match, state), '--config', str(config),
                                 '--assets', str(assets), '--server-image', IMAGE, '--human-image', IMAGE,
                                 '--origin', origin, '--cert', str(cert), '--key', str(key),
                                 '--join-fd', str(write_fd)], pass_fds=(write_fd,), stdout=subprocess.DEVNULL,
                                 env=ENV | {'PATH': f"{root}:{ENV['PATH']}"})
        wait_for(lambda: operation.exists() and operation.stat().st_size)
        child.kill()
        assert child.wait(timeout=5) == -signal.SIGKILL
        code, locked = recover(match, state)
        assert code == 1 and 'already has an owner' in locked['error']
        release.touch()

        def after_cli():
            code, result = recover(match, state)
            return result if code == 1 and result['ingress'].get('step') == 'creation' else None

        pending = wait_for(after_cli)
        marker = json.loads((state / CREATION).read_text())
        assert marker['kind'] == kind and marker['name'] == (network if kind == 'network' else edge)
        inventory = ('network', 'ls', '-q') if kind == 'network' else ('ps', '-aq')
        assert not docker(*inventory, *owner_filter)
        docker(*json.loads(operation.read_text()))
        code, completed = recover(match, state)
        assert code == 0 and not (state / CREATION).exists()
        assert not docker('ps', '-aq', *owner_filter) and not docker('network', 'ls', '-q', *owner_filter)
        assert recover(match, state)[0] == 0
        return {'parent_sigkill_child_holds_flock': locked, 'cli_failure_daemon_outcome_unconfirmed': pending,
                'controlled_late_daemon_completion': completed, 'retry_success': True}
    finally:
        release.touch()
        if child is not None and child.poll() is None:
            child.kill()
            child.wait(timeout=5)
        containers = docker('ps', '-aq', '--no-trunc', *owner_filter).splitlines()
        if containers:
            docker('rm', '-f', *containers)
        for network_id in docker('network', 'ls', '-q', '--no-trunc', *owner_filter).splitlines():
            docker('network', 'rm', network_id)
        cert.unlink(missing_ok=True)
        key.unlink(missing_ok=True)


def main(args):
    root = Path(mkdtemp(prefix='ownership-', dir=args.output.resolve().parent))
    report = {'status': 'FAIL', 'git_sha': subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip(),
              'fixture_root': str(root), 'cases': {}}
    try:
        report['cases'].update(ownership_cases(root))
        for kind in ('network', 'container'):
            report['cases'][f'{kind}_creation'] = creation_case(root / kind, args.assets, kind)
        report['status'] = 'PASS'
    finally:
        atomic_json(args.output, report)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--assets', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    main(parser.parse_args())

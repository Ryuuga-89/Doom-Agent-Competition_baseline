"""Validate single-match lifecycle and recovery on a real local Docker daemon."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import platform
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import uuid

from vizdoom_battle.evaluation import evaluate
from vizdoom_battle.match_config import MatchConfig
from vizdoom_battle.match_runtime import MatchRuntime, MatchState
from vizdoom_battle.ownership import atomic_json, cleanup_containers, process_identity
from vizdoom_battle.participant_control import ParticipantState, PreparationPolicy
from vizdoom_battle.results import MatchResult, formal_result
from vizdoom_battle.sandbox import SandboxPolicy, docker, inspect
from validate_orchestrator import wait_for


def owned_ids(labels):
    filters = [part for key, value in labels.items() for part in ('--filter', f'label={key}={value}')]
    return docker('ps', '-aq', '--no-trunc', *filters).splitlines()


def prepared_match(root):
    prepared = next((root / 'jobs').glob('*/prepared.json'), None)
    if prepared is None:
        return None
    directory = prepared.parent
    labels = json.loads((directory / 'ownership.json').read_text())['labels']
    return directory, labels


def pending_match(root):
    directory, labels = prepared_match(root)
    runtime = labels['vizdoom.runtime']
    names = (f'{runtime}-a', f'{runtime}-b')
    records = [inspect(name) for name in names]
    ids = [record['Id'] for record in records]
    assert all(record['State']['Running'] for record in records)
    assert sorted(ids) == sorted(owned_ids(labels)), 'server exists before the gate'
    assert not (directory / 'starting.json').exists()
    assert not list((directory / 'resources').glob('*/uds/agent.sock'))
    assert not (directory / 'resources/results/recordings').exists()
    return (directory, labels, ids), names


def live_match(root):
    ready = next((root / 'jobs').glob('*/ready.json'), None)
    if ready is None:
        return None
    directory = ready.parent
    # A flushed history file proves that the game has advanced before fault injection.
    history = directory / 'resources/results/recordings/history.jsonl'
    if not history.exists() or history.stat().st_size == 0:
        return None
    names = json.loads(ready.read_text())['containers']
    labels = json.loads((directory / 'ownership.json').read_text())['labels']
    runtime = labels['vizdoom.runtime']
    assert names == [runtime, f'{runtime}-a', f'{runtime}-b']
    records = [inspect(name) for name in names]
    ids = [r['Id'] for r in records]
    assert len(ids) == 3 and sorted(ids) == sorted(owned_ids(labels))
    assert all(r['State']['Running'] and labels.items() <= r['Config']['Labels'].items() for r in records)
    assert all(r['HostConfig']['NetworkMode'] == 'none' for r in records)
    for slot, record in enumerate(records[1:]):
        mounts = {(mount['Source'], mount['Destination'], mount['RW']) for mount in record['Mounts']}
        assert mounts == {(str(directory / 'resources' / str(slot)), '/run/vizdoom', False),
                          (str(directory / 'resources' / f'p{slot}'), '/run/vizdoom-prepare', False)}
    return directory, labels, ids


def check_clean(live, result, sentinel, expected):
    directory, labels, container_ids = live
    if expected == 'orchestrator_restart':
        # The recovered worker may have durably recorded its SIGTERM interruption.
        assert result.reason in ('orchestrator_restart', 'runtime_error')
        assert result.failure_class == 'interrupted'
    else:
        assert result.reason == expected, result
    assert result.completed == (expected == 'time_limit')
    assert not result.cleanup['recovery']['containers_remaining']
    assert not result.cleanup['recovery']['filesystem_remaining']
    assert not (directory / 'resources').exists()
    worker = json.loads((directory / 'worker.json').read_text())
    assert process_identity(worker['pid']) != worker or Path(
        f"/proc/{worker['pid']}/stat").read_text().rsplit(')', 1)[1].split()[0] == 'Z'
    assert not owned_ids(labels)
    assert inspect(sentinel)['State']['Running']
    return {'status': 'passed', 'labels': labels, 'container_ids': container_ids,
            'unowned_container_running': True, 'result': result.model_dump(mode='json')}


def run_case(mode, config, root, args, sentinel):
    runtime = MatchRuntime(config, assets=args.assets, server_image=args.server_image, state_dir=root)
    runtime.prepare()
    assert runtime.status() == MatchState.WAITING_READY and prepared_match(root)
    wait_for(lambda: runtime.participant_states() == (ParticipantState.READY,) * 2, 15)
    pending_match(root)
    with ThreadPoolExecutor() as pool:
        future = pool.submit(runtime.run)
        try:
            live = wait_for(lambda: live_match(root) if runtime.status() == MatchState.RUNNING else None, 45)
            if mode == 'stop':
                runtime.stop()
            elif mode == 'worker-crash':
                identity = json.loads((live[0] / 'worker.json').read_text())
                assert process_identity(identity['pid']) == identity
                os.kill(identity['pid'], signal.SIGKILL)
            result = future.result(timeout=120)
        finally:
            runtime.stop()
    assert runtime.result() == result
    assert runtime.status() == (MatchState.COMPLETED if mode == 'normal' else MatchState.ABORTED)
    return check_clean(live, result, sentinel, {'normal': 'time_limit', 'stop': 'cancelled',
                                               'worker-crash': 'worker_crash'}[mode])


def prep_case(mode, config, root, args, sentinel, fixtures):
    fixture = {'fail': 'fail', 'disconnect': 'disconnect', 'reset-disconnect': 'reset'}.get(mode, 'delay')
    data = config.model_dump(mode='json')
    data['participants'][1]['image'] = fixtures[fixture]
    match = MatchConfig.model_validate(data)
    runtime = MatchRuntime(match, assets=args.assets, server_image=args.server_image, state_dir=root,
                           preparation=PreparationPolicy(seconds=8 if mode == 'prepare-timeout' else 40))
    runtime.prepare()
    try:
        assert runtime.status() == MatchState.WAITING_READY
        expected_before = (ParticipantState.READY, ParticipantState.READY
                           if fixture in ('disconnect', 'reset') else ParticipantState.PREPARING)
        wait_for(lambda: runtime.participant_states() == expected_before, 5)
        live, names = pending_match(root)
        observed = []
        # Leave run unauthorized for the post-READY disconnect and prepare-only stop cases.
        with ThreadPoolExecutor() as pool:
            future = pool.submit(runtime.run) if mode in ('delay', 'prepare-timeout', 'fail', 'reset-disconnect') else None
            try:
                if mode == 'delay':
                    wait_for(lambda: (live[0] / 'run.requested').exists(), 5)
                    started = time.monotonic()
                    for _ in range(8):
                        assert pending_match(root)[0] == live
                        assert runtime.participant_states() == expected_before
                        observed.append({'elapsed_seconds': round(time.monotonic() - started, 3),
                                         'owned_roles': ['agent-0', 'agent-1'], 'game_io_sockets': 0,
                                         'engine_recording': False, 'states': list(expected_before)})
                        time.sleep(.2)
                    docker('exec', names[1], 'touch', '/tmp/proceed')
                    live = wait_for(lambda: live_match(root), 30)
                if mode in ('fail', 'disconnect'):
                    docker('exec', names[1], 'touch', '/tmp/proceed')
                if mode == 'prepare-stop':
                    runtime.stop()
                if mode == 'prepare-agent-crash':
                    docker('kill', names[1])
                if mode == 'prepare-worker-crash':
                    identity = json.loads((live[0] / 'worker.json').read_text())
                    assert process_identity(identity['pid']) == identity
                    os.kill(identity['pid'], signal.SIGKILL)
                if mode == 'reset-disconnect':
                    wait_for(lambda: docker('exec', names[1], 'python', '-c',
                             "from pathlib import Path; print(Path('/tmp/reset-entered').exists())") == 'True', 20)
                    wait_for(lambda: runtime.status() == MatchState.STARTING, 5)
                    assert not (live[0] / 'ready.json').exists()
                    docker('exec', names[1], 'touch', '/tmp/proceed')
                if future is None:
                    wait_for(runtime.result, 30)
                    result = runtime.run()
                else:
                    result = future.result(timeout=100)
            finally:
                runtime.stop()
    finally:
        runtime.stop()
    expected = {'delay': 'time_limit', 'fail': 'participant_prepare_failed', 'prepare-timeout': 'prepare_timeout',
                'prepare-stop': 'cancelled', 'disconnect': 'participant_disconnected',
                'reset-disconnect': 'participant_disconnected', 'prepare-agent-crash': 'participant_exited',
                'prepare-worker-crash': 'worker_crash'}[mode]
    evidence = check_clean(live, result, sentinel, expected)
    assert result.game_tics == (8400 if mode == 'delay' else 0)
    states = runtime.participant_states()
    failed = ('fail', 'prepare-timeout', 'disconnect', 'reset-disconnect', 'prepare-agent-crash')
    assert states[1] == (ParticipantState.FAILED if mode in failed else ParticipantState.STOPPING), states
    assert states[0] == ParticipantState.STOPPING
    evidence['participant_states'] = states
    evidence['pre_ready_observations'] = observed
    if mode != 'delay':
        evidence['started_game_io'] = (live[0] / 'ready.json').exists()
        assert not evidence['started_game_io']
    return evidence


def legacy_case(image, config, root, args):
    data = config.model_dump(mode='json')
    data['participants'][1]['image'] = image
    match = MatchConfig.model_validate(data)
    runtime = MatchRuntime(match, assets=args.assets, server_image=args.server_image, state_dir=root,
                           policy=SandboxPolicy(memory=1024**3, pids=64),
                           preparation=PreparationPolicy(legacy_slots=(1,)))
    runtime.prepare()
    try:
        wait_for(lambda: runtime.participant_states() == (ParticipantState.READY, ParticipantState.PREPARING), 15)
        directory, labels = prepared_match(root)
        runtime_name = labels['vizdoom.runtime']
        assert inspect(runtime_name + '-b')['State']['Status'] == 'created'
        snapshot = json.loads((directory / 'participants.json').read_text())
        assert snapshot[1]['mode'] == 'legacy'
        result = runtime.run()
        assert result.completed and result.game_tics == 8400, result
        assert not owned_ids(labels) and not (directory / 'resources').exists()
        assert not result.cleanup['recovery']['containers_remaining']
        assert not result.cleanup['recovery']['filesystem_remaining']
        return {'status': 'passed', 'before_run': snapshot, 'result': result.model_dump(mode='json')}
    finally:
        runtime.stop()


def fixture_images(base, image, fixtures):
    shutil.copyfile(Path(__file__).with_name('validation62_agent.py'), base / 'agent.py')
    for mode, name in fixtures.items():
        content = f'FROM {image}\nCOPY agent.py /app/validation62_agent.py\nENTRYPOINT ' + json.dumps(
            ['python', '/app/validation62_agent.py', '--fixture', mode])
        subprocess.run(['docker', 'build', '-t', name, '-f', '-', str(base)],
                       input=content, text=True, check=True, timeout=60)


def recover(root):
    subprocess.run([sys.executable, '-m', 'vizdoom_battle.orchestrator', '--state-dir', str(root), '--recover'],
                   stdout=subprocess.DEVNULL, check=True, timeout=60)


def cli_case(mode, config, root, args, sentinel):
    config_file = root.with_suffix('.json')
    atomic_json(config_file, config.model_dump(mode='json'))
    command = [sys.executable, '-m', 'vizdoom_battle.match_runtime', '--config', str(config_file),
               '--assets', str(args.assets), '--server-image', args.server_image, '--state-dir', str(root)]
    with subprocess.Popen(command, stdout=subprocess.PIPE, text=True) as process:
        try:
            live = wait_for(lambda: live_match(root), 45)
            if mode == 'cli-stop':
                process.terminate()
                stdout, _ = process.communicate(timeout=45)
                assert process.returncode == 1
                return check_clean(live, MatchResult.model_validate_json(stdout), sentinel, 'cancelled')
            process.kill()
            assert process.wait(timeout=5) == -signal.SIGKILL
            recover(root)
            recover(root)
            result = formal_result(config, json.loads((live[0] / 'result.json').read_text()))
            return check_clean(live, result, sentinel, 'orchestrator_restart')
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)
            if list((root / 'jobs').glob('*/resources')):
                recover(root)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--assets', type=Path, required=True)
    parser.add_argument('--server-image', required=True)
    parser.add_argument('--agent-image', required=True)
    parser.add_argument('--legacy-agent-image')
    parser.add_argument('--sf-image')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    example = Path(__file__).resolve().parents[2] / 'docs/examples/match-docker-random.json'
    payload = json.loads(example.read_text())
    for participant in payload['participants']:
        participant['image'] = args.agent_image
    payload['recording'] = {'actions': True}
    config = MatchConfig.model_validate_json(json.dumps(payload))
    image_tags = [image for image in (args.server_image, args.agent_image, args.legacy_agent_image, args.sf_image) if image]
    report = {'ok': False, 'command': sys.argv, 'environment': {'platform': platform.platform(),
              'python': platform.python_version(), 'docker': docker('version', '--format', '{{.Server.Version}}'),
              'git_sha': subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip(),
              'images': {image: json.loads(docker('image', 'inspect', image))[0]['Id'] for image in image_tags}},
              'cases': {}}
    token = uuid.uuid4().hex
    labels = {'vizdoom.owner': f'validation-{token}', 'vizdoom.match': config.match_id,
              'vizdoom.runtime': f'vz-{token}-server'}
    flags = [part for key, value in labels.items() for part in ('--label', f'{key}={value}')]
    sentinel = docker('create', '--pull', 'never', '--name', labels['vizdoom.runtime'],
                      *SandboxPolicy().flags(os.getuid(), os.getgid()), *flags,
                      '--entrypoint', 'python', args.server_image, '-c', 'import time; time.sleep(600)')
    fixtures = {mode: f"vizdoom-ready-fixture:{labels['vizdoom.owner']}-{mode}"
                for mode in ('delay', 'fail', 'disconnect', 'reset')}
    try:
        docker('start', sentinel)
        with tempfile.TemporaryDirectory(prefix='v62-') as temporary:
            base = Path(temporary)
            build = base / 'build'
            build.mkdir()
            fixture_images(build, args.agent_image, fixtures)
            for mode in ('normal', 'stop', 'worker-crash', 'cli-stop', 'restart'):
                print(f'validating {mode}', flush=True)
                root = Path(temporary) / mode
                check = cli_case if mode in ('cli-stop', 'restart') else run_case
                case = check(mode, config, root, args, sentinel)
                if mode != 'normal':
                    full = report['cases']['normal']['result']['recording']['recovered_bytes']
                    assert 0 < case['result']['recording']['recovered_bytes'] < full, mode
                    assert case['result']['recording']['partial'], mode
                report['cases'][mode] = case
                atomic_json(args.output / 'results.json', report)
            for mode in ('delay', 'fail', 'prepare-timeout', 'prepare-stop', 'disconnect', 'reset-disconnect',
                         'prepare-agent-crash', 'prepare-worker-crash'):
                print(f'validating {mode}', flush=True)
                report['cases'][mode] = prep_case(mode, config, base / mode, args, sentinel, fixtures)
                atomic_json(args.output / 'results.json', report)
            for mode, image in (('legacy-random', args.legacy_agent_image), ('legacy-sf', args.sf_image)):
                if image:
                    print(f'validating {mode}', flush=True)
                    report['cases'][mode] = legacy_case(image, config, base / mode, args)
                    atomic_json(args.output / 'results.json', report)
            print('validating evaluation compatibility', flush=True)
            formal = evaluate(config, assets=args.assets, server_image=args.server_image,
                              state_dir=Path(temporary) / 'eval')[config.match_id].model_dump(mode='json')
            normal = report['cases']['normal']['result']
            for key in ('schema_version', 'match_id', 'seed', 'game_profile', 'participants', 'completed',
                        'reason', 'game_tics', 'decisions', 'provenance'):
                assert formal[key] == normal[key], key
            assert formal['game_tics'] == 8400
            for source in ('runtime', 'recovery'):
                assert not formal['cleanup'][source]['containers_remaining']
                assert not formal['cleanup'][source]['filesystem_remaining']
            report['cases']['evaluation'] = {'status': 'passed', 'result': formal}
        report['ok'] = True
    finally:
        try:
            assert not cleanup_containers(labels)[2]
            for image in fixtures.values():
                if image in docker('image', 'ls', '--format', '{{.Repository}}:{{.Tag}}', image).splitlines():
                    docker('image', 'rm', image)
        finally:
            atomic_json(args.output / 'results.json', report)


if __name__ == '__main__':
    main()

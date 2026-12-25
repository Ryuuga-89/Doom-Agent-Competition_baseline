"""Budget, fairness, lifecycle and ownership checks without Docker."""

import errno
import io
import json
import os
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from pydantic import ValidationError

from vizdoom_battle import container_human, lifecycle, orchestrator as orch, ownership, sandbox
from vizdoom_battle.lifecycle import PROTOCOL, WORKER, admit_worker, ingress_phase, permit_worker, worker_lock
from vizdoom_battle.match_config import MatchConfig
from vizdoom_battle.ownership import (RecoveryUnverified, StateLock, atomic_json, cleanup_containers, job_ownership,
                                      process_identity, recover_job, stop_process)
from vizdoom_battle.sandbox import SandboxPolicy
from test_sandbox import example_match


def job(index, **policy):
    match = example_match().model_copy(update={'match_id': f'match-{index}', 'seed': index})
    return orch.Job(match=match, policy=SandboxPolicy(**policy))


@pytest.mark.parametrize('limits', [{'max_concurrent': 0}, {'cpus': float('nan')}, {'memory': 1}])
def test_invalid_limits(limits):
    with pytest.raises(ValidationError):
        orch.Limits(**limits)


def test_reservations_and_budget():
    a, b = job(1), job(2, cpus=2, memory=512 * 1024**2)
    assert a.reservation() == (4, 1536 * 1024**2)
    assert b.reservation() == (6, 2 * 1024**3)
    assert not orch.fits(b, [a], orch.Limits(cpus=9))
    assert not orch.fits(b, [a], orch.Limits(cpus=10, memory=3 * 1024**3))
    assert orch.fits(b, [a], orch.Limits(cpus=10))
    assert not orch.fits(a, [a], orch.Limits(max_concurrent=1))


def test_reject_unrunnable_and_duplicate_before_resources(tmp_path):
    for jobs, limits in (([job(1), job(1)], orch.Limits()), ([job(1)], orch.Limits(cpus=1))):
        with pytest.raises(ValueError):
            orch.run_batch(jobs, tmp_path, 'fixture', tmp_path / 'state', limits=limits)
    assert not (tmp_path / 'state').exists()


def test_exclusive_private_state(tmp_path):
    with StateLock(tmp_path / 'private'):
        with pytest.raises(RuntimeError, match='another orchestrator'):
            with StateLock(tmp_path / 'private'):
                pass
    (tmp_path / 'public').mkdir(mode=0o755)
    with pytest.raises(ValueError, match='private'):
        with StateLock(tmp_path / 'public'):
            pass


def test_pid_reuse_does_not_signal(monkeypatch):
    identity = process_identity(__import__('os').getpid())
    identity['start'] = 'wrong-start-time'
    monkeypatch.setattr('os.kill', lambda *a: pytest.fail('signalled unrelated process'))
    stop_process(identity)


def competition_recovery_job(tmp_path):
    examples = Path(__file__).parents[2] / 'docs/examples'
    match = MatchConfig.model_validate_json((examples / 'match-competition-ai-vs-ai.json').read_text())
    policy = SandboxPolicy.model_validate_json((examples / 'competition-sandbox.json').read_text())
    directory = owned_job(tmp_path, match)
    labels = job_ownership(directory)
    atomic_json(directory / 'request.json', {'job': orch.Job(match=match, policy=policy).model_dump(mode='json'),
                                             PROTOCOL: 1})
    admit_worker(directory, labels['vizdoom.runtime'])
    resources = directory / 'resources'
    output = resources / 'results'
    output.mkdir(parents=True)
    images = ['sha256:' + char * 64 for char in 'abc']
    atomic_json(resources / 'images.json', images)
    atomic_json(output / 'start', {'wall_deadline': 235.})
    return directory, match, images


def competition_completion(match, completion_at=235.):
    return {
        'match_id': match.match_id, 'seed': match.seed,
        'profile_id': match.game_profile.id, 'profile_version': match.game_profile.version,
        'participants': [participant.id for participant in match.participants],
        'completed': True, 'reason': 'time_limit', 'completed_at': completion_at,
        'game_tics': 4200, 'decisions': 1050,
        'execution': {'match_started': True, 'game_completed': True, 'participant_failures': []},
    }


@pytest.mark.parametrize('completion_at', [235., 235.001])
def test_competition_recover_on_replacement_host(tmp_path, monkeypatch, completion_at):
    directory, match, images = competition_recovery_job(tmp_path)
    resources = directory / 'resources'
    output = resources / 'results'
    checkpoint = competition_completion(match, completion_at)
    atomic_json(output / 'result.json', checkpoint)
    identity = {**process_identity(os.getpid()), 'boot': 'previous-boot'}
    permit_worker(directory, identity)
    atomic_json(directory / 'worker.json', identity)
    monkeypatch.setattr('os.kill', lambda *args: pytest.fail('signalled PID from a previous boot'))
    formal = tmp_path / 'evaluation.json'
    monkeypatch.setattr('sys.argv', ['orchestrator', '--state-dir', str(tmp_path), '--recover'])

    def unavailable(*args, **kwargs):
        if completion_at == 235.:
            assert json.loads((directory / 'result.json').read_text())['completed']
        raise RuntimeError('Docker state unavailable')

    monkeypatch.setattr(sandbox, 'docker', unavailable)
    with pytest.raises(RuntimeError, match='Docker state unavailable'):
        orch.main()
    assert output.exists()
    if completion_at == 235.:
        original = formal.read_bytes()
        recovered = json.loads(original)['results'][match.match_id]
        assert recovered['resources']['execution'] == checkpoint['execution']
        assert recovered['provenance']['resolved_images'] == images
        assert recovered['cleanup']['recovery']['containers_remaining'] == ['unverified']
        assert json.loads((directory / 'result.json').read_text())['completed']
    else:
        assert not formal.exists()
    monkeypatch.setattr(sandbox, 'docker', lambda *args, **kwargs: '')
    orch.main()
    assert not resources.exists()
    if completion_at == 235.:
        assert formal.read_bytes() == original
    else:
        recovered = json.loads(formal.read_text())['results'][match.match_id]
        assert recovered['reason'] == 'wall_timeout'
        assert recovered['outcome'] == 'aborted' and recovered['winner_slot'] is None
        assert recovered['resources']['execution'] == {**checkpoint['execution'], 'game_completed': False}


@pytest.mark.parametrize('read_failure', [False, True])
def test_competition_rechecks_after_stopping_server(tmp_path, monkeypatch, capsys, read_failure):
    directory, match, _ = competition_recovery_job(tmp_path)
    identity = process_identity(os.getpid())
    permit_worker(directory, identity)
    atomic_json(directory / 'worker.json', identity)
    worker_stopped = False
    removed = False
    labels = job_ownership(directory)
    resources = directory / 'resources'
    checkpoint = resources / 'results/result.json'
    checkpoint.with_name('running').touch()
    cid = 'c' * 64

    def stop_worker(record):
        nonlocal worker_stopped
        assert record == identity
        worker_stopped = True

    def docker(command, *args, **kwargs):
        nonlocal removed
        assert worker_stopped
        if command == 'ps':
            return '' if removed else cid
        if command == 'inspect':
            return json.dumps([{'Id': cid, 'Name': '/' + labels['vizdoom.runtime'],
                                'Config': {'Labels': labels}, 'State': {'Running': True}}])
        if command == 'rm':
            atomic_json(checkpoint, competition_completion(match))
            removed = True
        return ''

    monkeypatch.setattr(lifecycle, 'stop_process', stop_worker)
    monkeypatch.setattr(sandbox, 'docker', docker)
    monkeypatch.setattr('sys.argv', ['orchestrator', '--state-dir', str(tmp_path), '--recover'])
    formal = tmp_path / 'evaluation.json'
    if read_failure:
        with monkeypatch.context() as fault:
            fault.setattr(sandbox, 'read_server_result', Mock(side_effect=PermissionError('transient read error')))
            with pytest.raises(SystemExit) as error:
                orch.main()
        assert error.value.code == 1
        report = json.loads(capsys.readouterr().out)
        assert report['stage'] == 'result'
        assert report['jobs'][directory.name]['filesystem_remaining'] == [str(resources)]
        assert checkpoint.is_file() and not formal.exists()

    orch.main()
    assert not resources.exists()
    assert json.loads(formal.read_text())['results'][match.match_id]['completed']


@pytest.mark.parametrize('entry_point', ['recover', 'publish', 'batch'])
def test_job_listing_io_error_requires_recovery_of_same_state(tmp_path, monkeypatch, capsys, entry_point):
    directory, match, _ = competition_recovery_job(tmp_path)
    checkpoint = directory / 'resources/results/result.json'
    atomic_json(checkpoint, competition_completion(match))
    output = tmp_path / 'evaluation.json'
    jobs = tmp_path / 'jobs'
    scans = 0

    def inject_error(scan):
        def read(path, *args, **kwargs):
            nonlocal scans
            if not isinstance(path, int) and Path(path) == jobs:
                scans += 1
                if scans == (2 if entry_point == 'publish' else 1):
                    raise OSError(errno.EIO, 'temporary jobs read failure')
            return scan(path, *args, **kwargs)
        return read

    docker = Mock(return_value='')
    monkeypatch.setattr(sandbox, 'docker', docker)
    monkeypatch.setattr(os, 'listdir', inject_error(os.listdir))
    monkeypatch.setattr(os, 'scandir', inject_error(os.scandir))
    monkeypatch.setattr('sys.argv', ['orchestrator', '--state-dir', str(tmp_path), '--recover'])
    if entry_point == 'batch':
        monkeypatch.setattr(orch, 'validate_state_path', lambda _: None)
        with pytest.raises(RecoveryUnverified, match='ownership unverified'):
            orch.run_batch([job(1)], tmp_path, 'fixture', tmp_path)
    else:
        with pytest.raises(SystemExit) as error:
            orch.main()
        assert error.value.code == 1
        report = json.loads(capsys.readouterr().out)
        assert report['status'] == 'failed' and report['stage'] == 'ownership'
        assert report['jobs']['jobs']['unverified'] == [str(jobs)]
    assert not output.exists()
    if entry_point != 'publish':
        docker.assert_not_called()
        assert checkpoint.is_file()
    else:
        assert json.loads((directory / 'result.json').read_text())['completed']

    orch.main()
    result = json.loads(output.read_text())['results'][match.match_id]
    assert result['completed'] and not (directory / 'resources').exists()


@pytest.mark.parametrize('evidence', ['server_result', 'worker_result', 'running_marker', 'start_permission'])
def test_competition_recovers_started_abort_only_after_teardown(tmp_path, monkeypatch, evidence):
    directory, match, _ = competition_recovery_job(tmp_path)
    resources = directory / 'resources'
    results = resources / 'results'
    execution = {'match_started': True, 'game_completed': False, 'participant_failures': []}
    aborted = {**competition_completion(match), 'reason': 'worker_error', 'completed': False,
               'execution': execution, 'game_tics': 12, 'decisions': 3}
    aborted.pop('completed_at')
    if evidence == 'server_result':
        atomic_json(results / 'result.json', aborted)
    elif evidence == 'worker_result':
        atomic_json(directory / 'result.json', aborted)
    elif evidence == 'running_marker':
        (results / 'running').touch()
    else:
        (results / 'reset').touch()
        atomic_json(directory / 'ready.json', {})
        atomic_json(directory / 'starting.json', {})

    formal = tmp_path / 'evaluation.json'
    monkeypatch.setattr('sys.argv', ['orchestrator', '--state-dir', str(tmp_path), '--recover'])
    monkeypatch.setattr(sandbox, 'docker', Mock(side_effect=RuntimeError('Docker state unavailable')))
    with pytest.raises(RuntimeError, match='Docker state unavailable'):
        orch.main()
    assert resources.exists() and not formal.exists()

    remove = ownership.shutil.rmtree

    def check_durable_result(path):
        if path == resources and evidence != 'start_permission':
            saved = json.loads((directory / 'result.json').read_text())
            assert saved['execution'] == execution and not saved['completed']
        remove(path)

    monkeypatch.setattr(ownership.shutil, 'rmtree', check_durable_result)
    monkeypatch.setattr(sandbox, 'docker', Mock(return_value=''))
    orch.main()
    assert not resources.exists()
    if evidence == 'start_permission':
        assert not formal.exists()
    else:
        payload = json.loads(formal.read_text())
        recovered = payload['results'][match.match_id]
        assert payload['schema_version'] == 1
        assert recovered['resources']['execution'] == execution
        assert recovered['outcome'] == 'aborted' and recovered['winner_slot'] is None
        assert recovered['game_tics'] == (0 if evidence == 'running_marker' else 12)
        orch.main()
        assert json.loads(formal.read_text()) == payload


def test_unreadable_competition_start_marker_is_not_absent(tmp_path, monkeypatch, capsys):
    directory, match, _ = competition_recovery_job(tmp_path)
    running = directory / 'resources/results/running'
    running.touch()
    monkeypatch.setattr(sandbox, 'docker', Mock(return_value=''))
    monkeypatch.setattr('sys.argv', ['orchestrator', '--state-dir', str(tmp_path), '--recover'])
    lstat = Path.lstat

    def unavailable(path, *args, **kwargs):
        if path == running:
            raise OSError(errno.EIO, 'temporary start marker read failure')
        return lstat(path, *args, **kwargs)

    with monkeypatch.context() as fault:
        fault.setattr(Path, 'lstat', unavailable)
        with pytest.raises(SystemExit) as error:
            orch.main()
    assert error.value.code == 1
    assert json.loads(capsys.readouterr().out)['stage'] == 'result'
    assert running.is_file() and not (tmp_path / 'evaluation.json').exists()

    orch.main()
    result = json.loads((tmp_path / 'evaluation.json').read_text())['results'][match.match_id]
    assert result['resources']['execution']['match_started'] is True


def test_competition_recovers_prestart_oom_before_removing_container(tmp_path, monkeypatch):
    directory, match, images = competition_recovery_job(tmp_path)
    labels = job_ownership(directory)
    (directory / 'resources/results/start').write_text('')  # Legacy start marker.
    removed = False
    cid = 'd' * 64
    failure = {'slot': 0, 'phase': 'prepare', 'reason': 'oom'}

    def docker(command, *args, **kwargs):
        nonlocal removed
        if command == 'ps':
            return '' if removed else cid
        if command == 'inspect':
            return json.dumps([{'Id': cid, 'Name': '/' + labels['vizdoom.runtime'] + '-a',
                                'Config': {'Labels': labels}, 'State': {'Running': False, 'OOMKilled': True}}])
        if command == 'rm':
            saved = json.loads((directory / 'result.json').read_text())
            assert saved['execution']['participant_failures'] == [failure]
            removed = True
        return ''

    monkeypatch.setattr(sandbox, 'docker', docker)
    monkeypatch.setattr('sys.argv', ['orchestrator', '--state-dir', str(tmp_path), '--recover'])
    orch.main()
    formal = json.loads((tmp_path / 'evaluation.json').read_text())['results'][match.match_id]
    assert formal['resources']['execution']['participant_failures'] == [failure]
    assert formal['provenance']['resolved_images'] == images
    assert removed and not (directory / 'resources').exists()


def test_cleanup_removes_server_before_agents_regardless_of_ps_order(monkeypatch):
    labels = {'vizdoom.owner': 'owner', 'vizdoom.match': 'match', 'vizdoom.runtime': 'runtime'}
    server_id, agent_a, agent_b = '1' * 64, 'a' * 64, 'b' * 64
    active = {agent_b: '/runtime-b', agent_a: '/runtime-a', server_id: '/runtime'}
    removed = []

    def docker(command, *args, **kwargs):
        if command == 'ps':
            return '\n'.join(active)
        if command == 'inspect':
            cid = args[0]
            return json.dumps([{'Id': cid, 'Name': active[cid], 'Config': {'Labels': labels}, 'State': {}}])
        if command == 'rm':
            cid = args[-1]
            removed.append(cid)
            active.pop(cid)
        return ''

    monkeypatch.setattr(sandbox, 'docker', docker)
    assert cleanup_containers(labels)[2] == []
    assert removed == [server_id, agent_a, agent_b]


@pytest.mark.parametrize('mode', ['rm_error', 'still_listed'])
def test_competition_recovery_retains_agents_when_server_removal_fails(tmp_path, monkeypatch, mode):
    directory, match, _ = competition_recovery_job(tmp_path)
    labels = job_ownership(directory)
    runtime = '/' + labels['vizdoom.runtime']
    resources = directory / 'resources'
    checkpoint = resources / 'results/result.json'
    checkpoint.with_name('running').touch()
    server_id, agent_a, agent_b = '1' * 64, 'a' * 64, 'b' * 64
    names = {agent_b: runtime + '-b', server_id: runtime, agent_a: runtime + '-a'}
    active = [agent_b, agent_a, server_id]
    fail_server = True
    removed = []

    def docker(command, *args, **kwargs):
        if command == 'ps':
            return '\n'.join(active)
        if command == 'inspect':
            cid = args[0]
            return json.dumps([{'Id': cid, 'Name': names[cid], 'Config': {'Labels': labels},
                                'State': {'Running': True, 'OOMKilled': False}}])
        if command == 'rm':
            cid = args[-1]
            if cid == server_id and fail_server:
                if mode == 'rm_error':
                    raise RuntimeError('server stop failed')
                return ''
            if cid in (agent_a, agent_b) and server_id in active:
                atomic_json(checkpoint, {
                    'match_id': match.match_id, 'seed': match.seed,
                    'profile_id': match.game_profile.id, 'profile_version': match.game_profile.version,
                    'participants': [p.id for p in match.participants],
                    'completed': False, 'reason': 'agent_error',
                    'execution': {'match_started': True, 'game_completed': False, 'participant_failures': [
                        {'slot': 0 if cid == agent_a else 1, 'phase': 'running',
                         'reason': 'participant_disconnected'}]},
                })
                pytest.fail('removed agent while battle server was still running')
            removed.append(cid)
            active.remove(cid)
        return ''

    monkeypatch.setattr(sandbox, 'docker', docker)
    first = recover_job(directory)
    assert first['containers_remaining'] == sorted([server_id, agent_a, agent_b])
    assert first['filesystem_remaining'] == [str(resources)]
    assert removed == [] and not checkpoint.exists()
    assert resources.exists()

    fail_server = False
    monkeypatch.setattr('sys.argv', ['orchestrator', '--state-dir', str(tmp_path), '--recover'])
    orch.main()
    assert removed == [server_id, agent_a, agent_b]
    assert not resources.exists()
    formal = json.loads((tmp_path / 'evaluation.json').read_text())['results'][match.match_id]
    assert formal['outcome'] == 'aborted'
    assert formal['resources']['execution']['match_started'] is True
    assert formal['resources']['execution']['participant_failures'] == []


def test_cleanup_only_verified_immutable_id(monkeypatch):
    calls = []
    cid = 'a' * 64
    labels = {'vizdoom.owner': 'owner', 'vizdoom.match': 'match', 'vizdoom.runtime': 'runtime'}
    removed = False
    def docker(*args, **kwargs):
        nonlocal removed
        calls.append(args)
        if args[0] == 'ps':
            assert all(f'label={k}={v}' in args for k, v in labels.items())
            return '' if removed else cid
        if args[0] == 'inspect':
            return json.dumps([{'Id': cid, 'Name': '/runtime', 'Config': {'Labels': labels}, 'State': {}}])
        if args[0] == 'rm':
            assert args[-1] == cid
            removed = True
        return ''
    monkeypatch.setattr(sandbox, 'docker', docker)
    assert cleanup_containers(labels)[2] == []
    assert len([c for c in calls if c[0] == 'rm']) == 1


def test_mismatched_owner_never_removed(monkeypatch):
    labels = {'vizdoom.owner': 'ours', 'vizdoom.match': 'match', 'vizdoom.runtime': 'runtime'}
    def docker(*args, **kwargs):
        if args[0] == 'ps':
            return 'a' * 64
        if args[0] == 'inspect':
            return json.dumps([{'Id': 'a' * 64, 'Config': {'Labels': {'vizdoom.owner': 'other'}}}])
        pytest.fail('unowned container touched')
    monkeypatch.setattr(sandbox, 'docker', docker)
    with pytest.raises(RuntimeError, match='ownership mismatch'):
        cleanup_containers(labels)


def test_daemon_error_is_not_cleanup_success(monkeypatch):
    def unavailable(*a, **k):
        raise RuntimeError('daemon unavailable')
    monkeypatch.setattr(sandbox, 'docker', unavailable)
    with pytest.raises(RuntimeError, match='daemon unavailable'):
        cleanup_containers({'vizdoom.owner': 'ours', 'vizdoom.match': 'match', 'vizdoom.runtime': 'runtime'})


def owned_job(root, match):
    directory = root / 'jobs' / ('a' * 32)
    directory.mkdir(parents=True)
    owner = 'b' * 32
    atomic_json(root / 'owner.json', {'id': owner})
    atomic_json(directory / 'request.json', {'job': {'match': match.model_dump(mode='json')}})
    atomic_json(directory / 'ownership.json', {'labels': {
        'vizdoom.owner': owner, 'vizdoom.match': match.match_id, 'vizdoom.runtime': f'vz-{directory.name}-server'}})
    return directory


def record_stopped_worker(directory):
    atomic_json(directory / 'worker.json', {'pid': 2**30, 'start': '1', 'boot': 'fixture', 'uid': os.getuid()})


@pytest.mark.parametrize('damage', ['owner', 'match', 'runtime', 'missing-label', 'missing-record'])
def test_recovery_requires_original_job_ownership(tmp_path, monkeypatch, damage):
    directory = owned_job(tmp_path, example_match())
    path = directory / 'ownership.json'
    labels = job_ownership(directory)
    if damage == 'missing-record':
        path.unlink()
    elif damage == 'missing-label':
        del labels['vizdoom.runtime']
        atomic_json(path, {'labels': labels})
    else:
        labels[f'vizdoom.{damage}'] = 'different'
        atomic_json(path, {'labels': labels})
    monkeypatch.setattr(sandbox, 'docker', lambda *args: pytest.fail('unowned Docker resources touched'))
    with pytest.raises(RecoveryUnverified, match='ownership unverified') as failure:
        orch.recover_all(tmp_path)
    assert str(path) in failure.value.targets
    assert failure.value.report()['containers_remaining'] == ['unverified']


def test_recovery_skips_provably_unpublished_jobs(tmp_path, monkeypatch):
    (tmp_path / '.admitting-owned').mkdir()
    legacy = tmp_path / 'jobs' / ('a' * 32)
    legacy.mkdir(parents=True)
    (legacy / 'request.pending').touch()
    monkeypatch.setattr(sandbox, 'docker', lambda *args: pytest.fail('unpublished job touched Docker'))
    assert orch.recover_all(tmp_path) == {}
    (legacy / 'worker.log').touch()
    with pytest.raises(RecoveryUnverified, match='ownership unverified'):
        orch.recover_all(tmp_path)


def test_admitted_worker_is_fenced_before_late_handshake(tmp_path, monkeypatch):
    directory = owned_job(tmp_path, example_match())
    labels = job_ownership(directory)
    request = directory / 'request.json'
    atomic_json(request, {**json.loads(request.read_text()), PROTOCOL: 1})
    admit_worker(directory, labels['vizdoom.runtime'])
    monkeypatch.setattr(sandbox, 'docker', lambda *args: '')
    assert not recover_job(directory)['containers_remaining']
    assert json.loads((directory / WORKER).read_text())['state'] == 'closed'
    monkeypatch.setattr(orch.sys, 'stdin', io.StringIO('go'))
    monkeypatch.setattr(orch, 'run_worker', lambda *args: pytest.fail('worker started after recovery'))
    orch.worker(directory)
    assert not recover_job(directory)['containers_remaining']


def test_legacy_worker_start_evidence_without_pid_blocks_recovery(tmp_path, monkeypatch):
    directory = owned_job(tmp_path, example_match())
    (directory / 'worker.log').touch()
    monkeypatch.setattr(sandbox, 'docker', lambda *args: pytest.fail('Docker called with unverified worker'))
    with pytest.raises(RecoveryUnverified, match='worker unverified') as failure:
        recover_job(directory)
    assert failure.value.targets == [str(directory / 'worker.json')]


def test_missing_worker_pid_cannot_bypass_live_lifecycle_lock(tmp_path, monkeypatch):
    directory = owned_job(tmp_path, example_match())
    labels = job_ownership(directory)
    request = directory / 'request.json'
    atomic_json(request, {**json.loads(request.read_text()), PROTOCOL: 1})
    admit_worker(directory, labels['vizdoom.runtime'])
    record = json.loads((directory / WORKER).read_text())
    permit_worker(directory, process_identity(os.getpid()))
    monkeypatch.setattr(lifecycle, 'stop_process', lambda _: None)
    monkeypatch.setattr(sandbox, 'docker', lambda *args: pytest.fail('Docker called while worker still holds its lock'))
    with worker_lock(directory, record['lock_ino']), pytest.raises(RecoveryUnverified, match='worker unverified') as failure:
        recover_job(directory)
    assert failure.value.targets == [str(directory / 'worker.lock')]


@pytest.fixture
def human_admission(tmp_path):
    match = MatchConfig.model_validate_json(
        (Path(__file__).parents[2] / 'docs/examples/match-duel-human-vs-ai.json').read_text())
    directory = owned_job(tmp_path, match)
    labels = job_ownership(directory)
    request = directory / 'request.json'
    original = json.loads(request.read_text())
    original[PROTOCOL] = 1
    original['job']['human_launch'] = {'origin': 'fixture'}
    atomic_json(request, original)
    admit_worker(directory, labels['vizdoom.runtime'])
    state = tmp_path / 'ingress'
    state.mkdir()
    (state / 'ingress-v1').touch()
    route = {'state': str(state), 'match_id': match.match_id, 'slots': [1]}
    ingress_phase(directory, route, 'unregistered')
    return directory, route


@pytest.mark.parametrize('phase', ['registering', 'revoked'])
def test_human_recovery_holds_missing_registered_binding(human_admission, monkeypatch, phase):
    directory, route = human_admission
    ingress_phase(directory, route, phase)
    monkeypatch.setattr(sandbox, 'docker', lambda *args: pytest.fail('Docker called with missing route record'))
    with pytest.raises(RecoveryUnverified, match='ingress unverified') as failure:
        recover_job(directory)
    assert failure.value.targets == [str(directory / 'ingress.json')]


def test_human_recovery_holds_mismatched_unregistered_binding(human_admission, monkeypatch):
    directory, route = human_admission
    atomic_json(directory / 'ingress.json', {**route, 'state': route['state'] + '-other'})
    monkeypatch.setattr(sandbox, 'docker', lambda *args: pytest.fail('Docker called with mismatched binding'))
    with pytest.raises(RecoveryUnverified, match='ingress unverified') as failure:
        recover_job(directory)
    assert failure.value.targets == [str(directory / lifecycle.INGRESS), str(directory / 'ingress.json')]


def test_human_recovery_after_interrupted_binding_write(human_admission, monkeypatch):
    directory, route = human_admission
    ingress = SimpleNamespace(state=Path(route['state']),
                              register=lambda *args, **kwargs: pytest.fail('relay registration started'))
    routes = container_human.HumanRoutes(ingress, route['match_id'], (1,), 120)

    def write_then_interrupt(path, value):
        atomic_json(path, value)
        raise InterruptedError('interrupted after binding fsync')

    monkeypatch.setattr(container_human, 'atomic_json', write_then_interrupt)
    with StateLock(directory.parent.parent), pytest.raises(InterruptedError, match='after binding fsync'):
        routes.open(directory, {'1': 'human'})
    ledger = directory / lifecycle.INGRESS
    assert json.loads(ledger.read_text()) == {**route, 'phase': 'unregistered'}
    assert json.loads((directory / 'ingress.json').read_text()) == route
    monkeypatch.setattr(sandbox, 'docker', lambda *args: '')
    with StateLock(directory.parent.parent):
        for _ in range(2):
            assert not recover_job(directory)['containers_remaining']
    assert json.loads(ledger.read_text()) == {**route, 'phase': 'unregistered'}


@pytest.mark.parametrize(('tracked_slots', 'live_slot'), [(None, 1), ([0, 1], 0), ([0, 1], 1)])
def test_recovery_waits_for_every_recorded_route(tmp_path, monkeypatch, tracked_slots, live_slot):
    job_dir = owned_job(tmp_path, example_match().model_copy(update={'match_id': 'match'}))
    record_stopped_worker(job_dir)
    (job_dir / 'resources').mkdir()
    ingress = tmp_path / 'ingress'
    active = ingress / 'routes' / f'match-{live_slot}'
    active.mkdir(parents=True)
    route = {'state': str(ingress), 'match_id': 'match'}
    if tracked_slots is not None:
        route['slots'] = tracked_slots
    atomic_json(job_dir / 'ingress.json', route)
    monkeypatch.setattr(sandbox, 'docker', lambda *a: pytest.fail('cleanup must wait for the live route'))
    with pytest.raises(RecoveryUnverified, match='ingress unverified'):
        recover_job(job_dir)
    assert (job_dir / 'resources').is_dir()
    active.rmdir()
    with pytest.raises(RecoveryUnverified, match='ingress unverified'):
        recover_job(job_dir)
    (ingress / 'ingress-v1').touch()
    pending = ingress / 'docker-creation.json'
    pending.touch()
    with pytest.raises(RecoveryUnverified, match='ingress unverified'):
        recover_job(job_dir)
    pending.unlink()
    monkeypatch.setattr(sandbox, 'docker', lambda *a: '')
    assert not recover_job(job_dir)['filesystem_remaining']
    assert not (job_dir / 'resources').exists()


@pytest.mark.parametrize('has_result,has_request', [(True, False), (False, True), (False, False)])
def test_incomplete_recovery_respects_durable_job_records(tmp_path, monkeypatch, has_result, has_request):
    directory = tmp_path / 'jobs' / 'attempt'
    directory.mkdir(parents=True)
    atomic_json(directory / 'ownership.json', {'labels': {'vizdoom.owner': 'ours'}})
    if has_request:
        atomic_json(directory / 'request.json', {'job': job(1).model_dump(mode='json')})
    path = directory / 'result.json'
    if has_result:
        atomic_json(path, {'match_id': 'recorded-match', 'completed': False, 'reason': 'worker_crash'})
    recovery = {'containers_remaining': ['unverified'], 'filesystem_remaining': [str(directory / 'resources')]}
    monkeypatch.setattr(orch, 'recover_job', lambda _: recovery)

    with pytest.raises(RuntimeError, match='incomplete recovery: attempt'):
        orch.recover_all(tmp_path)
    if has_result:
        assert json.loads(path.read_text()) == {'match_id': 'recorded-match', 'completed': False,
                                               'reason': 'worker_crash', 'recovery': recovery}
    else:
        assert not path.exists()


def test_recovery_builds_interrupted_result_from_durable_request(tmp_path, monkeypatch):
    raw = job(1).model_dump(mode='json')
    directory = owned_job(tmp_path, job(1).match)
    request_only = directory.with_name('0' * 32)
    request_only.mkdir()
    legacy_request = request_only / 'request.json'
    atomic_json(legacy_request, {'job': job(2).model_dump(mode='json')})
    original = legacy_request.read_bytes()
    unrecorded = directory.with_name('unrecorded')
    unrecorded.mkdir()
    monkeypatch.setattr(sandbox, 'docker', lambda *args: pytest.fail('unverified job touched Docker'))

    with pytest.raises(RecoveryUnverified, match='ownership unverified') as failure:
        orch.recover_all(tmp_path)
    assert failure.value.targets == [str(request_only / 'ownership.json')]
    assert legacy_request.read_bytes() == original
    assert not (directory / 'result.json').exists()

    archived = tmp_path / f'.unadmitted-{request_only.name}'
    with StateLock(tmp_path):
        request_only.rename(archived)  # The operator has verified that the legacy job never started.
    monkeypatch.setattr(sandbox, 'docker', lambda *args: '')
    recovered = orch.recover_all(tmp_path)
    assert (archived / 'request.json').read_bytes() == original
    assert not (archived / 'result.json').exists()
    assert not (unrecorded / 'result.json').exists()
    assert recovered == {directory.name: {'containers_remaining': [], 'filesystem_remaining': [],
                                           'states': {}, 'logs': {}, 'recording': None}}
    assert json.loads((directory / 'result.json').read_text()) == {
        **{key: raw['match'][key] for key in ('match_id', 'seed', 'participants')},
        'completed': False, 'reason': 'orchestrator_restart', 'failure_class': 'interrupted',
        'recovery': recovered[directory.name]}


def test_recovery_result_write_failure_preserves_existing_result_for_retry(tmp_path, monkeypatch):
    directory = tmp_path / 'jobs' / 'attempt'
    directory.mkdir(parents=True)
    atomic_json(directory / 'ownership.json', {'labels': {'vizdoom.owner': 'ours'}})
    path = directory / 'result.json'
    previous = {'match_id': 'recorded-match', 'completed': False, 'reason': 'cleanup_error'}
    atomic_json(path, previous)
    old_bytes = path.read_bytes()
    recovery = {'containers_remaining': [], 'filesystem_remaining': [str(directory / 'resources')],
                'error': 'ValueError: recording destination collision'}
    monkeypatch.setattr(orch, 'recover_job', lambda _: recovery)
    replace = Path.replace

    def fail_result_replace(pending, destination):
        if destination == path:
            raise OSError(errno.ENOSPC, 'injected result publication failure')
        return replace(pending, destination)

    with monkeypatch.context() as fault:
        fault.setattr(Path, 'replace', fail_result_replace)
        with pytest.raises(OSError, match='injected result publication failure'):
            orch.recover_all(tmp_path)
    assert path.read_bytes() == old_bytes

    with pytest.raises(RuntimeError, match=recovery['error']):
        orch.recover_all(tmp_path)
    assert json.loads(path.read_text()) == {**previous, 'recovery': recovery}


def test_fifo_no_bypass_and_failure_isolation(monkeypatch, tmp_path):
    # Short path is required by real Unix sockets too.
    import tempfile
    with tempfile.TemporaryDirectory(prefix='vzo-') as short:
        root = Path(short)
        starts, running, peak = [], [], []
        class Process:
            def __init__(self, command, **kwargs):
                self.directory = Path(command[-1])
                request = json.loads((self.directory / 'request.json').read_text())
                self.index = request['job']['match']['seed']
                self.pid = 100000 + self.index
                self.stdin = io.BytesIO()
                self.polls = 0
                self.done = False
                running.append(self.index)
                starts.append(self.index)
                peak.append(len(running))
            def poll(self):
                self.polls += 1
                if self.polls < (5 if self.index == 1 else 2):
                    return None
                if not self.done:
                    running.remove(self.index)
                    self.done = True
                    atomic_json(self.directory / 'result.json', {'completed': self.index != 1, 'reason': 'test'})
                return 0
            def terminate(self):
                self.polls = 100
            kill = terminate
            def wait(self, **kwargs):
                self.polls = 100
                self.poll()
        monkeypatch.setattr(orch.subprocess, 'Popen', Process)
        monkeypatch.setattr(orch, 'process_identity', lambda pid: {'pid': pid})
        monkeypatch.setattr(orch, 'recover_job', lambda directory: {'containers_remaining': [], 'filesystem_remaining': []})
        monkeypatch.setattr(orch.time, 'sleep', lambda seconds: None)
        # Heavy head (6 CPU) must wait for match 1 (4 CPU) despite match 3 fitting.
        report = orch.run_batch([job(1), job(2, cpus=2), job(3)], tmp_path, 'fixture', root,
                                limits=orch.Limits(cpus=8))
        assert starts == [1, 2, 3]
        assert report['results']['match-1']['completed'] is False
        assert report['results']['match-2']['completed'] is True
        assert report['results']['match-3']['completed'] is True
        events = report['events']
        assert next(i for i, e in enumerate(events) if e['match_id'] == 'match-1' and e['state'] == 'failed') < next(
            i for i, e in enumerate(events) if e['match_id'] == 'match-2' and e['state'] == 'starting')
        assert max(peak) == 1


@pytest.mark.parametrize('result,states,expected', [
    ({'completed': False}, {'agent': {'OOMKilled': True}}, 'oom'),
    ({'completed': False}, {'vz-test-server': {'ExitCode': 137, 'Running': False}}, 'server_crash'),
    ({'completed': False, 'reason': 'agent_timeout'}, {'peer': {'ExitCode': 1}}, 'agent_timeout'),
    ({'completed': True}, {}, None),
])
def test_failure_classification(result, states, expected):
    assert sandbox.classify_failure(result, states) == expected


def test_cleanup_failure_holds_admission_but_survivor_finishes(monkeypatch, tmp_path):
    import tempfile
    with tempfile.TemporaryDirectory(prefix='vzo-') as short:
        starts = []
        class Process:
            def __init__(self, command, **kwargs):
                self.directory = Path(command[-1])
                self.index = json.loads((self.directory / 'request.json').read_text())['job']['match']['seed']
                self.pid = 200000 + self.index
                self.stdin = io.BytesIO()
                self.polls = 0
                self.done = False
                starts.append(self.index)
            def poll(self):
                self.polls += 1
                if self.polls < (2 if self.index == 1 else 7):
                    return None
                if not self.done:
                    atomic_json(self.directory / 'result.json', {'completed': True, 'reason': 'time_limit'})
                    self.done = True
                return 0
            def terminate(self):
                pytest.fail('surviving match was stopped by another match cleanup failure')
        def recover(directory):
            index = json.loads((directory / 'request.json').read_text())['job']['match']['seed']
            return {'containers_remaining': ['unverified'] if index == 1 else [], 'filesystem_remaining': []}
        monkeypatch.setattr(orch.subprocess, 'Popen', Process)
        monkeypatch.setattr(orch, 'process_identity', lambda pid: {'pid': pid})
        monkeypatch.setattr(orch, 'recover_job', recover)
        monkeypatch.setattr(orch.time, 'sleep', lambda seconds: None)
        report = orch.run_batch([job(1), job(2), job(3)], tmp_path, 'fixture', short)
        assert starts == [1, 2]
        assert report['results']['match-1']['failure_class'] == 'cleanup_error'
        assert report['results']['match-2']['completed']
        assert report['results']['match-3']['reason'] == 'budget_held_for_cleanup'


def test_prepared_stop_before_worker_admission(monkeypatch, tmp_path):
    monkeypatch.setattr(orch, 'validate_state_path', lambda path: None)
    monkeypatch.setattr(orch.subprocess, 'Popen', lambda *a, **k: pytest.fail('started a cancelled job'))
    stop = Event()
    stop.set()
    report = orch.run_batch([job(1)], tmp_path, 'prepared', tmp_path / 'state',
                            prepared_images=['server-id', 'a-id', 'b-id'], stop_requested=stop)
    assert report['results']['match-1']['reason'] == 'cancelled'
    assert not list((tmp_path / 'state/jobs').iterdir())


@pytest.mark.parametrize('remaining', [[], ['unverified']])
def test_host_exception_stops_worker_and_checks_recovery(monkeypatch, tmp_path, remaining):
    class Process:
        pid = 12345
        stdin = io.BytesIO()
        stopped = False

        def poll(self):
            return 0 if self.stopped else None

        def terminate(self):
            self.stopped = True

        def wait(self, **kwargs):
            assert self.stopped

    process = Process()

    def on_event(state):
        if state == 'starting':
            raise OSError('host error')

    def recover(directory):
        assert process.stopped and not process.stdin.getvalue()
        return {'containers_remaining': remaining, 'filesystem_remaining': []}

    monkeypatch.setattr(orch, 'validate_state_path', lambda path: None)
    monkeypatch.setattr(orch.subprocess, 'Popen', lambda *a, **k: process)
    monkeypatch.setattr(orch, 'process_identity', lambda pid: {'pid': pid})
    monkeypatch.setattr(orch, 'recover_job', recover)
    with pytest.raises(orch.CleanupError if remaining else OSError):
        orch.run_batch([job(1)], tmp_path, 'prepared', tmp_path / 'state',
                       prepared_images=['server-id', 'a-id', 'b-id'], on_event=on_event)

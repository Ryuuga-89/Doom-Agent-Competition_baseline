"""Public result semantics, bounded history and evaluation entrypoint."""

import errno
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys

from jsonschema import Draft202012Validator
import pytest
from pydantic import ValidationError

from vizdoom_battle import evaluation, orchestrator, ownership
from vizdoom_battle.match_config import Recording
from vizdoom_battle.recording import Recorder, recover_history
from vizdoom_battle.results import MatchResult, formal_result
from test_sandbox import example_match


@pytest.mark.parametrize('completed,winner,outcome', [(True, 0, 'win'), (True, None, 'draw'), (False, None, 'aborted')])
def test_result_contract(completed, winner, outcome):
    match = example_match()
    result = formal_result(match, {'completed': completed, 'winner_slot': winner, 'reason': 'time_limit',
        'stats': [{'slot': 0, 'participant_id': match.participants[0].id, 'frags': -2, 'deaths': 3}]})
    assert result.outcome == outcome
    assert result.stats[0].frags == -2 and result.stats[0].kills is None
    Draft202012Validator(MatchResult.model_json_schema()).validate(result.model_dump(mode='json'))
    assert result.resources['container_usage'] is None


@pytest.mark.parametrize('reason', ['agent_timeout', 'worker_timeout', 'oom', 'cancelled', 'cleanup_error'])
def test_aborts_never_award_win(reason):
    result = formal_result(example_match(), {'completed': False, 'winner_slot': 1, 'reason': reason})
    assert result.winner_slot is None and result.outcome == 'aborted'
    assert result.stats == [] and result.stats_tic is None


def test_result_reports_recording_recovery_diagnostic():
    error = 'ValueError: recording destination collision: /recordings/history.jsonl'
    result = formal_result(example_match(), {'reason': 'cleanup_error', 'recovery': {
        'recording': None, 'containers_remaining': [], 'filesystem_remaining': ['/resources'], 'error': error}})
    assert result.cleanup['recovery']['error'] == error
    Draft202012Validator(MatchResult.model_json_schema()).validate(result.model_dump(mode='json'))


def test_recording_defaults_and_limit(tmp_path):
    assert not Recording().actions
    for key in ('video', 'demos', 'referee'):
        with pytest.raises(ValidationError):
            Recording(**{key: True})
    recorder = Recorder(Recording(actions=True, max_bytes=1024), tmp_path)
    for i in range(100):
        recorder.write('actions', tic=i, action={'buttons': [0] * 7})
    summary = recorder.close()
    assert summary['truncated'] and summary['bytes'] <= 1024
    assert summary['sha256'] == hashlib.sha256(recorder.path.read_bytes()).hexdigest()
    rows = [json.loads(line) for line in recorder.path.read_text().splitlines()]
    assert len(rows) == summary['records'] > 0
    assert not (tmp_path / 'off').exists()
    assert Recorder(Recording(), tmp_path / 'off').close()['bytes'] == 0


def test_recover_history_collision_and_idempotence(tmp_path):
    source, target = tmp_path / 'source', tmp_path / 'archive/history.jsonl'
    source.write_bytes(b'{}\n')
    first = recover_history(source, target, 1024)
    inode = target.stat().st_ino
    assert recover_history(source, target, 1024) == first
    assert target.stat().st_ino == inode
    target.write_bytes(b'[]\n')
    with pytest.raises(ValueError, match='collision'):
        recover_history(source, target, 1024)
    assert target.read_bytes() == b'[]\n'
    assert source.read_bytes() == b'{}\n'


@pytest.mark.parametrize('existing', [b'{}\n', b'[]\n'])
def test_recover_history_handles_concurrent_publication(tmp_path, monkeypatch, existing):
    source, target = tmp_path / 'source', tmp_path / 'archive/history.jsonl'
    source.write_bytes(b'{}\n')
    link = os.link
    competing_inode = None

    def publish_after_competitor(pending, destination):
        nonlocal competing_inode
        assert destination == target and not target.exists()
        assert pending.parent == target.parent and pending.read_bytes() == source.read_bytes()
        with target.open('xb') as stream:
            stream.write(existing)
        competing_inode = target.stat().st_ino
        link(pending, destination)

    monkeypatch.setattr(os, 'link', publish_after_competitor)
    if existing == source.read_bytes():
        assert recover_history(source, target, 1024)['recovered_sha256'] == hashlib.sha256(existing).hexdigest()
    else:
        with pytest.raises(ValueError, match='collision'):
            recover_history(source, target, 1024)
    assert target.read_bytes() == existing
    assert target.stat().st_ino == competing_inode
    assert list(target.parent.iterdir()) == [target]


@pytest.mark.parametrize('dangling', [False, True])
def test_recover_history_preserves_destination_symlink(tmp_path, dangling):
    source, target, referent = tmp_path / 'source', tmp_path / 'archive', tmp_path / 'unrelated'
    source.write_bytes(b'{}\n')
    if not dangling:
        referent.write_bytes(source.read_bytes())
    target.symlink_to(referent)

    with pytest.raises(ValueError, match='collision'):
        recover_history(source, target, 1024)
    assert target.readlink() == referent
    assert referent.exists() is not dangling


def test_recover_history_rejects_corrupt_copy_before_publication(tmp_path, monkeypatch):
    source, target = tmp_path / 'source', tmp_path / 'archive/history.jsonl'
    source.write_bytes(b'{}\n')
    monkeypatch.setattr(shutil, 'copyfileobj', lambda stream, pending: pending.write(b'[]\n'))

    with pytest.raises(OSError, match='hash mismatch'):
        recover_history(source, target, 1024)
    assert list(target.parent.iterdir()) == []


def test_public_api_uses_existing_scheduler(monkeypatch, tmp_path):
    match = example_match()
    def run(jobs, assets, image, state_dir, **kwargs):
        assert [j.match for j in jobs] == [match]
        return {'results': {match.match_id: {'completed': False, 'reason': 'worker_crash'}}}
    monkeypatch.setattr(evaluation, 'run_batch', run)
    results = evaluation.evaluate(match.model_dump(mode='json'), assets=tmp_path, server_image='prepared', state_dir=tmp_path)
    assert results[match.match_id].outcome == 'aborted'
    assert json.loads((tmp_path / 'evaluation.json').read_text())['results'][match.match_id]['schema_version'] == 1


def test_competition_cli_leaves_no_provisional_result_when_recovery_is_pending(monkeypatch, tmp_path):
    examples = Path(__file__).parents[2] / 'docs/examples'
    config = examples / 'match-competition-ai-vs-ai.json'
    output = tmp_path / 'output.json'
    state = tmp_path / 'state'

    def run(jobs, *args, **kwargs):
        return {'results': {jobs[0].match.match_id: {
            'completed': False, 'reason': 'cleanup_error', 'recovery': {
                'containers_remaining': [], 'filesystem_remaining': ['resources'], 'step': 'result'}}}}

    monkeypatch.setattr(evaluation, 'run_batch', run)
    monkeypatch.setattr(sys, 'argv', ['evaluation', '--config', str(config), '--assets', str(tmp_path),
                                    '--server-image', 'fixture', '--state-dir', str(state),
                                    '--policy', str(examples / 'competition-sandbox.json'), '--output', str(output)])
    with pytest.raises(orchestrator.CleanupError, match='incomplete recovery'):
        evaluation.main()
    assert not (state / 'evaluation.json').exists() and not output.exists()


@pytest.mark.parametrize('failure', [None, TimeoutError()])
def test_controller_history_and_abnormal_partial(tmp_path, failure):
    from test_match_controller import setup
    controller, sessions, engines = setup(interval=1, agent_failure=failure)
    controller.recorder = Recorder(Recording(actions=True, observations=True, events=True), tmp_path)
    result = controller.run()
    rows = [json.loads(line) for line in (tmp_path / 'history.jsonl').read_text().splitlines()]
    assert result.recording['partial'] == (failure is not None)
    assert result.recording['error'] is None
    assert rows[0]['event'] == 'initial' and rows[-1]['event'] == 'end'
    assert len([r for r in rows if r['kind'] == 'actions']) == result.decisions * 2
    observations = [r for r in rows if r['kind'] == 'observations']
    assert len(observations) >= 2
    assert all(set(r) == {'schema_version', 'kind', 'slot', 'tic', 'initial', 'measurements', 'image_base64'} for r in observations)
    assert all('privileged' not in r for r in rows)
    assert len(result.reproducibility['initial_public_sha256']) == 2


def test_history_write_failure_does_not_stop_game(tmp_path):
    from test_match_controller import setup
    controller, sessions, engines = setup()
    recorder = Recorder(Recording(actions=True), tmp_path)
    recorder.stream.close()
    class DiskFull:
        def write(self, payload):
            raise OSError('disk full')
        def close(self):
            pass
    recorder.stream = DiskFull()
    controller.recorder = recorder
    result = controller.run()
    assert result.completed and result.recording['error'] == 'OSError'


def recording_job_path(root):
    return root / 'jobs' / ('a' * 32)


def recorded_job(directory, recording_directory):
    from test_orchestrator import record_stopped_worker
    match = example_match()
    match = match.model_copy(update={'recording': Recording(actions=True, directory=recording_directory)})
    history = directory / 'resources/results/recordings/history.jsonl'
    history.parent.mkdir(parents=True)
    history.write_bytes(b'{"partial":true}\n')
    owner = 'b' * 32
    ownership.atomic_json(directory.parent.parent / 'owner.json', {'id': owner})
    ownership.atomic_json(directory / 'ownership.json', {'labels': {
        'vizdoom.owner': owner, 'vizdoom.match': match.match_id, 'vizdoom.runtime': f'vz-{directory.name}-server',
    }})
    record_stopped_worker(directory)
    ownership.atomic_json(directory / 'request.json', {'job': {'match': match.model_dump(mode='json')}})
    target = directory / 'recordings' / recording_directory / match.match_id / 'history.jsonl'
    target.parent.mkdir(parents=True)
    return history, target


@pytest.mark.parametrize('failure', ['collision', 'symlink', 'enospc'])
def test_recover_cli_reports_failure_in_existing_result(tmp_path, monkeypatch, capsys, failure):
    root = tmp_path / 'state'
    root.mkdir(mode=0o700)
    job = recording_job_path(root)
    history, target = recorded_job(job, '.')
    payload = history.read_bytes()
    match = json.loads((job / 'request.json').read_text())['job']['match']
    previous = {key: match[key] for key in ('match_id', 'seed', 'participants')}
    previous.update(completed=False, reason='cleanup_error', failure_class='cleanup_error',
                    game_tics=8400, stats=[{'slot': 0, 'frags': 2}], recovery={'error': 'old diagnostic'})
    result_path = job / 'result.json'
    ownership.atomic_json(result_path, previous)
    unrelated = target.with_name('unrelated.txt')
    unrelated.write_bytes(b'keep')
    if failure == 'symlink':
        target.symlink_to(unrelated)
    elif failure == 'collision':
        target.write_bytes(b'other recording')

    def fail_copy(stream, pending):
        pending.write(stream.read(4))
        raise OSError(errno.ENOSPC, 'injected write failure')

    monkeypatch.setattr(ownership, 'cleanup_containers', lambda labels: ({}, {}, []))
    monkeypatch.setattr(sys, 'argv', ['orchestrator', '--state-dir', str(root), '--recover'])
    error = f'ValueError: recording destination collision: {target}'
    with monkeypatch.context() as fault:
        if failure == 'enospc':
            fault.setattr(shutil, 'copyfileobj', fail_copy)
            error = f'OSError: [Errno {errno.ENOSPC}] injected write failure'
        with pytest.raises(RuntimeError) as exc:
            orchestrator.main()
    assert str(exc.value) == f'incomplete recovery: {job.name}: {error}'
    assert not capsys.readouterr().out
    recovery = json.loads((job / 'recovery.json').read_text())
    assert recovery['error'] == error
    assert recovery['recording'] is None and recovery['filesystem_remaining'] == [str(job / 'resources')]
    assert json.loads(result_path.read_text()) == {**previous, 'recovery': recovery}
    assert history.read_bytes() == payload
    assert unrelated.read_bytes() == b'keep'
    if failure == 'symlink':
        assert target.readlink() == unrelated
    elif failure == 'collision':
        assert target.read_bytes() == b'other recording'
    if failure != 'enospc':
        target.rename(target.with_name('conflicting-output'))
    else:
        assert not target.exists()

    orchestrator.main()
    retried = json.loads(capsys.readouterr().out)[job.name]
    assert retried['containers_remaining'] == retried['filesystem_remaining'] == []
    assert 'error' not in retried
    assert json.loads(result_path.read_text()) == {**previous, 'recovery': retried}
    assert target.read_bytes() == payload and unrelated.read_bytes() == b'keep'
    assert not (job / 'resources').exists()


@pytest.mark.parametrize('recording_directory', ['artifacts/matches', 'resources', '.'])
def test_recovery_preserves_history_before_resource_cleanup(tmp_path, monkeypatch, recording_directory):
    tmp_path = recording_job_path(tmp_path)
    history, target = recorded_job(tmp_path, recording_directory)
    payload = history.read_bytes()
    monkeypatch.setattr(ownership, 'cleanup_containers', lambda labels: ({}, {}, []))
    unrelated = target.with_name('unrelated.txt')
    unrelated.write_bytes(b'keep')
    published_during_copy = None

    def fail_copy(stream, pending):
        nonlocal published_during_copy
        pending.write(stream.read(4))
        pending.flush()
        published_during_copy = target.exists()
        raise OSError(errno.ENOSPC, 'injected write failure')

    with monkeypatch.context() as fault:
        fault.setattr(shutil, 'copyfileobj', fail_copy)
        failed = ownership.recover_job(tmp_path)
    assert published_during_copy is False
    assert failed['recording'] is None
    assert failed['error'].startswith(f'OSError: [Errno {errno.ENOSPC}]')
    assert failed['filesystem_remaining'] == [str(tmp_path / 'resources')]
    assert history.read_bytes() == payload
    assert list(target.parent.iterdir()) == [unrelated]

    result = ownership.recover_job(tmp_path)
    assert result['recording'] == {'path': str(target), 'recovered_bytes': len(payload),
                                   'recovered_sha256': hashlib.sha256(payload).hexdigest()}
    assert target.read_bytes() == payload
    assert unrelated.read_bytes() == b'keep'
    assert result['containers_remaining'] == result['filesystem_remaining'] == []
    assert 'error' not in result
    assert not (tmp_path / 'resources').exists()
    assert ownership.recover_job(tmp_path)['recording'] == result['recording']


def test_recovery_preserves_metadata_if_interrupted_after_removing_resources(tmp_path, monkeypatch):
    tmp_path = recording_job_path(tmp_path)
    history, target = recorded_job(tmp_path, '.')
    payload = history.read_bytes()
    expected = {'path': str(target), 'recovered_bytes': len(payload),
                'recovered_sha256': hashlib.sha256(payload).hexdigest()}
    monkeypatch.setattr(ownership, 'cleanup_containers', lambda labels: ({}, {}, []))
    rmtree = shutil.rmtree

    def interrupt_after_removal(path):
        rmtree(path)
        raise KeyboardInterrupt

    with monkeypatch.context() as fault:
        fault.setattr(shutil, 'rmtree', interrupt_after_removal)
        with pytest.raises(KeyboardInterrupt):
            ownership.recover_job(tmp_path)
    assert not (tmp_path / 'resources').exists()
    saved = json.loads((tmp_path / 'recovery.json').read_text())
    assert saved['recording'] == expected
    assert saved['filesystem_remaining'] == [str(tmp_path / 'resources')]

    result = ownership.recover_job(tmp_path)
    assert result['recording'] == expected
    assert target.read_bytes() == payload
    assert result['containers_remaining'] == result['filesystem_remaining'] == []

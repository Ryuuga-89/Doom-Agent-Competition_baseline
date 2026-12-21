"""Single-use lifecycle and failure mapping without Docker."""

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from threading import Event
from types import SimpleNamespace

import pytest

from vizdoom_battle import match_runtime as api, orchestrator
from vizdoom_battle.match_runtime import MatchRuntime, MatchState
from vizdoom_battle.participant_control import ParticipantState, PreparationPolicy
from vizdoom_battle.sandbox import SandboxPolicy
from test_sandbox import example_match


def test_container_human_budget_and_legacy_rejection(tmp_path):
    example = Path(__file__).resolve().parents[2] / 'docs/examples/match-duel-human-vs-ai.json'
    data = json.loads(example.read_text())
    data['sandbox_policy']['id'] = 'default-cpu'
    launch = dict(assets=tmp_path, server_image='prepared', state_dir=tmp_path, human_image='human:prepared',
                  ingress=SimpleNamespace(origin='https://127.0.0.1:18443'))
    runtime = MatchRuntime(data, **launch, preparation=PreparationPolicy(seconds=600))
    assert runtime._job.human_launch.session_seconds == runtime._human_routes.lifetime == 1080
    assert runtime._job.match.participants[1].image is None
    with pytest.raises(RuntimeError, match='unavailable'):
        runtime.get_join_info()
    for slot in (0, 1):
        with pytest.raises(ValueError, match='requires PREPARE'):
            MatchRuntime(data, **launch, preparation=PreparationPolicy(legacy_slots=(slot,)))
    with pytest.raises(ValueError, match='session_seconds'):
        MatchRuntime(data, **launch, policy=SandboxPolicy(wall_seconds=3600))


@pytest.mark.parametrize(('profile', 'human_slots', 'ram_mib'), [
    ('duel-ai-vs-human', (0,), 1792),
    ('duel-human-vs-human', (0, 1), 2048),
])
def test_container_human_slots_and_reservation(profile, human_slots, ram_mib, tmp_path, monkeypatch):
    example = Path(__file__).resolve().parents[2] / f'docs/examples/match-{profile}.json'
    data = json.loads(example.read_text())
    data['sandbox_policy']['id'] = 'default-cpu'
    runtime = MatchRuntime(data, assets=tmp_path, server_image='prepared', state_dir=tmp_path,
                           human_image='human:prepared', ingress=SimpleNamespace(origin='https://127.0.0.1:18443'))
    assert runtime._job.reservation() == (4, ram_mib * 1024**2)
    assert runtime._human_routes.slots == human_slots
    runtime._state = MatchState.WAITING_READY
    monkeypatch.setattr(runtime._human_routes, 'join_info', lambda slot: slot)
    for slot in human_slots:
        assert runtime.get_join_info(slot) == slot
    for slot in {0, 1, 2} - set(human_slots):
        with pytest.raises(RuntimeError, match='unavailable'):
            runtime.get_join_info(slot)


@pytest.fixture
def runtime(monkeypatch, tmp_path):
    monkeypatch.setattr(api, 'validate_state_path', lambda path: None)
    monkeypatch.setattr(api, 'verify_scenario_assets', lambda profile, assets: None)
    monkeypatch.setattr(api, 'resolve_images', lambda match, server: ['server-id', 'a-id', 'b-id'])
    return MatchRuntime(example_match(), assets=tmp_path, server_image='prepared', state_dir=tmp_path / 'state')


def test_matching_policy_required(tmp_path):
    with pytest.raises(ValueError, match='unknown SandboxPolicy'):
        MatchRuntime(example_match(), assets=tmp_path, server_image='prepared', state_dir=tmp_path,
                     policy=SandboxPolicy(id='another-policy'))


def test_prepare_returns_while_participants_wait_and_run_preserves_config(runtime, monkeypatch):
    def batch(jobs, assets, image, root, *, prepared_images, stop_requested, limits, on_event,
              preparation, run_requested, on_participants):
        assert len(jobs) == 1 and jobs[0].match == example_match()
        assert prepared_images == ['server-id', 'a-id', 'b-id']
        assert limits.max_concurrent == 1 and preparation.seconds == 120
        assert runtime.status() == MatchState.PREPARING
        on_event('prepared')
        assert run_requested.wait(5)
        on_participants([{'state': 'READY'}, {'state': 'READY'}])
        on_event('starting')
        assert runtime.status() == MatchState.STARTING
        on_event('running')
        assert runtime.status() == MatchState.RUNNING
        on_event('cleaning')
        runtime.stop()
        assert runtime.status() == MatchState.CLEANUP and runtime.result() is None
        assert not stop_requested.is_set()
        return {'results': {jobs[0].match.match_id: {'completed': True, 'reason': 'time_limit'}}}

    monkeypatch.setattr(api, 'run_batch', batch)
    assert runtime.status() == MatchState.CREATED and runtime.result() is None
    with pytest.raises(RuntimeError, match='CREATED'):
        runtime.run()
    runtime.prepare()
    assert runtime.status() == MatchState.WAITING_READY and runtime.result() is None
    assert runtime.participant_states() == (ParticipantState.PREPARING,) * 2
    with pytest.raises(RuntimeError, match='CREATED'):
        runtime.prepare()
    result = runtime.run()
    assert runtime.status() == MatchState.COMPLETED and result == runtime.result()
    assert runtime.participant_states() == (ParticipantState.STOPPING,) * 2
    result.provenance.clear()
    assert runtime.result().provenance
    with pytest.raises(RuntimeError, match='COMPLETED'):
        runtime.run()


def test_stop_before_prepare(runtime):
    runtime.stop()
    runtime.stop()
    assert runtime.status() == MatchState.ABORTED
    assert runtime.result().reason == 'cancelled'
    with pytest.raises(RuntimeError, match='ABORTED'):
        runtime.run()


def test_stop_during_preflight(runtime, monkeypatch):
    resolving, resume = Event(), Event()

    def images(match, server):
        resolving.set()
        assert resume.wait(5)
        return ['server-id', 'a-id', 'b-id']

    monkeypatch.setattr(api, 'resolve_images', images)
    with ThreadPoolExecutor() as pool:
        preparation = pool.submit(runtime.prepare)
        try:
            assert resolving.wait(5)
            assert runtime.status() == MatchState.PREPARING
            runtime.stop()
            runtime.stop()
            assert runtime.result() is None
        finally:
            resume.set()
        preparation.result(timeout=5)
    assert runtime.status() == MatchState.ABORTED
    assert runtime.run().reason == 'cancelled'


def test_exception_in_preflight(runtime, monkeypatch):
    def missing(profile, assets):
        raise FileNotFoundError('missing asset')

    monkeypatch.setattr(api, 'verify_scenario_assets', missing)
    with pytest.raises(FileNotFoundError):
        runtime.prepare()
    assert runtime.status() == MatchState.ABORTED
    assert runtime.result().reason == 'prepare_error'


@pytest.mark.parametrize('stage', ['prepared', 'starting', 'running'])
def test_stop_while_waiting_or_running(runtime, monkeypatch, stage):
    active = Event()

    def batch(jobs, *args, stop_requested, on_event, run_requested, **kwargs):
        on_event('prepared')
        if stage != 'prepared':
            assert run_requested.wait(5)
            on_event(stage)
        active.set()
        assert stop_requested.wait(5)
        on_event('cleaning')
        return {'results': {jobs[0].match.match_id: {'completed': False, 'reason': 'cancelled'}}}

    monkeypatch.setattr(api, 'run_batch', batch)
    runtime.prepare()
    with ThreadPoolExecutor() as pool:
        future = pool.submit(runtime.run) if stage != 'prepared' else None
        try:
            assert active.wait(5)
            assert runtime.status() == (MatchState.WAITING_READY if stage == 'prepared' else MatchState[stage.upper()])
            if future is not None:
                with pytest.raises(RuntimeError, match='once'):
                    runtime.run()
        finally:
            runtime.stop()
        assert (runtime.run() if future is None else future.result(timeout=5)).outcome == 'aborted'
    assert runtime.status() == MatchState.ABORTED


@pytest.mark.parametrize(('reason', 'expected'), [('cleanup_error', MatchState.CLEANUP_ERROR),
                                                  ('participant_prepare_failed', MatchState.ABORTED)])
def test_failure_before_prepared_still_returns_result(runtime, monkeypatch, reason, expected):
    def batch(jobs, *args, on_participants, **kwargs):
        on_participants([{'state': 'FAILED'}, {'state': 'STOPPING'}])
        return {'results': {jobs[0].match.match_id: {'completed': False, 'reason': reason, 'failure_class': reason}}}

    monkeypatch.setattr(api, 'run_batch', batch)
    runtime.prepare()
    assert runtime.run().outcome == 'aborted'
    assert runtime.status() == expected
    assert runtime.participant_states() == (ParticipantState.FAILED, ParticipantState.STOPPING)


@pytest.mark.parametrize('error,expected', [(OSError, MatchState.ABORTED),
                                            (orchestrator.CleanupError, MatchState.CLEANUP_ERROR)])
def test_host_exceptions_publish_terminal_state(runtime, monkeypatch, error, expected):
    def batch(*args, **kwargs):
        raise error('host error')

    monkeypatch.setattr(api, 'run_batch', batch)
    runtime.prepare()
    with pytest.raises(error):
        runtime.run()
    assert runtime.status() == expected
    assert not runtime.result().completed


def test_prepared_batch_never_recovers_a_reused_state_dir(monkeypatch, tmp_path):
    monkeypatch.setattr(orchestrator, 'validate_state_path', lambda path: None)
    monkeypatch.setattr(orchestrator, 'recover_all', lambda path: pytest.fail('recovered another state dir'))
    root = tmp_path / 'state'
    root.mkdir(mode=0o700)
    (root / 'jobs').mkdir()
    match = example_match()
    with pytest.raises(ValueError, match='fresh state directory'):
        orchestrator.run_batch([orchestrator.Job(match=match)], tmp_path, 'prepared', root,
                               prepared_images=['server-id', 'a-id', 'b-id'])

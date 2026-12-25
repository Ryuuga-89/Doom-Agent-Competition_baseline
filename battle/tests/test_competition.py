import json
from pathlib import Path
import socket
from concurrent.futures import ThreadPoolExecutor
from threading import Event
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from vizdoom_battle import agent_session, evaluation, match_controller
from vizdoom_battle.agent_runner import AgentRunner, RandomAgent
from vizdoom_battle.agent_session import ServerSession
from vizdoom_battle.engine_workers import EngineFrame
from vizdoom_battle.game_io import SafeAction
from vizdoom_battle.match_config import MatchConfig, resolve_match
from vizdoom_battle.match_controller import MatchController
from vizdoom_battle.participant_control import PreparationPolicy
from vizdoom_battle.profiles import COMPETITION_AI_VS_AI as PROFILE, AgentRequirements
from vizdoom_battle.results import formal_result
from vizdoom_battle.sandbox import SandboxPolicy
from vizdoom_battle.transport import Connection, TransportError
from vizdoom_battle.protocol import HEADER, Message, MessageType as Kind, decode_observation, encode_control, encode_header, match_key
from test_protocol import observation

DOCS = Path(__file__).parents[2] / 'docs' / 'examples'
MATCH_ID = 'tournament-test'
NOOP = SafeAction((0,) * 7, 0., 0)


def requirements(slot):
    return AgentRequirements(agent_profile_id='test-agent', agent_profile_version='1.0.0',
                             required_io=PROFILE.io_for(slot))


def test_competition_settings():
    policy = SandboxPolicy.model_validate_json((DOCS / 'competition-sandbox.json').read_text())
    assert PROFILE.rules.episode_timeout == 4200
    assert PROFILE.decision_interval == 4
    assert PROFILE.rules.episode_timeout // PROFILE.decision_interval == 1050
    assert policy.wall_limit(PROFILE) == pytest.approx(135)
    assert PreparationPolicy().seconds == 120
    assert policy.action_seconds == 0.1
    assert policy.cpus == 1
    assert policy.memory == 4 * 1024**3
    assert resolve_match(json.loads((DOCS / 'match-competition-ai-vs-ai.json').read_text())) == PROFILE


def test_official_result_copies_execution_to_both_paths(monkeypatch, tmp_path, capsys):
    config = DOCS / 'match-competition-ai-vs-ai.json'
    match_id = json.loads(config.read_text())['match_id']
    execution = {'match_started': False, 'game_completed': False, 'participant_failures': [
        {'slot': 1, 'phase': 'prepare', 'reason': 'oom'}]}
    monkeypatch.setattr(evaluation, 'run_batch', lambda *args, **kwargs: {'results': {match_id: {
        'completed': False, 'reason': 'participant_exited', 'execution': execution}}})
    output = tmp_path / 'formal.json'
    monkeypatch.setattr('sys.argv', ['evaluation', '--config', str(config), '--state-dir', str(tmp_path),
        '--assets', str(tmp_path), '--server-image', 'prepared', '--output', str(output),
        '--policy', str(DOCS / 'competition-sandbox.json'), '--prepare-seconds', '120'])
    with pytest.raises(SystemExit) as exc:
        evaluation.main()
    assert exc.value.code == 1
    official = json.loads(output.read_text())
    assert official == json.loads((tmp_path / 'evaluation.json').read_text()) == json.loads(capsys.readouterr().out)
    assert official['results'][match_id]['resources']['execution'] == execution


@pytest.mark.parametrize('phase', ['initialize', 'reset'])
@pytest.mark.parametrize(('deadline', 'wait_until', 'failure'), [
    (120., 60., 'prepare_timeout'), (60., 60., None), (58., 58., None),
])
def test_competition_handshake_uses_the_earliest_deadline(monkeypatch, phase, deadline, wait_until, failure):
    monkeypatch.setattr(agent_session, 'time', SimpleNamespace(monotonic=lambda: 50.))
    connection = Mock(spec=Connection)
    connection.receive_until.side_effect = TimeoutError
    session = ServerSession(connection, MATCH_ID, PROFILE, 1, preparation_deadline=deadline)
    if phase == 'reset':
        session.state = 'READY'
    with pytest.raises(TimeoutError):
        getattr(session, phase)()
    assert connection.send.call_args.kwargs == {'deadline': deadline}
    connection.receive_until.assert_called_once_with(wait_until)
    assert session.peer_failure == failure
    assert session.state == 'CLOSED'


@pytest.mark.parametrize('prefix_size', [0, 2, HEADER.size + 2])
def test_deadline_keeps_frame_boundaries_and_does_not_wait_for_late_bytes(prefix_size):
    receiver, sender = socket.socketpair()
    session = ServerSession(Connection(receiver, 1.), MATCH_ID, PROFILE, 0, action_timeout=.1)
    peer = Connection(sender, 1.)
    release, sent = Event(), Event()
    key = match_key(MATCH_ID)
    late = Message(Kind.ACTION, key, 0, encode_control(SafeAction((0,) * 7, 7., 7).to_payload()))
    late_frame = encode_header(late) + late.payload

    def send():
        assert peer.receive().kind == Kind.INIT
        # Initialization uses its own longer frame deadline.
        time.sleep(.15)
        peer.send(Message(Kind.INIT, key, 0, encode_control(requirements(0).model_dump(mode='json'))))
        assert peer.receive().kind == Kind.RESET
        peer.send(Message(Kind.RESET, key, 0, b'{}'))
        assert peer.receive().kind == Kind.OBSERVATION
        sender.sendall(late_frame[:prefix_size])
        assert release.wait(1.)
        sender.sendall(late_frame[prefix_size:])
        sent.set()
        current = peer.receive()
        assert current.kind == Kind.OBSERVATION and current.step == 1
        assert decode_observation(session.io, current.payload).tic == 12
        action = SafeAction((0,) * 7, 2., 1)
        peer.send(Message(Kind.ACTION, key, current.step, encode_control(action.to_payload())))
        assert peer.receive().kind == Kind.MATCH_END

    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(send)
        try:
            session.initialize()
            session.reset()
            first = session.exchange(observation(session.io, 0))
            assert (first.action, first.reason) == (NOOP, 'action_timeout')
            started = time.monotonic()
            for tic in (4, 8):
                missed = session.exchange(observation(session.io, tic))
                assert (missed.action, missed.reason) == (NOOP, 'observation_skipped')
            assert time.monotonic() - started < .15
            release.set()
            assert sent.wait(1.)
            recovered = session.exchange(observation(session.io, 12))
            assert recovered.accepted and recovered.action.weapon == 1
            assert session.action_timeouts == 1 and session.observations_skipped == 2
            assert len(session.action_wait_seconds) == 2
            session.finish()
            future.result(timeout=2.)
        finally:
            release.set()
            session.close()
            peer.close()


@pytest.mark.parametrize('case', [
    'normal', 'recover', 'both_slow', 'crash', 'both_crash', 'short', 'close_error', 'reset_error', 'start_error',
    'wall_boundary', 'wall_late',
])
def test_competition_match_with_python_runners(case, monkeypatch):
    config = json.loads((DOCS / 'match-competition-ai-vs-ai.json').read_text())
    match = MatchConfig.model_validate({**config, 'match_id': MATCH_ID})
    release = Event()
    action_sent = Event()
    slow_slots = (0, 1) if case == 'both_slow' else (0,) if case in ('recover', 'crash') else ()
    end_tic = 12 if case == 'short' else PROFILE.rules.episode_timeout

    def action(slot, tic):
        return SafeAction((0,) * 7, float(tic % 12 + 1), slot + 1)

    class Agent(RandomAgent):
        def __init__(self, slot):
            self.slot, self.seen = slot, []

        def reset(self, io):
            if case == 'reset_error' and self.slot == 1:
                raise RuntimeError('agent reset failed')
            super().reset(io)

        def act(self, obs):
            self.seen.append(obs.tic)
            if case == 'both_crash':
                raise RuntimeError('independent agent crash')
            if self.slot in slow_slots and obs.tic == 0:
                assert release.wait(3.)
                if case == 'crash':
                    raise RuntimeError('agent crashed after deadline')
            return action(self.slot, obs.tic)

    class AgentConnection(Connection):
        def send(self, message, **kwargs):
            super().send(message, **kwargs)
            if message.step == 0 and message.kind in (Kind.ACTION, Kind.ERROR):
                action_sent.set()

    class Engines:
        profile, seed, cleanup = PROFILE, match.seed, {}

        def __init__(self):
            self.tic, self.applied = 0, []

        def frames(self, update):
            finished = self.tic == end_tic
            return tuple(EngineFrame(self.tic, finished, finished, False, slot, 0,
                                     observation(PROFILE.io_for(slot), self.tic) if update else None)
                         for slot in (0, 1))

        def start(self):
            return self.frames(True)

        def advance(self, actions, update_state):
            self.applied.append(actions)
            self.tic += 1
            if self.tic == (8 if case == 'recover' else 4) and case in ('recover', 'crash'):
                release.set()
                assert action_sent.wait(1.)
            return self.frames(update_state)

        def close(self):
            if case == 'close_error':
                raise OSError('engine shutdown failed')

    sessions, runners = [], []
    for slot in (0, 1):
        server, client = socket.socketpair()
        sessions.append(ServerSession(Connection(server, 1.), MATCH_ID, PROFILE, slot, action_timeout=.1))
        conn = AgentConnection(client, 1.) if slot == 0 else Connection(client, 1.)
        runners.append(AgentRunner(conn, MATCH_ID, requirements(slot), Agent(slot)))
    engines = Engines()
    checkpoints = []
    if case in ('wall_boundary', 'wall_late'):
        clock = lambda: 100. + (135. + (0.001 if case == 'wall_late' else 0.) if engines.tic == end_tic else 0.)
        monkeypatch.setattr(match_controller, 'time', SimpleNamespace(monotonic=clock, process_time=time.process_time))

    def on_reset():
        if case == 'start_error':
            raise TimeoutError('host start deadline')
        if case in ('wall_boundary', 'wall_late'):
            return 235.

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(runner.run) for runner in runners]
        try:
            raw = MatchController(match, PROFILE, tuple(sessions), engines, on_reset=on_reset,
                                  checkpoint=lambda result: checkpoints.append(result.to_payload())).run().to_payload()
        finally:
            release.set()
        if case == 'crash':
            with pytest.raises(RuntimeError, match='agent crashed'):
                futures[0].result()
            with pytest.raises(TransportError):
                futures[1].result()
        elif case == 'both_crash':
            for future in futures:
                with pytest.raises(RuntimeError, match='independent agent crash'):
                    future.result()
        elif case == 'reset_error':
            with pytest.raises(TransportError):
                futures[0].result()
            with pytest.raises(RuntimeError, match='agent reset failed'):
                futures[1].result()
        elif case in ('short', 'start_error', 'wall_late'):
            for future in futures:
                with pytest.raises(TransportError):
                    future.result()
        else:
            assert [future.result() for future in futures] == ['time_limit'] * 2

    result = formal_result(match, raw)
    execution = result.resources['execution']
    assert len(checkpoints) == 1
    if case in ('reset_error', 'start_error'):
        assert not result.completed and result.game_tics == 0
        assert execution == {
            'match_started': False, 'game_completed': False,
            'participant_failures': ([{'slot': 1, 'phase': 'startup', 'reason': 'participant_reported_error'}]
                                     if case == 'reset_error' else []),
        }
        return
    assert execution['match_started']
    if case == 'wall_late':
        assert result.outcome == 'aborted' and result.reason == 'wall_timeout'
        assert not execution['game_completed'] and execution['participant_failures'] == []
        assert checkpoints[0]['completed_at'] > 235.
        return
    assert result.invalid_actions == [0, 0]
    assert result.competition.action_timeouts == tuple(int(slot in slow_slots) for slot in (0, 1))
    if case in ('crash', 'both_crash'):
        assert result.outcome == 'aborted' and result.reason == 'agent_error'
        assert not execution['game_completed']
        assert execution['participant_failures'] == [
            {'slot': slot, 'phase': 'running', 'reason': 'participant_reported_error'}
            for slot in ((0,) if case == 'crash' else (0, 1))]
        assert result.failure == {'phase': 'agents', 'slot': 0, 'type': 'ProtocolError'}
        assert engines.applied == ([(NOOP, action(1, 0))] * 4 if case == 'crash' else [])
        return
    if case == 'short':
        assert not result.completed and result.outcome == 'aborted' and result.game_tics == 12 and result.decisions == 3
        assert result.failure['code'] == 'incomplete_competition_game'
        assert not execution['game_completed'] and execution['participant_failures'] == []
        return
    assert execution == {'match_started': True, 'game_completed': True, 'participant_failures': []}
    assert result.completed and result.game_tics == 4200 and result.decisions == 1050
    assert result.reason == 'time_limit' and result.outcome == 'win' and result.winner_slot == 1
    assert checkpoints[0]['winner_slot'] == 1
    if case == 'close_error':
        assert result.cleanup['engine']['errors'] == {'engine': 'OSError'}
    assert result.competition.pending_action_slots == ([0, 1] if case == 'both_slow' else [])
    expected = [(tuple(NOOP if slot in slow_slots and (case == 'both_slow' or tic < 8) else action(slot, tic)
                       for slot in (0, 1))) for tic in range(0, end_tic, 4)]
    assert engines.applied == [pair for pair in expected for _ in range(4)]
    assert [row.tic for row in result.competition.applied_actions] == list(range(0, end_tic, 4))
    assert [[a.action.model_dump() for a in row.actions] for row in result.competition.applied_actions] == [
        [a.to_payload() for a in pair] for pair in expected]
    expected_skipped = {'recover': (1, 0), 'both_slow': (1049, 1049)}
    assert result.competition.observations_skipped == expected_skipped.get(case, (0, 0))
    if case == 'recover':
        assert runners[0].agent.seen == [0, *range(8, end_tic, 4)]
        assert [row.actions[0].status for row in result.competition.applied_actions[:3]] == [
            'action_timeout', 'observation_skipped', 'accepted']


def test_competition_dockerfile_normalizes_submission_permissions():
    dockerfile = (Path(__file__).parents[1] / 'examples' / 'competition' / 'Dockerfile').read_text()
    assert 'COPY --chmod=0644 agent.py /agent.py' in dockerfile
    assert 'COPY --chmod=0644 cnn_agent.py /submission/agent.py' in dockerfile
    local_stage = dockerfile.split('AS local-zip-agent', 1)[1].split('\nFROM ', 1)[0]
    copy_pos = local_stage.index('COPY . /submission/')
    chmod_pos = local_stage.index('RUN chmod -R a+rX /submission')
    user_pos = local_stage.index('USER 10001:10001')
    assert copy_pos < chmod_pos < user_pos

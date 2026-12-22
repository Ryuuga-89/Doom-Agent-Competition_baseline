import json
from pathlib import Path
import socket
from concurrent.futures import ThreadPoolExecutor
from threading import Event
import time

import pytest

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
from vizdoom_battle.transport import Connection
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


@pytest.mark.parametrize('case', ['normal', 'recover', 'both_slow', 'crash'])
def test_competition_match_with_python_runners(case):
    config = json.loads((DOCS / 'match-competition-ai-vs-ai.json').read_text())
    match = MatchConfig.model_validate({**config, 'match_id': MATCH_ID})
    release = Event()
    action_sent = Event()
    slow_slots = (0, 1) if case == 'both_slow' else (0,) if case in ('recover', 'crash') else ()

    def action(slot, tic):
        return SafeAction((0,) * 7, float(tic + 1), slot + 1)

    class Agent(RandomAgent):
        def __init__(self, slot):
            self.slot, self.seen = slot, []

        def act(self, obs):
            self.seen.append(obs.tic)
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
            finished = self.tic == 12
            return tuple(EngineFrame(self.tic, finished, finished, False, 0, 0,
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
            pass

    sessions, runners = [], []
    for slot in (0, 1):
        server, client = socket.socketpair()
        sessions.append(ServerSession(Connection(server, 1.), MATCH_ID, PROFILE, slot, action_timeout=.1))
        conn = AgentConnection(client, 1.) if slot == 0 else Connection(client, 1.)
        runners.append(AgentRunner(conn, MATCH_ID, requirements(slot), Agent(slot)))
    engines = Engines()
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(runner.run) for runner in runners]
        try:
            raw = MatchController(match, PROFILE, tuple(sessions), engines).run().to_payload()
        finally:
            release.set()
        if case == 'crash':
            with pytest.raises(RuntimeError, match='agent crashed'):
                futures[0].result()
        else:
            assert [future.result() for future in futures] == ['time_limit'] * 2

    result = formal_result(match, raw)
    assert result.invalid_actions == [0, 0]
    assert result.competition.action_timeouts == tuple(int(slot in slow_slots) for slot in (0, 1))
    if case == 'crash':
        assert result.outcome == 'aborted' and result.reason == 'agent_error'
        assert result.failure == {'phase': 'agents', 'slot': 0, 'type': 'ProtocolError'}
        assert engines.applied == [(NOOP, action(1, 0))] * 4
        return
    assert result.completed and result.game_tics == 12 and result.decisions == 3
    assert result.competition.pending_action_slots == ([0, 1] if case == 'both_slow' else [])
    expected = [(tuple(NOOP if slot in slow_slots and (case == 'both_slow' or tic < 8) else action(slot, tic)
                       for slot in (0, 1))) for tic in (0, 4, 8)]
    assert engines.applied == [pair for pair in expected for _ in range(4)]
    assert [row.tic for row in result.competition.applied_actions] == [0, 4, 8]
    assert [[a.action.model_dump() for a in row.actions] for row in result.competition.applied_actions] == [
        [a.to_payload() for a in pair] for pair in expected]
    expected_skipped = {'normal': (0, 0), 'recover': (1, 0), 'both_slow': (2, 2)}
    assert result.competition.observations_skipped == expected_skipped[case]
    if case == 'recover':
        assert runners[0].agent.seen == [0, 8]
        assert [row.actions[0].status for row in result.competition.applied_actions] == [
            'action_timeout', 'observation_skipped', 'accepted']

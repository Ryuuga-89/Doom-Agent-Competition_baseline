import json
from pathlib import Path
import socket
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from vizdoom_battle.agent_session import ServerSession
from vizdoom_battle.match_config import resolve_match
from vizdoom_battle.profiles import COMPETITION_AI_VS_AI as PROFILE, AgentRequirements
from vizdoom_battle.sandbox import SandboxPolicy
from vizdoom_battle.transport import Connection
from vizdoom_battle.protocol import Message, MessageType as Kind, encode_control, match_key
from test_protocol import observation

DOCS = Path(__file__).parents[2] / 'docs' / 'examples'


def test_competition_settings():
    policy = SandboxPolicy.model_validate_json((DOCS / 'competition-sandbox.json').read_text())
    assert PROFILE.rules.episode_timeout == 4200
    assert PROFILE.decision_interval == 4
    assert PROFILE.rules.episode_timeout // PROFILE.decision_interval == 1050
    assert policy.wall_limit(PROFILE) == pytest.approx(135)
    assert policy.action_seconds == 0.1
    assert policy.cpus == 1
    assert policy.memory == 4 * 1024**3
    assert resolve_match(json.loads((DOCS / 'match-competition-ai-vs-ai.json').read_text())) == PROFILE


@pytest.mark.parametrize('respond', [True, False])
def test_competition_action_deadline_only_applies_to_action(respond):
    receiver, sender = socket.socketpair()
    session = ServerSession(Connection(receiver, 1.), 'tournament-test', PROFILE, 0, action_timeout=.1)
    peer = Connection(sender, 1.)
    release = Event()
    key = match_key('tournament-test')

    def send():
        assert peer.receive().kind == Kind.INIT
        # Initialization uses its own longer frame deadline.
        release.wait(.15)
        agent = AgentRequirements(agent_profile_id='test-agent', agent_profile_version='1.0.0',
                                  required_io=PROFILE.io_for(0))
        peer.send(Message(Kind.INIT, key, 0, encode_control(agent.model_dump(mode='json'))))
        assert peer.receive().kind == Kind.RESET
        peer.send(Message(Kind.RESET, key, 0, b'{}'))
        assert peer.receive().kind == Kind.OBSERVATION
        if respond:
            action = {'buttons': [0] * 7, 'turn_delta': 0, 'weapon': 0}
            peer.send(Message(Kind.ACTION, key, 0, encode_control(action)))
        release.wait(.5)

    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(send)
        try:
            session.initialize()
            session.reset()
            if respond:
                assert session.exchange(observation(PROFILE.io_for(0))).accepted
                assert len(session.action_wait_seconds) == 1
            else:
                with pytest.raises(TimeoutError):
                    session.exchange(observation(PROFILE.io_for(0)))
                assert session.state == 'CLOSED'
        finally:
            release.set()
            session.close()
        future.result()
        peer.close()

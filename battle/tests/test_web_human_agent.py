"""Web Human IPC and the unchanged public AgentRunner wire."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
from pathlib import Path
import socket
import tempfile
import time

import pytest

from vizdoom_battle import evaluation, human_input, sandbox, web_human_agent as web
from vizdoom_battle.agent_session import ServerSession
from vizdoom_battle.game_io import SafeAction
from vizdoom_battle.match_config import MatchConfig
from vizdoom_battle.profiles import HUMAN_VS_AI
from vizdoom_battle.transport import AgentListener, TransportError
from test_protocol import observation
from test_sandbox import example_match


IO = HUMAN_VS_AI.io_for(1)
NOOP = SafeAction((0,) * 7, 0., 0)


def message(seq, **overrides):
    return json.dumps(dict(seq=seq, sent_ns=time.monotonic_ns(), active=True,
                           keys=[], attack=False, dx=0, weapon=0) | overrides).encode()


def send_input(gateway, seq, **fields):
    data = message(seq, **fields)
    gateway.sendall(web.INPUT_HEADER.pack(len(data)) + data)


@contextmanager
def session(*, gateway_mode=0o600):
    with tempfile.TemporaryDirectory(prefix="vz-wh-") as directory:
        root = Path(directory)
        gateway_path = root / "gateway.sock"
        telemetry = root / "telemetry.json"
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as gateway, AgentListener(root / "battle", 2) as battle:
            if gateway_mode is not None:
                gateway.bind(str(gateway_path))
                gateway_path.chmod(gateway_mode)
                gateway.listen(1)
            gateway.settimeout(2)
            with ThreadPoolExecutor() as pool:
                result = pool.submit(web.run_web, battle.path, gateway_path, "match", IO,
                                     timeout=3, startup_timeout=2, telemetry=telemetry)
                server = ServerSession(battle.accept(), "match", HUMAN_VS_AI, 1)
                try:
                    if gateway_mode == 0o600:
                        with gateway.accept()[0] as peer:
                            peer.settimeout(2)
                            yield server, peer, result, telemetry
                    else:
                        yield server, None, result, telemetry
                finally:
                    server.close()


def test_action_longitudinal_lateral_conflicts_and_edge_consumption(monkeypatch):
    now = 1_000_000_000
    monkeypatch.setattr(web.time, "monotonic_ns", lambda: now)
    agent = web.WebHumanAgent(None, lambda: None)
    agent._apply_input(message(0, keys=["w"], attack=True))
    now += 1
    agent.reset(IO)
    assert agent.act(observation(IO)) == NOOP
    agent._apply_input(message(1, keys=["w", "s", "a", "lshift", "e"], attack=True, dx=200, weapon=7))
    assert agent.act(observation(IO, 1)) == SafeAction((0, 0, 1, 0, 1, 1, 1), 15., 7)
    assert agent.act(observation(IO, 2)) == SafeAction((0, 0, 1, 0, 1, 1, 1), 0., 0)
    agent._apply_input(message(2, keys=["a", "d", "space"], dx=-2048, weapon=1))
    assert agent.act(observation(IO, 3)) == SafeAction((0, 0, 0, 0, 1, 0, 0), -15., 1)


def test_inactive_releases_and_resume_uses_only_fresh_input(monkeypatch):
    now = 1_000_000_000
    monkeypatch.setattr(web.time, "monotonic_ns", lambda: now)
    agent = web.WebHumanAgent(None, lambda: None)
    agent.reset(IO)
    agent._apply_input(message(0, keys=["w"], attack=True, dx=100, weapon=2))
    now += 10_000_000
    agent._apply_input(message(1, active=False))
    assert agent.act(observation(IO)) == NOOP

    agent._apply_input(message(2, keys=["w"], attack=True, dx=100, weapon=2))
    now += 10_000_000
    agent._apply_input(message(3, active=False))
    # Resume within the previous input's TTL without a game tic between release and resume.
    now += 10_000_000
    agent._apply_input(message(4, keys=["d"], dx=-20))
    assert agent.act(observation(IO, 1)) == SafeAction((0, 0, 0, 1, 0, 0, 0), -3., 0)

    now += human_input.INPUT_IDLE_NS - 1
    agent._apply_input(message(5, active=False))
    now += 1
    with pytest.raises(TimeoutError):
        agent._apply_input(message(6, keys=["w"]))


def test_expiry_discards_held_input_and_unconsumed_edges(monkeypatch):
    now = 1_000_000_000
    monkeypatch.setattr(web.time, "monotonic_ns", lambda: now)
    agent = web.WebHumanAgent(None, lambda: None)
    agent.reset(IO)
    agent._apply_input(message(0, keys=["w"], attack=True, dx=100, weapon=2))
    now += human_input.INPUT_TTL_NS
    agent._apply_input(message(1, sent_ns=now - human_input.INPUT_TTL_NS, keys=["w"], dx=50, weapon=3))
    assert agent.act(observation(IO)) == NOOP
    agent._apply_input(message(2, keys=["d"], dx=100, weapon=2))
    now += human_input.INPUT_TTL_NS
    agent._apply_input(message(3, keys=["s"], dx=-20))
    assert agent.act(observation(IO, 1)) == SafeAction((0, 1, 0, 0, 0, 0, 0), -3., 0)
    agent._apply_input(message(4, keys=["w"], dx=100, weapon=3))
    now += human_input.INPUT_TTL_NS - 1
    agent._apply_input(message(5, keys=["w"]))
    now += 1
    assert agent.act(observation(IO, 2)) == SafeAction((1, 0, 0, 0, 0, 0, 0), 0., 0)


def test_agent_runner_frame_and_controls_with_slow_reader():
    with session() as (server, gateway, result, telemetry):
        requirements = server.initialize()
        assert requirements.required_io == IO and requirements.agent_profile_id == "web-human"
        server.reset()
        first = observation(IO, 0)
        assert server.exchange(first).action == NOOP
        with gateway.makefile("rb") as frames:
            header = frames.read(web.FRAME_HEADER.size)
            assert web.FRAME_HEADER.unpack(header) == (b"WHF1", 0, 640, 480, len(first.image))
            assert frames.read(len(first.image)) == first.image

        # Hold off further video reads. A fragmented control message still reaches Battle.
        data = message(0, keys=["d"], attack=True, dx=-20, weapon=3)
        prefix = web.INPUT_HEADER.pack(len(data))
        gateway.sendall(prefix[:2])
        gateway.sendall(prefix[2:] + data[:5])
        gateway.sendall(data[5:])
        actions = []
        for tic in range(1, 31):
            reply = server.exchange(observation(IO, tic))
            assert reply.accepted
            actions.append(reply.action)
        edge = SafeAction((0, 0, 0, 1, 1, 0, 0), -3., 3)
        held = SafeAction(edge.buttons, 0., 0)
        assert actions.count(edge) == 1
        assert actions[actions.index(edge) + 1] == held
        server.finish("time_limit")
        assert result.result(2) == "time_limit"
        evidence = json.loads(telemetry.read_text())
        assert evidence["actions"] == 31
        assert evidence["frames_dropped"] > 0 and not evidence["ipc_thread_alive"]


@pytest.mark.parametrize("fault", [
    "disconnect", "oversize", "replay", "schema", "future", "neutral",
])
def test_gateway_failure_unblocks_runner_while_battle_is_idle(fault):
    with session() as (server, gateway, result, telemetry):
        server.initialize()
        server.reset()
        if fault == "disconnect":
            gateway.shutdown(socket.SHUT_RDWR)
        elif fault == "oversize":
            gateway.sendall(web.INPUT_HEADER.pack(web.MAX_INPUT_BYTES + 1))
        else:
            data = {"schema": message(0, keys=["unknown"]),
                    "future": message(0, sent_ns=time.monotonic_ns() + human_input.INPUT_TTL_NS),
                    "neutral": message(0, active=False, attack=True), "replay": message(0)}[fault]
            frame = web.INPUT_HEADER.pack(len(data)) + data
            gateway.sendall(frame * (2 if fault == "replay" else 1))
        reason = "gateway_disconnected" if fault == "disconnect" else "gateway_invalid_input"
        assert result.result(1) == reason
        assert json.loads(telemetry.read_text())["reason"] == reason
        with pytest.raises(TransportError):
            server.connection.receive()


@pytest.mark.parametrize("mode", [None, 0o660])
def test_gateway_missing_or_not_private_closes_battle(mode):
    with session(gateway_mode=mode) as (server, _, result, telemetry):
        assert result.result(1) == "gateway_unavailable"
        assert json.loads(telemetry.read_text())["error"] == ("FileNotFoundError" if mode is None else "PermissionError")
        with pytest.raises(TransportError):
            server.connection.receive()


def test_gateway_rejects_a_different_peer_uid(monkeypatch):
    # Use the real SO_PEERCRED result and vary only the reported peer UID.
    unpack = web.PEER_CREDENTIALS.unpack

    class DifferentPeer:
        size = web.PEER_CREDENTIALS.size

        @staticmethod
        def unpack(data):
            pid, uid, gid = unpack(data)
            return pid, uid + 1, gid

    monkeypatch.setattr(web, "PEER_CREDENTIALS", DifferentPeer)
    with tempfile.TemporaryDirectory(prefix="t51-", dir="/tmp") as directory:
        path = Path(directory) / "g.sock"
        with socket.socket(socket.AF_UNIX) as gateway:
            gateway.bind(str(path))
            path.chmod(0o600)
            gateway.listen(1)
            with pytest.raises(PermissionError, match="peer UID"):
                web.connect_gateway(path, 1)


def test_input_idle_even_without_observations(monkeypatch):
    monkeypatch.setattr(human_input, "INPUT_IDLE_NS", 150_000_000)
    with session() as (server, _, result, telemetry):
        server.initialize()
        server.reset()
        assert result.result(1) == "gateway_input_timeout"
        assert not json.loads(telemetry.read_text())["ipc_thread_alive"]


@pytest.mark.parametrize("active", [False, True], ids=["inactive", "active-neutral"])
def test_neutral_heartbeats_and_active_input_deadline(monkeypatch, active):
    monkeypatch.setattr(human_input, "INPUT_IDLE_NS", 450_000_000)
    with session() as (server, gateway, result, telemetry):
        server.initialize()
        server.reset()
        send_input(gateway, 0, keys=["w"])
        tic = 0
        deadline = time.monotonic() + .15
        while time.monotonic() < deadline:
            reply = server.exchange(observation(IO, tic))
            tic += 1
            if reply.action.buttons[0]:
                break
        else:
            pytest.fail("active input was not applied")

        neutral_seen = False
        for seq in range(1, 32):
            try:
                send_input(gateway, seq, active=active)
                reply = server.exchange(observation(IO, tic))
            except (BrokenPipeError, ConnectionResetError, TransportError):
                assert not active
                break
            tic += 1
            if neutral_seen:
                assert reply.action == NOOP
            neutral_seen |= reply.action == NOOP
            time.sleep(.025)
        assert neutral_seen
        if active:
            server.finish("time_limit")
            assert result.result(1) == "time_limit"
        else:
            assert result.result(1) == "gateway_input_timeout"
        assert not json.loads(telemetry.read_text())["ipc_thread_alive"]


def human_match():
    data = example_match().model_dump()
    data["game_profile"]["id"] = HUMAN_VS_AI.id
    data["participants"][1].update(id="human", kind="human", image=None)
    return MatchConfig.model_validate(data)


def test_host_options_require_human_slot_and_dedicated_match(tmp_path):
    match = example_match()
    path = tmp_path / "gateway.sock"
    with pytest.raises(ValueError, match="Human slot 1"):
        sandbox.run_match(match, tmp_path, "fixture", web_human_socket=path)
    with pytest.raises(ValueError, match="Human slot 1"):
        evaluation.evaluate(match, assets=tmp_path, server_image="fixture", state_dir=tmp_path, web_human_socket=path)
    with pytest.raises(ValueError, match="single match"):
        evaluation.evaluate([match, match], assets=tmp_path, server_image="fixture", state_dir=tmp_path,
                            web_human_socket=path)


def test_human_requires_gateway_before_admission_or_docker(tmp_path, monkeypatch):
    monkeypatch.setattr(sandbox, "docker", lambda *args: pytest.fail("invalid settings reached Docker"))
    match = human_match()
    state_dir = tmp_path / "state"
    for path, error in ((None, "requires web_human_socket"), ("relative.sock", "short absolute path")):
        with pytest.raises(ValueError, match=error):
            sandbox.run_match(match, tmp_path, "fixture", web_human_socket=path)
        with pytest.raises(ValueError, match=error):
            evaluation.evaluate(match, assets=tmp_path, server_image="fixture", state_dir=state_dir,
                                web_human_socket=path)
    assert not state_dir.exists()
    with pytest.raises(ValueError, match="nominal match duration"):
        sandbox.run_match(match, tmp_path, "fixture", policy=sandbox.SandboxPolicy(wall_seconds=120))


def test_invalid_gateway_endpoint_rejected_before_docker(monkeypatch):
    monkeypatch.setattr(sandbox, "docker", lambda *args: pytest.fail("invalid endpoint reached Docker"))
    match = human_match()
    with tempfile.TemporaryDirectory(prefix="vz-wh-") as directory:
        root = Path(directory)
        path = root / "gateway.sock"
        with pytest.raises(FileNotFoundError, match="Web Human Gateway socket is missing"):
            sandbox.run_match(match, root, "fixture", web_human_socket=path)
        path.touch(mode=0o600)
        with pytest.raises(PermissionError, match="mode-0600 socket"):
            sandbox.run_match(match, root, "fixture", web_human_socket=path)

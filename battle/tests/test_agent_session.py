"""接続契約・状態遷移・Runner cleanup・独立プロセスの並列通信。"""

from concurrent.futures import ThreadPoolExecutor
import multiprocessing
from pathlib import Path
import socket
import subprocess
import sys
import tempfile

import pytest

from vizdoom_battle.agent_runner import AgentRunner, RandomAgent
from vizdoom_battle.agent_session import ServerSession
from vizdoom_battle.game_io import SafeAction, validate_action
from vizdoom_battle.profiles import AI_VS_AI, HUMAN_VS_AI, AgentRequirements
from vizdoom_battle.protocol import Message, MessageType as Kind, ProtocolError, encode_control, match_key
from vizdoom_battle.transport import AgentListener, Connection, connect
from test_protocol import observation

IO = AI_VS_AI.io_for(0)


def requirements(io=IO):
    return AgentRequirements(agent_profile_id="test", agent_profile_version="1.0.0", required_io=io)


@pytest.fixture
def sessions():
    a, b = socket.socketpair()
    server = ServerSession(Connection(a, .5), "match", AI_VS_AI, 0)
    peer = Connection(b, .5)
    yield server, peer
    server.close()
    peer.close()


def handshake(peer, req=None):
    assert peer.receive().kind == Kind.INIT
    peer.send(Message(Kind.INIT, match_key("match"), 0, encode_control((req or requirements()).model_dump(mode="json"))))


def reset_peer(peer):
    assert peer.receive().kind == Kind.RESET
    peer.send(Message(Kind.RESET, match_key("match"), 0, b"{}"))


@pytest.mark.parametrize("field", ["match", "step", "kind", "malformed", "disconnect", "timeout", "error"])
def test_bad_action_envelope(sessions, field):
    server, peer = sessions
    def remote():
        handshake(peer)
        reset_peer(peer)
        assert peer.receive().kind == Kind.OBSERVATION
        if field == "disconnect":
            peer.close()
            return
        if field == "timeout":
            return
        peer.send(Message(Kind.INIT if field == "kind" else Kind.ERROR if field == "error" else Kind.ACTION,
                          bytes(16) if field == "match" else match_key("match"),
                          1 if field == "step" else 0,
                          b"invalid" if field == "malformed" else b"{}"))
    with ThreadPoolExecutor() as pool:
        future = pool.submit(remote)
        server.initialize()
        server.reset()
        with pytest.raises((ProtocolError, ConnectionError, TimeoutError)):
            server.exchange(observation(IO))
        future.result()
    assert server.state == "CLOSED"
    assert server.connection.socket.fileno() == -1


def test_invalid_action_noop_and_next_step(sessions):
    server, peer = sessions
    def remote():
        handshake(peer)
        reset_peer(peer)
        for step, payload in enumerate([b'{"buttons":[1,1,0,0,0,0,0],"turn_delta":0,"weapon":1}',
                                        b'{"buttons":[0,0,0,0,1,0,0],"turn_delta":15,"weapon":7}']):
            message = peer.receive()
            assert message.step == step
            peer.send(Message(Kind.ACTION, match_key("match"), step, payload))
        assert peer.receive().kind == Kind.MATCH_END
    with ThreadPoolExecutor() as pool:
        future = pool.submit(remote)
        server.initialize()
        server.reset()
        result = server.exchange(observation(IO))
        assert not result.accepted
        assert result.action == SafeAction((0,) * 7, 0., 0)
        assert server.exchange(observation(IO, 1)).accepted
        server.finish()
        future.result()
    assert server.state == "CLOSED"


def test_incompatible_requirements_rejected_before_reset(sessions):
    server, peer = sessions
    with ThreadPoolExecutor() as pool:
        future = pool.submit(handshake, peer, requirements(HUMAN_VS_AI.io_for(1)))
        with pytest.raises(ValueError, match="incompatible"):
            server.initialize()
        future.result()
    assert peer.receive().kind == Kind.ERROR
    assert server.state == "CLOSED"


@pytest.mark.parametrize("operation", ["reset", "exchange", "finish"])
def test_out_of_order_server_calls(sessions, operation):
    server, _ = sessions
    with pytest.raises(ProtocolError):
        getattr(server, operation)(*([observation(IO)] if operation == "exchange" else []))
    assert server.state == "CLOSED"


class TrackingAgent(RandomAgent):
    def __init__(self, fail_at=None):
        super().__init__()
        self.events = []
        self.fail_at = fail_at

    def reset(self, io):
        self.events.append("reset")
        if self.fail_at == "reset":
            raise RuntimeError("test reset crash")
        super().reset(io)

    def act(self, obs):
        self.events.append("act")
        if self.fail_at == "act":
            raise RuntimeError("test act crash")
        return super().act(obs)

    def close(self):
        self.events.append("close")
        if self.fail_at == "close":
            raise RuntimeError("test close crash")


@pytest.mark.parametrize("fail_at", ["reset", "act", "close", None])
def test_runner_lifecycle_and_agent_crash(sessions, fail_at):
    server, peer = sessions
    agent = TrackingAgent(fail_at)
    runner = AgentRunner(peer, "match", requirements(), agent)
    with ThreadPoolExecutor() as pool:
        future = pool.submit(runner.run)
        server.initialize()
        if fail_at == "reset":
            with pytest.raises(ProtocolError):
                server.reset()
        else:
            server.reset()
            if fail_at == "act":
                with pytest.raises(ProtocolError):
                    server.exchange(observation(IO))
            else:
                assert server.exchange(observation(IO)).accepted
                server.finish()
        if fail_at:
            with pytest.raises(RuntimeError, match=f"test {fail_at} crash"):
                future.result()
        else:
            assert future.result() == "completed"
    assert agent.events[-1] == "close"
    assert agent.events.count("close") == 1
    assert runner.state == "CLOSED"
    assert peer.socket.fileno() == -1


def test_runner_rejects_incompatible_offer(sessions):
    server, peer = sessions
    agent = TrackingAgent()
    runner = AgentRunner(peer, "match", requirements(HUMAN_VS_AI.io_for(1)), agent)
    with ThreadPoolExecutor() as pool:
        future = pool.submit(runner.run)
        with pytest.raises(ProtocolError):
            server.initialize()
        with pytest.raises(ProtocolError, match="incompatible"):
            future.result()
    assert agent.events == ["close"]


@pytest.mark.parametrize("kind,step", [(Kind.ACTION, 0), (Kind.OBSERVATION, 0), (Kind.RESET, 1)])
def test_runner_rejects_pre_reset_data(sessions, kind, step):
    _, peer = sessions
    # Reverse roles to exercise runner against an invalid server.
    a, b = socket.socketpair()
    server_conn, client_conn = Connection(a, .5), Connection(b, .5)
    agent = TrackingAgent()
    runner = AgentRunner(client_conn, "match", requirements(), agent)
    try:
        with ThreadPoolExecutor() as pool:
            future = pool.submit(runner.run)
            server_conn.send(Message(Kind.INIT, match_key("match"), 0, encode_control({
                "match_id": "match", "slot": 0, "profile_id": AI_VS_AI.id, "profile_version": AI_VS_AI.version,
                "io": IO.model_dump(mode="json"), "fingerprint": IO.fingerprint})))
            assert server_conn.receive().kind == Kind.INIT
            server_conn.send(Message(kind, match_key("match"), step, b"{}"))
            with pytest.raises(ProtocolError):
                future.result()
        assert agent.events == ["close"]
    finally:
        server_conn.close()
        client_conn.close()


class IsolatedAgent(RandomAgent):
    def __init__(self, slot, barrier, results):
        super().__init__(slot)
        self.slot, self.barrier, self.results = slot, barrier, results
        self.count = 0

    def act(self, obs):
        # 全24項目と画像が当該slotのもの。両Agentが同時にactへ入れなければ失敗。
        assert obs == observation(self.io, self.count, self.slot + 10)
        self.barrier.wait(timeout=5)
        self.count += 1
        return SafeAction((0,) * len(self.io.action.buttons), float(self.slot), self.slot + 1)

    def close(self):
        self.results.put((self.slot, self.count))


def process_agent(path, slot, barrier, results):
    AgentRunner(connect(Path(path), 5), "parallel", requirements(AI_VS_AI.io_for(slot)),
                IsolatedAgent(slot, barrier, results)).run()


def test_two_processes_parallel():
    context = multiprocessing.get_context("spawn")
    barrier, results = context.Barrier(2), context.Queue()
    processes, servers = [], []
    with tempfile.TemporaryDirectory(prefix="vz5-") as root:
        with AgentListener(Path(root) / "a") as a, AgentListener(Path(root) / "b") as b:
            try:
                for slot, listener in enumerate((a, b)):
                    process = context.Process(target=process_agent, args=(str(listener.path), slot, barrier, results))
                    process.start()
                    processes.append(process)
                servers = [ServerSession(listener.accept(), "parallel", AI_VS_AI, slot)
                           for slot, listener in enumerate((a, b))]
                def serve(slot):
                    server = servers[slot]
                    server.initialize()
                    server.reset()
                    for step in range(10):
                        result = server.exchange(observation(server.io, step, slot + 10))
                        assert result.accepted and result.action.weapon == slot + 1
                    server.finish()
                with ThreadPoolExecutor(max_workers=2) as pool:
                    futures = [pool.submit(serve, slot) for slot in (0, 1)]
                    for future in futures:
                        future.result(timeout=15)
                for process in processes:
                    process.join(timeout=5)
                    assert process.exitcode == 0
                assert sorted(results.get(timeout=2) for _ in range(2)) == [(0, 10), (1, 10)]
            finally:
                for server in servers:
                    server.close()
                for process in processes:
                    if process.is_alive():
                        process.terminate()
                    process.join(timeout=5)
                results.close()
                results.join_thread()
        assert list(Path(root).iterdir()) == []


def test_random_runner_cli():
    with tempfile.TemporaryDirectory(prefix="vz5-cli-") as root:
        with AgentListener(Path(root) / "a") as listener:
            process = subprocess.Popen([sys.executable, "-m", "vizdoom_battle.agent_runner", "--socket",
                                        str(listener.path), "--match-id", "cli", "--slot", "0"],
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            server = None
            try:
                server = ServerSession(listener.accept(), "cli", AI_VS_AI, 0)
                server.initialize()
                server.reset()
                assert server.exchange(observation(IO)).accepted
                server.finish()
                stdout, stderr = process.communicate(timeout=5)
                assert process.returncode == 0, stderr.decode()
                assert stdout == b""
            finally:
                if server:
                    server.close()
                if process.poll() is None:
                    process.kill()
                process.communicate(timeout=5)


def test_random_actions_respect_profile():
    for io in (AI_VS_AI.io_for(0), HUMAN_VS_AI.io_for(1)):
        agent = RandomAgent(1)
        agent.reset(io)
        for _ in range(100):
            assert validate_action(io.action, agent.act(observation(io)).to_payload()).accepted


@pytest.mark.parametrize("operation", ["duplicate-reset", "tic-gap", "replayed-action"])
def test_repeated_or_skipped_sequence(sessions, operation):
    server, peer = sessions
    def remote():
        handshake(peer)
        reset_peer(peer)
        if operation == "duplicate-reset":
            return
        assert peer.receive().kind == Kind.OBSERVATION
        reply = Message(Kind.ACTION, match_key("match"), 0,
                        b'{"buttons":[0,0,0,0,0,0,0],"turn_delta":0,"weapon":0}')
        peer.send(reply)
        if operation == "replayed-action":
            peer.send(reply)
    with ThreadPoolExecutor() as pool:
        future = pool.submit(remote)
        server.initialize()
        server.reset()
        if operation == "duplicate-reset":
            with pytest.raises(ProtocolError):
                server.reset()
        else:
            assert server.exchange(observation(IO)).accepted
            with pytest.raises(ProtocolError):
                server.exchange(observation(IO, 2 if operation == "tic-gap" else 1))
        future.result()
    assert server.state == "CLOSED"


def test_process_abnormal_exit():
    with tempfile.TemporaryDirectory(prefix="vz5-exit-") as root:
        with AgentListener(Path(root) / "a") as listener:
            process = subprocess.Popen([sys.executable, "-m", "vizdoom_battle.agent_runner", "--socket",
                                        str(listener.path), "--match-id", "exit", "--slot", "0"],
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            server = None
            try:
                server = ServerSession(listener.accept(), "exit", AI_VS_AI, 0)
                server.initialize()
                server.reset()
                process.kill()
                process.wait(timeout=5)
                with pytest.raises((ConnectionError, OSError)):
                    server.exchange(observation(IO))
                assert server.state == "CLOSED"
            finally:
                if server:
                    server.close()
                if process.poll() is None:
                    process.kill()
                process.wait(timeout=5)


@pytest.mark.parametrize("early_end", [False, True])
def test_k4_and_finish_before_reset(early_end):
    from vizdoom_battle.profiles import GameProfile
    data = AI_VS_AI.model_dump(mode="json")
    data["decision_interval"] = 4
    profile = GameProfile.model_validate(data)
    io = profile.io_for(0)
    a, b = socket.socketpair()
    server = ServerSession(Connection(a, 1), "k4", profile, 0)
    agent = TrackingAgent()
    runner = AgentRunner(Connection(b, 1), "k4", requirements(io), agent)
    try:
        with ThreadPoolExecutor() as pool:
            future = pool.submit(runner.run)
            server.initialize()
            if not early_end:
                server.reset()
                for tic in (0, 4, 8):
                    assert server.exchange(observation(io, tic)).accepted
            server.finish("cancelled" if early_end else "completed")
            assert future.result() == ("cancelled" if early_end else "completed")
        assert agent.events == (["close"] if early_end else ["reset", "act", "act", "act", "close"])
    finally:
        server.close()
        runner.close()

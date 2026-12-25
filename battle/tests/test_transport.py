"""部分I/O、絶対期限、専用UDSと所有物のcleanup。"""

from concurrent.futures import ThreadPoolExecutor
import socket
import time
import pytest

from vizdoom_battle.protocol import HEADER, MAGIC, Message, MessageType as Kind, ProtocolError, encode_header
from vizdoom_battle.transport import AgentListener, Connection, TransportError, connect


@pytest.fixture
def peers():
    a, b = socket.socketpair()
    connection = Connection(a, .2)
    yield connection, b
    connection.close()
    b.close()


def test_partial_header_and_payload(peers):
    connection, peer = peers
    expected = Message(Kind.INIT, bytes(16), 0, b"{\"ok\":true}")
    data = encode_header(expected) + expected.payload
    def writer():
        for byte in data:
            peer.sendall(bytes([byte]))
            time.sleep(.001)
    with ThreadPoolExecutor() as executor:
        future = executor.submit(writer)
        assert connection.receive() == expected
        future.result()


@pytest.mark.parametrize("prefix", [b"", b"VZ", encode_header(Message(Kind.ACTION, bytes(16), 0, b"{}")) + b"{"])
def test_truncated_or_disconnected(peers, prefix):
    connection, peer = peers
    peer.sendall(prefix)
    peer.close()
    with pytest.raises(TransportError):
        connection.receive()
    assert connection.socket.fileno() == -1


def test_receive_timeout(peers):
    connection, _ = peers
    start = time.monotonic()
    with pytest.raises(TimeoutError):
        connection.receive()
    assert time.monotonic() - start < 1
    assert connection.socket.fileno() == -1


def test_slow_drip_does_not_restart_deadline(peers):
    connection, peer = peers
    data = encode_header(Message(Kind.ACTION, bytes(16), 0, b"{}"))
    def writer():
        for byte in data:
            try:
                peer.sendall(bytes([byte]))
            except OSError:
                return
            time.sleep(.02)
    with ThreadPoolExecutor() as executor:
        future = executor.submit(writer)
        start = time.monotonic()
        with pytest.raises(TimeoutError):
            connection.receive()
        assert time.monotonic() - start < .6
        future.result()


def test_huge_header_rejected_without_waiting_for_body(peers):
    connection, peer = peers
    peer.sendall(HEADER.pack(MAGIC, 1, 3, bytes(16), 0, 2**32 - 1))
    with pytest.raises(ProtocolError, match="too large"):
        connection.receive()


def test_send_backpressure_timeout(peers):
    connection, _ = peers
    connection.socket.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 1024)
    with pytest.raises(TimeoutError):
        connection.send(Message(Kind.OBSERVATION, bytes(16), 0, b"x" * (1024 * 1024)))
    assert connection.socket.fileno() == -1


def test_agent_directories_and_lifecycle(socket_dir):
    # Dockerでは各directoryだけを該当Agentにmountする（親は渡さない）。
    with AgentListener(socket_dir / "agent-a") as a, AgentListener(socket_dir / "agent-b") as b:
        assert a.directory != b.directory
        for own, other in ((a, b), (b, a)):
            mount = own.agent_mount()
            assert mount == {"Type": "bind", "Source": str(own.directory.resolve()),
                             "Target": "/run/vizdoom", "ReadOnly": True}
            assert mount["Source"] != str(socket_dir.resolve())
            assert not other.path.is_relative_to(own.directory)
        assert list(a.directory.iterdir()) == [a.path]
        assert list(b.directory.iterdir()) == [b.path]
        assert a.directory.stat().st_mode & 0o777 == 0o700
        assert a.path.stat().st_mode & 0o777 == 0o600
        client = connect(a.path)
        server = a.accept()
        try:
            assert server.socket.family == socket.AF_UNIX
            with pytest.raises(TransportError):
                a.accept()
            with pytest.raises(OSError):
                connect(a.path, .1)
        finally:
            client.close()
            server.close()
    assert list(socket_dir.iterdir()) == []


def test_existing_directory_is_not_removed(tmp_path):
    directory = tmp_path / "existing"
    directory.mkdir()
    marker = directory / "keep"
    marker.write_text("keep")
    with pytest.raises(FileExistsError):
        AgentListener(directory)
    assert marker.read_text() == "keep"


def test_accept_and_connect_timeout_cleanup(socket_dir):
    with AgentListener(socket_dir / "a", .02) as listener:
        with pytest.raises(TimeoutError):
            listener.accept()
    with pytest.raises(OSError):
        connect(socket_dir / "missing", .02)
    assert list(socket_dir.iterdir()) == []


def test_startup_allowance_does_not_change_frame_deadline(socket_dir):
    with AgentListener(socket_dir / 'a', .02) as listener:
        def delayed_connect():
            time.sleep(.08)  # 旧accept/frame期限より遅い、正常な準備。
            return connect(listener.path, .5)
        with ThreadPoolExecutor() as executor:
            client = executor.submit(delayed_connect)
            server = listener.accept(timeout=.5)
            peer = client.result()
        try:
            assert server.timeout == .02
            start = time.monotonic()
            with pytest.raises(TimeoutError):
                server.receive()
            assert time.monotonic() - start < .2
        finally:
            server.close()
            peer.close()


@pytest.mark.parametrize('timeout', [0, -1, float('inf'), float('nan')])
def test_invalid_startup_allowance(socket_dir, timeout):
    with AgentListener(socket_dir / 'a') as listener:
        with pytest.raises(ValueError):
            listener.accept(timeout=timeout)


@pytest.mark.parametrize("timeout", [0, -1, float("inf"), float("nan")])
def test_invalid_timeout(tmp_path, timeout):
    with pytest.raises(ValueError):
        AgentListener(tmp_path / "a", timeout)
    assert not (tmp_path / "a").exists()


def test_listener_close_is_idempotent(socket_dir):
    with AgentListener(socket_dir / "a") as listener:
        listener.close()
        listener.close()
    assert list(socket_dir.iterdir()) == []

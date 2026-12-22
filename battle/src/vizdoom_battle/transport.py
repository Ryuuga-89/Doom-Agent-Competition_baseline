"""期限付きAF_UNIX/SOCK_STREAM。ゲームの状態遷移は扱わない。"""

from contextlib import contextmanager
import math
import os
from pathlib import Path
import socket
import time

from vizdoom_battle.protocol import HEADER, Message, ProtocolError, decode_header, encode_header


class TransportError(ConnectionError):
    pass


@contextmanager
def host_socket_path(path: Path):
    """Address a socket in a long Linux host path without creating a filesystem alias."""
    if len(os.fsencode(path)) < 104:
        yield os.fspath(path)
        return
    fd = os.open(path.parent, os.O_PATH | os.O_DIRECTORY)
    try:
        yield f'/proc/self/fd/{fd}/{path.name}'
    finally:
        os.close(fd)


def checked_timeout(timeout: float) -> float:
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("timeout must be positive and finite")
    return timeout


class Connection:
    def __init__(self, sock: socket.socket, timeout: float = 5.):
        self.timeout = checked_timeout(timeout)
        self.socket = sock

    def close(self) -> None:
        # Controllerからの停止で、別threadのrecvも期限を待たず解除する。
        try:
            self.socket.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.socket.close()

    def _remaining(self, deadline: float) -> None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("frame deadline exceeded")
        self.socket.settimeout(remaining)

    def _read(self, size: int, deadline: float) -> bytes:
        data = bytearray()
        while len(data) < size:
            self._remaining(deadline)
            chunk = self.socket.recv(min(size - len(data), 64 * 1024))
            if not chunk:
                raise TransportError("peer disconnected during frame")
            data.extend(chunk)
        return bytes(data)

    def receive(self, *, timeout: float | None = None) -> Message:
        deadline = time.monotonic() + (self.timeout if timeout is None else checked_timeout(timeout))
        try:
            kind, match, step, size = decode_header(self._read(HEADER.size, deadline))
            payload = self._read(size, deadline)
            if timeout is not None and time.monotonic() > deadline:
                raise TimeoutError("frame deadline exceeded")
            return Message(kind, match, step, payload)
        except (OSError, ProtocolError, TimeoutError):
            self.close()
            raise

    def send(self, message: Message) -> None:
        try:
            header = encode_header(message)
            deadline = time.monotonic() + self.timeout
            # sendallは呼び出し全体にtimeoutを適用する。
            self._remaining(deadline)
            self.socket.sendall(header)
            self._remaining(deadline)
            self.socket.sendall(message.payload)
        except (OSError, ProtocolError, TimeoutError):
            self.close()
            raise


def connect(path: Path, timeout: float = 5.) -> Connection:
    timeout = checked_timeout(timeout)
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.settimeout(timeout)
        sock.connect(str(path))
        return Connection(sock, timeout)
    except BaseException:
        sock.close()
        raise


class AgentListener:
    """新規の専用directoryを所有し、一度だけacceptする。再接続は不可。"""

    def __init__(self, directory: Path, timeout: float = 5.):
        self.timeout = checked_timeout(timeout)
        self.directory = Path(directory)
        self.path = self.directory / "agent.sock"
        self._accepted = False
        self.directory.mkdir(mode=0o700)  # 既存pathを再利用・削除しない
        self._closed = False
        self.socket = None
        try:
            self.socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self.socket.bind(str(self.path))
            self.path.chmod(0o600)
            self.socket.listen(1)
            self.socket.settimeout(timeout)
        except BaseException:
            self.close()
            raise

    def accept(self, *, timeout: float | None = None) -> Connection:
        if self._accepted:
            raise TransportError("agent connection already accepted")
        # 接続前の準備期限と、接続後の各frameの期限は独立。
        self.socket.settimeout(self.timeout if timeout is None else checked_timeout(timeout))
        sock, _ = self.socket.accept()
        self._accepted = True
        self.socket.close()
        return Connection(sock, self.timeout)

    def agent_mount(self) -> dict[str, object]:
        """Docker Engine Mount形式。該当Agentへ渡す専用directoryだけを返す。"""
        return {"Type": "bind", "Source": str(self.directory.resolve()),
                "Target": "/run/vizdoom", "ReadOnly": True}

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self.socket is not None:
            self.socket.close()
        self.path.unlink(missing_ok=True)
        self.directory.rmdir()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

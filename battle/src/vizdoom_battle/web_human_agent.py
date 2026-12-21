"""Host Web Human Agent. Gateway IPC carries raw public frames and expiring input."""

import argparse
from collections import deque
from collections.abc import Callable
import os
from pathlib import Path
import select
import socket
import stat
import struct
import threading
import time

from pydantic import ValidationError

from vizdoom_battle.agent_runner import AgentRunner
from vizdoom_battle.human_input import HumanInput, HumanInputController
from vizdoom_battle.ownership import atomic_json
from vizdoom_battle.process_utils import set_parent_death_signal
from vizdoom_battle.profiles import AgentRequirements, GameIO, STANDARD_PROFILES
from vizdoom_battle.protocol import ProtocolError, decode_control
from vizdoom_battle.transport import connect


INPUT_HEADER = struct.Struct("!I")
FRAME_HEADER = struct.Struct("!4sQHHI")
PEER_CREDENTIALS = struct.Struct("3i")
MAX_INPUT_BYTES = 1024


def validate_gateway_path(path: str | Path) -> None:
    if not Path(path).is_absolute() or len(os.fsencode(path)) >= 104 or "\0" in str(path):
        raise ValueError("Web Human Gateway socket must be a short absolute path")


def validate_gateway_endpoint(path: Path) -> None:
    validate_gateway_path(path)
    try:
        parent = path.parent.lstat()
        endpoint = path.lstat()
    except FileNotFoundError as exc:
        raise FileNotFoundError("Web Human Gateway socket is missing. Start the Web Gateway first.") from exc
    uid = os.getuid()
    if (parent.st_uid != uid or not stat.S_ISDIR(parent.st_mode) or parent.st_mode & 0o077
            or endpoint.st_uid != uid or not stat.S_ISSOCK(endpoint.st_mode)
            or stat.S_IMODE(endpoint.st_mode) != 0o600):
        raise PermissionError("Gateway requires an owned private directory and a mode-0600 socket")


def connect_gateway(path: Path, timeout: float) -> socket.socket:
    validate_gateway_endpoint(path)
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.settimeout(timeout)
        sock.connect(str(path))
        _, peer_uid, _ = PEER_CREDENTIALS.unpack(
            sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, PEER_CREDENTIALS.size))
        if peer_uid != os.getuid():
            raise PermissionError("Gateway peer UID differs from the host user")
        sock.setblocking(False)
        return sock
    except BaseException:
        sock.close()
        raise


class WebHumanAgent(HumanInputController):
    def __init__(self, gateway: socket.socket, stop_battle: Callable[[], None]):
        super().__init__(measure=os.getenv("VIZDOOM_WEB_HUMAN_AUDIT_TIMING") == "1")
        self.gateway = gateway
        self.stop_battle = stop_battle
        self.failure: str | None = None
        self.frames_sent = 0

    def _apply_input(self, data: bytes) -> None:
        self.apply_input(HumanInput.model_validate(decode_control(data)))

    def _take_frame(self) -> tuple[memoryview, ...]:
        with self.lock:
            if self.frame is None:
                return ()
            frame, self.frame = self.frame, None
            image = self.io.observation.image
        header = FRAME_HEADER.pack(b"WHF1", frame.tic, image.width, image.height, len(frame.image))
        return memoryview(header), memoryview(frame.image)

    def _exchange(self) -> None:
        incoming = bytearray()
        size = None
        outgoing: deque[memoryview] = deque()
        while not self.stopped.is_set():
            with self.lock:
                sending = bool(outgoing) or self.frame is not None
                self._check_input_deadline(time.monotonic_ns())
            readable, writable, _ = select.select([self.gateway], [self.gateway] if sending else [], [], .01)
            if readable:
                target = INPUT_HEADER.size if size is None else size
                chunk = self.gateway.recv(target - len(incoming))
                if not chunk:
                    raise ConnectionError("Gateway disconnected")
                incoming.extend(chunk)
                if len(incoming) == target:
                    if size is None:
                        size, = INPUT_HEADER.unpack(incoming)
                        if not 1 <= size <= MAX_INPUT_BYTES:
                            raise ValueError("invalid Gateway message length")
                    else:
                        self._apply_input(incoming)
                        size = None
                    incoming.clear()
            if writable:
                if not outgoing:
                    outgoing.extend(self._take_frame())
                if outgoing:
                    sent = self.gateway.send(outgoing[0])
                    if sent == len(outgoing[0]):
                        outgoing.popleft()
                        if not outgoing:
                            self.frames_sent += 1
                    else:
                        outgoing[0] = outgoing[0][sent:]

    def exchange(self) -> None:
        try:
            self._exchange()
        except Exception as exc:
            with self.lock:
                if self.stopped.is_set():
                    return
                if isinstance(exc, TimeoutError):
                    self.failure = "gateway_input_timeout"
                elif isinstance(exc, (ProtocolError, ValueError)):
                    self.failure = "gateway_invalid_input"
                elif isinstance(exc, OSError):
                    self.failure = "gateway_disconnected"
                else:
                    self.failure = "gateway_ipc_error"
                self.stopped.set()
                self._clear_input()
            # Unblock Runner even while Battle is waiting for INIT, RESET or a tic.
            self.stop_battle()


def run_web(path: Path, gateway_path: Path, match_id: str, io: GameIO, *,
            timeout: float, startup_timeout: float, telemetry: Path | None) -> str:
    outcome = {"backend": "web", "reason": "battle_connection_error"}
    connection = None
    agent = None
    worker = None
    try:
        connection = connect(path, timeout)
        outcome["reason"] = "gateway_unavailable"
        with connect_gateway(gateway_path, startup_timeout) as gateway:
            agent = WebHumanAgent(gateway, connection.close)
            requirements = AgentRequirements(agent_profile_id="web-human", agent_profile_version="1.0.0",
                                              required_io=io)
            runner = AgentRunner(connection, match_id, requirements, agent)
            worker = threading.Thread(target=agent.exchange, name="gateway-ipc")
            worker.start()
            try:
                outcome["reason"] = runner.run()
            except (OSError, ProtocolError, ValidationError) as exc:
                outcome.update(reason="battle_session_error", error=type(exc).__name__)
            finally:
                agent.close()
                worker.join()
    except OSError as exc:
        outcome["error"] = type(exc).__name__
    finally:
        if connection is not None:
            connection.close()
        if agent is not None:
            if agent.failure:
                outcome["reason"] = agent.failure
            outcome.update(actions=agent.actions, nonzero_actions=agent.nonzero_actions,
                           expired_actions=agent.expired_actions, frames_sent=agent.frames_sent,
                           frames_dropped=agent.frames_dropped, ipc_thread_alive=worker.is_alive() if worker else False)
            if agent.timing is not None:
                outcome["timing"] = list(agent.timing)
        if telemetry is not None:
            atomic_json(telemetry, outcome)
    return outcome["reason"]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--socket", type=Path, required=True)
    parser.add_argument("--gateway-socket", type=Path, required=True)
    parser.add_argument("--match-id", required=True)
    parser.add_argument("--profile", required=True)
    parser.add_argument("--profile-version", required=True)
    parser.add_argument("--slot", type=int, choices=(1,), required=True)
    parser.add_argument("--timeout", type=float, required=True)
    parser.add_argument("--gateway-timeout", type=float, required=True)
    parser.add_argument("--telemetry", type=Path)
    parser.add_argument("--parent-pid", type=int, required=True)
    args = parser.parse_args()
    set_parent_death_signal(args.parent_pid)
    io = STANDARD_PROFILES.resolve(args.profile, args.profile_version).io_for(args.slot)
    reason = run_web(args.socket, args.gateway_socket, args.match_id, io, timeout=args.timeout,
                     startup_timeout=args.gateway_timeout, telemetry=args.telemetry)
    raise SystemExit(0 if reason in ("time_limit", "frag_limit", "episode_end") else 1)


if __name__ == "__main__":
    main()

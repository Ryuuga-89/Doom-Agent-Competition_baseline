"""公開I/Oの接続状態。Match ControllerやEngineの進行は含まない。"""

from functools import wraps
import time

from vizdoom_battle.game_io import ActionResult, PublicObservation, validate_action
from vizdoom_battle.profiles import AgentRequirements, GameProfile, require_compatible
from vizdoom_battle.protocol import (
    Message, MessageType as Kind, ProtocolError, decode_control, encode_control,
    encode_observation, match_key, validate_wire_io,
)
from vizdoom_battle.transport import Connection


def terminal_on_error(method):
    @wraps(method)
    def guarded(self, *args, **kwargs):
        try:
            return method(self, *args, **kwargs)
        except Exception:
            self.fail()
            raise
    return guarded


class Session:
    def __init__(self, connection: Connection, match_id: str):
        if not match_id or len(match_id.encode()) > 256:
            connection.close()
            raise ValueError("match_id must contain 1..256 UTF-8 bytes")
        self.connection = connection
        self.match_id = match_id
        self.key = match_key(match_id)
        self.step = 0
        self.state = "NEW"

    def close(self) -> None:
        self.state = "CLOSED"
        self.connection.close()

    def fail(self) -> None:
        if self.state != "CLOSED":
            try:
                self.send(Kind.ERROR, {"code": "SESSION_FAILED"})
            except (OSError, ValueError, TimeoutError):
                pass
            finally:
                self.close()

    def require_state(self, expected: set[str]) -> None:
        if self.state not in expected:
            raise ProtocolError("invalid session state")

    def send(self, kind: Kind, value: object) -> None:
        self.connection.send(Message(kind, self.key, self.step, encode_control(value)))

    def receive(self, kind: Kind, *, timeout: float | None = None) -> object:
        message = self.connection.receive() if timeout is None else self.connection.receive(timeout=timeout)
        if message.match != self.key or message.step != self.step:
            raise ProtocolError("match/step mismatch")
        if message.kind == Kind.ERROR:
            raise ProtocolError("peer reported error")
        if message.kind != kind:
            raise ProtocolError("unexpected message type")
        return decode_control(message.payload)


class ServerSession(Session):
    def __init__(self, connection: Connection, match_id: str, profile: GameProfile, slot: int,
                 *, action_timeout: float | None = None):
        super().__init__(connection, match_id)
        self.action_timeout = action_timeout
        self.action_wait_seconds: list[float] = []
        try:
            self.io = profile.io_for(slot)
            validate_wire_io(self.io)
        except Exception:
            self.close()
            raise
        self.profile = profile
        self.slot = slot
        self.last_tic = None

    @terminal_on_error
    def initialize(self) -> AgentRequirements:
        self.require_state({"NEW"})
        self.send(Kind.INIT, {"match_id": self.match_id, "slot": self.slot,
                              "profile_id": self.profile.id, "profile_version": self.profile.version,
                              "io": self.io.model_dump(mode="json"), "fingerprint": self.io.fingerprint})
        requirements = AgentRequirements.model_validate(self.receive(Kind.INIT))
        require_compatible(self.profile, self.slot, requirements)
        self.state = "READY"
        return requirements

    @terminal_on_error
    def reset(self) -> None:
        self.require_state({"READY"})
        self.send(Kind.RESET, {})
        if self.receive(Kind.RESET) != {}:
            raise ProtocolError("invalid RESET acknowledgment")
        self.state = "ACTIVE"

    @terminal_on_error
    def exchange(self, observation: PublicObservation) -> ActionResult:
        self.require_state({"ACTIVE"})
        if self.last_tic is not None and observation.tic != self.last_tic + self.io.decision_interval:
            raise ProtocolError("observation tic sequence mismatch")
        self.connection.send(Message(Kind.OBSERVATION, self.key, self.step,
                                     encode_observation(self.io, observation)))
        if self.action_timeout is None:
            value = self.receive(Kind.ACTION)
        else:
            started = time.monotonic()
            value = self.receive(Kind.ACTION, timeout=self.action_timeout)
            self.action_wait_seconds.append(time.monotonic() - started)
        result = validate_action(self.io.action, value)
        self.last_tic = observation.tic
        self.step += 1
        return result

    @terminal_on_error
    def finish(self, reason: str = "completed") -> None:
        self.require_state({"READY", "ACTIVE"})
        self.send(Kind.MATCH_END, {"reason": reason})
        self.close()

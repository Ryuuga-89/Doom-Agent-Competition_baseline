"""公開I/Oの接続状態。Match ControllerやEngineの進行は含まない。"""

from contextlib import contextmanager
from functools import wraps
import time

from pydantic import ValidationError

from vizdoom_battle.game_io import ActionResult, PublicObservation, SafeAction, validate_action
from vizdoom_battle.profiles import COMPETITION_AI_VS_AI, AgentRequirements, GameProfile, require_compatible
from vizdoom_battle.protocol import (
    Message, MessageType as Kind, ProtocolError, decode_control, encode_control,
    encode_observation, match_key, validate_wire_io,
)
from vizdoom_battle.transport import Connection, TransportError

ACTION_TIMEOUT = "action_timeout"
OBSERVATION_SKIPPED = "observation_skipped"
COMPETITION_HANDSHAKE_SECONDS = 10.0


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
        self.check_header(message.kind, message.match, message.step, kind, self.step)
        return decode_control(message.payload)

    def check_header(self, kind: Kind, match: bytes, step: int, expected_kind: Kind, expected_step: int) -> None:
        if match != self.key or step != expected_step:
            raise ProtocolError("match/step mismatch")
        if kind == Kind.ERROR:
            raise ProtocolError("peer reported error")
        if kind != expected_kind:
            raise ProtocolError("unexpected message type")


class ServerSession(Session):
    def __init__(self, connection: Connection, match_id: str, profile: GameProfile, slot: int,
                 *, action_timeout: float | None = None, preparation_deadline: float | None = None):
        super().__init__(connection, match_id)
        self.action_timeout = action_timeout
        self.competition = (profile.id, profile.version) == (
            COMPETITION_AI_VS_AI.id, COMPETITION_AI_VS_AI.version)
        self.continue_on_timeout = action_timeout is not None and self.competition
        self.preparation_deadline = preparation_deadline
        self.action_wait_seconds: list[float] = []
        self.action_timeouts = 0
        self.observations_skipped = 0
        self.pending_action = False
        self.peer_failure = None
        try:
            self.io = profile.io_for(slot)
            validate_wire_io(self.io)
        except Exception:
            self.close()
            raise
        self.profile = profile
        self.slot = slot
        self.last_tic = None
        self.noop = SafeAction((0,) * len(self.io.action.buttons), 0., 0)

    @contextmanager
    def _reading_peer(self):
        try:
            yield
        except (ProtocolError, ValidationError):
            if self.peer_failure is None:
                self.peer_failure = "participant_protocol_error"
            raise
        except (TransportError, ConnectionResetError):
            self.peer_failure = "participant_disconnected"
            raise

    def check_header(self, kind, match, step, expected_kind, expected_step):
        if kind == Kind.ERROR and match == self.key and step == expected_step:
            self.peer_failure = "participant_reported_error"
        super().check_header(kind, match, step, expected_kind, expected_step)

    def _receive_handshake(self, kind):
        if not self.competition:
            return self.receive(kind)
        response_deadline = time.monotonic() + COMPETITION_HANDSHAKE_SECONDS
        limit = response_deadline
        if self.preparation_deadline is not None:
            limit = min(limit, self.preparation_deadline)
        try:
            message = self.connection.receive_until(limit)
        except TimeoutError:
            if self.preparation_deadline is None or response_deadline < self.preparation_deadline:
                self.peer_failure = 'prepare_timeout'
            self.close()
            raise
        self.check_header(message.kind, message.match, message.step, kind, self.step)
        return decode_control(message.payload)

    def _send_handshake(self, kind, payload):
        if self.preparation_deadline is None:
            self.send(kind, payload)
        else:
            self.connection.send(Message(kind, self.key, self.step, encode_control(payload)),
                                 deadline=self.preparation_deadline)

    @terminal_on_error
    def initialize(self) -> AgentRequirements:
        self.require_state({"NEW"})
        self._send_handshake(Kind.INIT, {"match_id": self.match_id, "slot": self.slot,
                              "profile_id": self.profile.id, "profile_version": self.profile.version,
                              "io": self.io.model_dump(mode="json"), "fingerprint": self.io.fingerprint})
        with self._reading_peer():
            requirements = AgentRequirements.model_validate(self._receive_handshake(Kind.INIT))
            try:
                require_compatible(self.profile, self.slot, requirements)
            except ValueError:
                self.peer_failure = "participant_protocol_error"
                raise
        self.state = "READY"
        return requirements

    @terminal_on_error
    def reset(self) -> None:
        self.require_state({"READY"})
        self._send_handshake(Kind.RESET, {})
        with self._reading_peer():
            if self._receive_handshake(Kind.RESET) != {}:
                raise ProtocolError("invalid RESET acknowledgment")
        self.state = "ACTIVE"

    def _check_action_header(self, kind: Kind, match: bytes, step: int) -> None:
        self.check_header(kind, match, step, Kind.ACTION, self.step - int(self.pending_action))

    def _discard_expired_action(self) -> None:
        if self.pending_action:
            message = self.connection.poll(check_header=self._check_action_header)
            if message is not None:
                decode_control(message.payload)
                self.pending_action = False

    @terminal_on_error
    def exchange(self, observation: PublicObservation) -> ActionResult:
        self.require_state({"ACTIVE"})
        if self.last_tic is not None and observation.tic != self.last_tic + self.io.decision_interval:
            raise ProtocolError("observation tic sequence mismatch")
        self.last_tic = observation.tic
        with self._reading_peer():
            self._discard_expired_action()
        if self.pending_action:
            self.observations_skipped += 1
            return ActionResult(self.noop, False, OBSERVATION_SKIPPED)

        message = Message(Kind.OBSERVATION, self.key, self.step, encode_observation(self.io, observation))
        try:
            self.connection.send(message)
        except (BrokenPipeError, ConnectionResetError):
            self.peer_failure = "participant_disconnected"
            raise
        with self._reading_peer():
            return self._receive_action()

    def _receive_action(self):
        if self.action_timeout is None:
            value = self.receive(Kind.ACTION)
        else:
            started = time.monotonic()
            if self.continue_on_timeout:
                try:
                    message = self.connection.receive_until(started + self.action_timeout,
                                                            check_header=self._check_action_header)
                except TimeoutError:
                    self.step += 1
                    self.pending_action = True
                    self.action_timeouts += 1
                    self.action_wait_seconds.append(time.monotonic() - started)
                    return ActionResult(self.noop, False, ACTION_TIMEOUT)
                value = decode_control(message.payload)
            else:
                value = self.receive(Kind.ACTION, timeout=self.action_timeout)
            self.action_wait_seconds.append(time.monotonic() - started)
        result = validate_action(self.io.action, value)
        self.step += 1
        return result

    @terminal_on_error
    def finish(self, reason: str = "completed") -> None:
        self.require_state({"READY", "ACTIVE"})
        self._discard_expired_action()
        self.send(Kind.MATCH_END, {"reason": reason})
        self.close()

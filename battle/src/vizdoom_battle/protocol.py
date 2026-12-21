"""Socket非依存の公開wire codec。整数はnetwork byte order。"""

from dataclasses import dataclass
from enum import IntEnum
from hashlib import sha256
import json
import math
import struct

from vizdoom_battle.game_io import PublicObservation, validate_observation
from vizdoom_battle.profiles import GameIO

VERSION = 1
MAX_PAYLOAD = 4 * 1024 * 1024
MAX_CONTROL = 64 * 1024
HEADER = struct.Struct("!4sHH16sQI")
MAGIC = b"VZBP"


class ProtocolError(ValueError):
    """接続を終了すべきwire/sequence違反。"""


class MessageType(IntEnum):
    INIT = 1
    RESET = 2
    OBSERVATION = 3
    ACTION = 4
    MATCH_END = 5
    ERROR = 6


@dataclass(frozen=True)
class Message:
    kind: MessageType
    match: bytes
    step: int
    payload: bytes


def match_key(match_id: str) -> bytes:
    return sha256(match_id.encode("utf-8")).digest()[:16]


def payload_limit(kind: MessageType) -> int:
    return MAX_PAYLOAD if kind == MessageType.OBSERVATION else MAX_CONTROL


def encode_header(message: Message) -> bytes:
    if not isinstance(message.kind, MessageType):
        raise ProtocolError("unknown message type")
    if len(message.payload) > payload_limit(message.kind):
        raise ProtocolError("payload too large")
    try:
        if len(message.match) != 16:
            raise ValueError("invalid match key")
        return HEADER.pack(MAGIC, VERSION, message.kind, message.match, message.step, len(message.payload))
    except (ValueError, struct.error) as exc:
        raise ProtocolError("invalid header fields") from exc


def decode_header(data: bytes) -> tuple[MessageType, bytes, int, int]:
    if len(data) != HEADER.size:
        raise ProtocolError("incorrect header length")
    magic, version, kind, match, step, size = HEADER.unpack(data)
    if magic != MAGIC or version != VERSION:
        raise ProtocolError("unsupported protocol magic/version")
    try:
        kind = MessageType(kind)
    except ValueError as exc:
        raise ProtocolError("unknown message type") from exc
    if size > payload_limit(kind):
        raise ProtocolError("payload too large")
    return kind, match, step, size


def encode_control(value: object) -> bytes:
    try:
        data = json.dumps(value, allow_nan=False, separators=(",", ":")).encode("utf-8")
    except (ValueError, TypeError, RecursionError) as exc:
        raise ProtocolError("invalid control data") from exc
    if len(data) > MAX_CONTROL:
        raise ProtocolError("control too large")
    decode_control(data)
    return data


def decode_control(data: bytes) -> object:
    def reject_constant(_):
        raise ValueError("nonfinite")

    def finite_float(value):
        parsed = float(value)
        if not math.isfinite(parsed):
            raise ValueError("nonfinite")
        return parsed

    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate key")
            result[key] = value
        return result

    try:
        if len(data) > MAX_CONTROL:
            raise ValueError("control too large")
        # JSON parserへ渡す前に深さを制限する。文字列内の括弧は数えない。
        depth = 0
        quoted = escaped = False
        for byte in data:
            if quoted:
                if escaped:
                    escaped = False
                elif byte == 92:
                    escaped = True
                elif byte == 34:
                    quoted = False
            elif byte == 34:
                quoted = True
            elif byte in (91, 123):
                depth += 1
                if depth > 32:
                    raise ValueError("control nesting too deep")
            elif byte in (93, 125):
                depth -= 1
        return json.loads(data, object_pairs_hook=unique,
                          parse_float=finite_float,
                          parse_constant=reject_constant)
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise ProtocolError("invalid control JSON") from exc


def observation_size(io: GameIO) -> int:
    return 8 + sum(1 if f.dtype == "bool" else 8 for f in io.observation.measurements) + (
        3 * io.observation.image.width * io.observation.image.height)


def validate_wire_io(io: GameIO) -> None:
    if observation_size(io) > MAX_PAYLOAD:
        raise ProtocolError("Game I/O exceeds wire payload limit")
    for field in io.observation.measurements:
        if field.dtype == "int" and not -(2**63) <= field.minimum <= field.maximum < 2**63:
            raise ProtocolError("Game I/O scalar range exceeds int64")


def encode_observation(io: GameIO, observation: PublicObservation) -> bytes:
    observation = validate_observation(io, observation.to_payload())
    values = dict(observation.measurements)
    try:
        scalars = b"".join(struct.pack("!B" if f.dtype == "bool" else "!q", values[f.name])
                           for f in io.observation.measurements)
        data = struct.pack("!Q", observation.tic) + scalars + observation.image
    except struct.error as exc:
        raise ProtocolError("observation integer outside wire range") from exc
    if len(data) > MAX_PAYLOAD:
        raise ProtocolError("observation too large")
    return data


def decode_observation(io: GameIO, data: bytes) -> PublicObservation:
    if len(data) != observation_size(io):
        raise ProtocolError("observation length differs from Game I/O")
    tic, = struct.unpack_from("!Q", data)
    offset = 8
    measurements = {}
    for field in io.observation.measurements:
        value, = struct.unpack_from("!B" if field.dtype == "bool" else "!q", data, offset)
        offset += 1 if field.dtype == "bool" else 8
        if field.dtype == "bool":
            if value not in (0, 1):
                raise ProtocolError("invalid boolean")
            value = bool(value)
        measurements[field.name] = value
    try:
        return validate_observation(io, {"tic": tic, "image": data[offset:], "measurements": measurements})
    except ValueError as exc:
        raise ProtocolError("invalid public observation") from exc

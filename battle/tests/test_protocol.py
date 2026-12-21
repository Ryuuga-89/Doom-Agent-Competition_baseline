"""公開wire形式・長さ境界・Profile由来codecの互換性。"""

import struct
from hashlib import sha256
import pytest

from vizdoom_battle.game_io import PublicObservation
from vizdoom_battle.profiles import AI_VS_AI, HUMAN_VS_AI
from vizdoom_battle.protocol import (
    HEADER, MAGIC, MAX_CONTROL, MAX_PAYLOAD, VERSION, Message, MessageType as Kind,
    ProtocolError, decode_control, decode_header, decode_observation, encode_control,
    encode_header, encode_observation, match_key, observation_size,
)


def observation(io, tic=0, marker=42):
    return PublicObservation(tic, bytes([marker]) * (3 * io.observation.image.width * io.observation.image.height),
                             tuple((f.name, False if f.dtype == "bool" else max(f.minimum, 0))
                                   for f in io.observation.measurements))


def test_header_golden_compatibility():
    message = Message(Kind.ACTION, bytes(range(16)), 0x0102030405060708, b"{}")
    wire = encode_header(message)
    assert HEADER.size == 36
    assert wire.hex() == "565a425000010004000102030405060708090a0b0c0d0e0f010203040506070800000002"
    assert decode_header(wire) == (Kind.ACTION, message.match, message.step, 2)
    assert VERSION == 1
    assert match_key("match-1") == sha256(b"match-1").digest()[:16]


@pytest.mark.parametrize("profile,slot", [(AI_VS_AI, 0), (AI_VS_AI, 1), (HUMAN_VS_AI, 0), (HUMAN_VS_AI, 1)])
def test_all_24_measurements_and_rgb_roundtrip(profile, slot):
    io = profile.io_for(slot)
    source = observation(io, tic=35)
    values = dict(source.measurements)
    values.update(health=-999900, ammo=-1, selected_weapon=-1, user2=-(2**31), dead=True,
                  attack_ready=1, player_count=2)
    for i in range(8):
        values[f"weapon{i}"] = 2**31 - 1 - i
        values[f"ammo{i}"] = i * 100
    source = PublicObservation(source.tic, source.image, tuple(values.items()))
    encoded = encode_observation(io, source)
    assert len(encoded) == observation_size(io) == 8 + 23 * 8 + 1 + len(source.image)
    assert encoded[-len(source.image):] == source.image
    assert decode_observation(io, encoded) == source
    assert len(source.measurements) == 24
    for malformed in (encoded + b"x", encoded[:-1]):
        with pytest.raises(ProtocolError):
            decode_observation(io, malformed)


@pytest.mark.parametrize("magic,version,kind,size", [
    (b"BAD!", 1, 1, 0), (MAGIC, 0, 1, 0), (MAGIC, 2, 1, 0),
    (MAGIC, 1, 99, 0), (MAGIC, 1, 3, MAX_PAYLOAD + 1),
    (MAGIC, 1, 4, MAX_CONTROL + 1), (MAGIC, 1, 1, 2**32 - 1),
])
def test_invalid_headers(magic, version, kind, size):
    with pytest.raises(ProtocolError):
        decode_header(HEADER.pack(magic, version, kind, bytes(16), 0, size))


@pytest.mark.parametrize("payload", [b"", b"[]x", b"\xff", b'{"a":1,"a":2}', b'{"a":NaN}',
                                    b'{"a":Infinity}', b"[" * 2000 + b"]" * 2000,
                                    b"0" * (MAX_CONTROL + 1)])
def test_bad_json(payload):
    with pytest.raises(ProtocolError):
        decode_control(payload)


def test_control_roundtrip():
    value = {"buttons": [0] * 7, "turn_delta": -15., "weapon": 7}
    assert decode_control(encode_control(value)) == value
    with pytest.raises(ProtocolError):
        encode_control({"bad": float("nan")})
    with pytest.raises(ProtocolError):
        encode_control("x" * MAX_CONTROL)


def test_binary_boolean_and_ranges_rejected():
    io = AI_VS_AI.io_for(0)
    data = bytearray(encode_observation(io, observation(io)))
    data[8 + 3 * 8] = 2
    with pytest.raises(ProtocolError):
        decode_observation(io, data)
    data[8 + 3 * 8] = 0
    struct.pack_into("!q", data, 8, 201)
    with pytest.raises(ProtocolError):
        decode_observation(io, data)


def test_outbound_limits():
    with pytest.raises(ProtocolError):
        encode_header(Message(Kind.ACTION, bytes(16), 0, b"x" * (MAX_CONTROL + 1)))
    for key, step in [(b"short", 0), (bytes(16), -1), (bytes(16), 2**64)]:
        with pytest.raises(ProtocolError):
            encode_header(Message(Kind.INIT, key, step, b"{}"))


def test_control_depth_and_string_escapes():
    value = {"text": '["escaped\\\"brackets"]' * 100}
    assert decode_control(encode_control(value)) == value
    with pytest.raises(ProtocolError):
        decode_control(b'{"number":1e400}')
    nested = 0
    for _ in range(33):
        nested = [nested]
    with pytest.raises(ProtocolError):
        encode_control(nested)


def test_profile_scalar_must_fit_wire():
    from vizdoom_battle.protocol import validate_wire_io
    io = AI_VS_AI.io_for(0).model_dump(mode="json")
    io["observation"]["measurements"][0]["minimum"] = -(2**64)
    from vizdoom_battle.profiles import GameIO
    with pytest.raises(ProtocolError, match="int64"):
        validate_wire_io(GameIO.model_validate(io))

"""不正ActionのNo-op化と、内部状態から公開観測への漏洩防止。"""

import math

import pytest
from jsonschema import Draft202012Validator

from vizdoom_battle.game_io import (
    PUBLIC_VARIABLES, RefereeFrame, action_json_schema, project_observation, validate_action,
    validate_observation,
)
from vizdoom_battle.profiles import AI_VS_AI


IO = AI_VS_AI.io_for(0)


def action_payload() -> dict:
    return {"buttons": [1, 0, 0, 0, 1, 1, 0], "turn_delta": -15., "weapon": 7}


def test_allowed_simultaneous_actions() -> None:
    result = validate_action(IO.action, action_payload())
    assert result.accepted
    assert result.action.to_payload() == action_payload()
    for turn in (-15, 0, 15):
        payload = action_payload()
        payload["turn_delta"] = turn
        assert validate_action(IO.action, payload).accepted


def test_published_action_schema_matches_constraints() -> None:
    schema = action_json_schema(IO.action)
    Draft202012Validator.check_schema(schema)
    validator = Draft202012Validator(schema)
    assert validator.is_valid(action_payload())
    for payload in ({**action_payload(), "buttons": [1, 1, 0, 0, 0, 0, 0]},
                    {**action_payload(), "buttons": [0] * 6},
                    {**action_payload(), "turn_delta": 16},
                    {**action_payload(), "weapon": 8},
                    {**action_payload(), "extra": 1}):
        assert not validator.is_valid(payload)


@pytest.mark.parametrize("payload", [
    None, [], "action", {}, {"buttons": [0] * 7},
    {**action_payload(), "buttons": [0] * 6},
    {**action_payload(), "buttons": [0] * 8},
    {**action_payload(), "buttons": [True] + [0] * 6},
    {**action_payload(), "buttons": [1.] + [0] * 6},
    {**action_payload(), "buttons": ["1"] + [0] * 6},
    {**action_payload(), "buttons": [2] + [0] * 6},
    {**action_payload(), "buttons": [math.nan] + [0] * 6},
    {**action_payload(), "buttons": [1, 1, 0, 0, 0, 0, 0]},
    {**action_payload(), "buttons": [0, 0, 1, 1, 0, 0, 0]},
    *[{**action_payload(), "turn_delta": value} for value in (16., -16., math.nan, math.inf, -math.inf, True, "0")],
    *[{**action_payload(), "weapon": value} for value in (-1, 8, True, 1.5, "1", math.inf)],
    {**action_payload(), "teleport": True},
    {**action_payload(), "turn_delta": None},
])
def test_invalid_action_becomes_complete_noop(payload: object) -> None:
    result = validate_action(IO.action, payload)
    assert not result.accepted
    assert result.reason
    assert result.action.to_payload() == {"buttons": [0] * 7, "turn_delta": 0., "weapon": 0}


def referee_frame() -> RefereeFrame:
    return RefereeFrame(
        tic=4, image=b"\x80" * (3 * 160 * 120),
        variables={"HEALTH": 100., "ARMOR": 0., "SELECTED_WEAPON_AMMO": 50., "DEAD": 0.,
                   "SELECTED_WEAPON": 2., "USER2": 12., "ATTACK_READY": 1., "PLAYER_COUNT": 2.,
                   **{f"WEAPON{i}": float(i) for i in range(8)},
                   **{f"AMMO{i}": float(100 * i) for i in range(8)},
                   "POSITION_X": 999., "ENEMY_POSITION_X": 42., "LABELS": object()},
        privileged={"position": (1, 2, 3), "enemy": object(), "depth": b"secret", "labels": object()},
    )


def test_referee_does_not_leak_or_alias() -> None:
    frame = referee_frame()
    public = project_observation(IO, frame)
    payload = public.to_payload()
    assert set(payload) == {"tic", "image", "measurements"}
    assert payload["measurements"] == {
        "health": 100, "armor": 0, "ammo": 50, "dead": False, "selected_weapon": 2,
        "user2": 12, "attack_ready": 1, "player_count": 2,
        **{f"weapon{i}": i for i in range(8)}, **{f"ammo{i}": 100 * i for i in range(8)},
    }
    assert len(public.image) == 3 * 160 * 120
    frame.variables["HEALTH"] = 1
    payload["measurements"]["health"] = 2
    assert dict(public.measurements)["health"] == 100
    assert validate_observation(IO, public.to_payload()) == public


def test_engine_initial_death_and_missing_weapon_sentinels() -> None:
    frame = referee_frame()
    frame.variables.update(HEALTH=-999900., SELECTED_WEAPON_AMMO=-1., SELECTED_WEAPON=-1., DEAD=1.)
    public = project_observation(IO, frame)
    values = dict(public.measurements)
    assert (values["health"], values["ammo"], values["selected_weapon"], values["dead"]) == (
        -999900, -1, -1, True,
    )


def test_all_sf23_source_variables_are_public_without_server_transform() -> None:
    # SF v2.1.1 DoomAdditionalInput._parse_infoが使用する7 + 8 + 8個の元変数。
    required = {"SELECTED_WEAPON", "SELECTED_WEAPON_AMMO", "HEALTH", "ARMOR", "USER2",
                "ATTACK_READY", "PLAYER_COUNT", *(f"WEAPON{i}" for i in range(8)),
                *(f"AMMO{i}" for i in range(8))}
    assert len(required) == 23
    assert set(PUBLIC_VARIABLES.values()) == required | {"DEAD"}
    frame = referee_frame()
    public = dict(project_observation(IO, frame).measurements)
    # 全て明示的に存在し、SF側のinfo.get()既定値に依存しない。
    restored = {engine_name: public[name] for name, engine_name in PUBLIC_VARIABLES.items()}
    assert required <= restored.keys()
    assert all(restored[name] == frame.variables[name] for name in required)
    # 75超の弾薬、複数武器、負のUSER2等もSFの正規化・clampをサーバーで行わない。
    assert public["ammo7"] == 700
    assert public["weapon7"] == 7
    frame.variables["USER2"] = -100.
    assert dict(project_observation(IO, frame).measurements)["user2"] == -100


@pytest.mark.parametrize("name,value", [
    ("selected_weapon", -2), ("selected_weapon", 10), ("user2", -(2**31) - 1),
    ("user2", 2**31), ("attack_ready", -1), ("attack_ready", 2),
    ("player_count", 0), ("player_count", 17), ("weapon0", -1), ("ammo7", -1),
    ("ammo0", 2**31), ("weapon7", True), ("attack_ready", True), ("player_count", 2.),
])
def test_new_public_measurement_ranges_and_types(name: str, value: object) -> None:
    payload = project_observation(IO, referee_frame()).to_payload()
    payload["measurements"][name] = value
    with pytest.raises(ValueError):
        validate_observation(IO, payload)


@pytest.mark.parametrize("key", ["position", "depth", "labels", "enemy", "POSITION_X",
                                 "user1", "user3", "weapon8", "ammo8", "player1_fragcount"])
def test_injected_observation_fields_rejected(key: str) -> None:
    payload = project_observation(IO, referee_frame()).to_payload()
    with pytest.raises(ValueError):
        validate_observation(IO, {**payload, key: 1})
    payload["measurements"][key] = 1
    with pytest.raises(ValueError):
        validate_observation(IO, payload)


@pytest.mark.parametrize("case", ["missing", "short-image", "string-image", "bool-tic", "float-tic",
                                  "negative-tic", "bool-health", "float-health", "bad-health", "int-dead"])
def test_malformed_observation(case: str) -> None:
    payload = project_observation(IO, referee_frame()).to_payload()
    if case == "missing": del payload["measurements"]["health"]
    elif case == "short-image": payload["image"] = b"x"
    elif case == "string-image": payload["image"] = "x" * (3 * 160 * 120)
    elif case == "bool-tic": payload["tic"] = True
    elif case == "float-tic": payload["tic"] = 1.0
    elif case == "negative-tic": payload["tic"] = -1
    elif case == "bool-health": payload["measurements"]["health"] = True
    elif case == "float-health": payload["measurements"]["health"] = 100.0
    elif case == "bad-health": payload["measurements"]["health"] = 1000
    elif case == "int-dead": payload["measurements"]["dead"] = 0
    with pytest.raises(ValueError):
        validate_observation(IO, payload)


@pytest.mark.parametrize("value", [math.nan, math.inf, "100", True, 0.5])
def test_bad_engine_variable_rejected(value: object) -> None:
    frame = referee_frame()
    frame.variables["HEALTH"] = value
    with pytest.raises(ValueError):
        project_observation(IO, frame)

"""Profile一意性、相手に依存しないAI契約、不正な設定・接続を検証。"""

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from vizdoom_battle.match_config import MatchConfig, resolve_match, validate_connection
from vizdoom_battle.profiles import (
    AI_VS_AI, COMPETITION_AI_VS_AI, HUMAN_VS_AI, STANDARD_PROFILES, AgentRequirements, GameProfile,
    ProfileRegistry, verify_scenario_assets,
)


def match_data(human: bool = False) -> dict:
    return {
        "match_id": "test-001", "seed": 42,
        "game_profile": {"id": "duel-human-vs-ai" if human else "duel-ai-vs-ai", "version": "1.0.0"},
        "participants": [
            {"slot": 0, "id": "agent-a", "kind": "ai", "image": "prepared/agent:1"},
            {"slot": 1, "id": "human" if human else "agent-b", "kind": "human" if human else "ai",
             "image": None if human else "prepared/agent:1"},
        ],
        "sandbox_policy": {"id": "default-cpu", "version": "1.0.0"},
    }


def parse_match(data: dict) -> MatchConfig:
    return MatchConfig.model_validate_json(json.dumps(data))


def test_same_agent_for_both_opponents() -> None:
    agent = AgentRequirements(agent_profile_id="example-adapter", agent_profile_version="1.0.0",
                              required_io=AI_VS_AI.io_for(0))
    first = validate_connection(parse_match(match_data()), 0, agent)
    second = validate_connection(parse_match(match_data(human=True)), 0, agent)
    assert first == second == AI_VS_AI.io_for(1)
    assert first.fingerprint == second.fingerprint
    for profile in (AI_VS_AI, HUMAN_VS_AI):
        assert profile.decision_interval == 1
        assert all(profile.io_for(slot).decision_interval == 1 for slot in (0, 1))
    assert HUMAN_VS_AI.io_for(1).ticrate == 35
    assert HUMAN_VS_AI.io_for(1).observation.image.width == 640
    assert first.observation.image.width == 160
    assert AI_VS_AI.pacing == "fast"
    assert HUMAN_VS_AI.pacing == "realtime"


def test_unique_immutable_resolution() -> None:
    for profile in (AI_VS_AI, HUMAN_VS_AI):
        assert GameProfile.model_validate_json(profile.model_dump_json()) == profile
    assert STANDARD_PROFILES.resolve("duel-ai-vs-ai", "1.0.0") == AI_VS_AI
    with pytest.raises(ValueError, match="duplicate"):
        ProfileRegistry((AI_VS_AI, HUMAN_VS_AI, AI_VS_AI))
    for name, version in (("missing", "1.0.0"), (AI_VS_AI.id, "2.0.0"), (AI_VS_AI.id, "latest")):
        with pytest.raises(ValueError, match="unknown"):
            STANDARD_PROFILES.resolve(name, version)
    with pytest.raises(ValidationError):
        AI_VS_AI.pacing = "realtime"
    with pytest.raises(ValidationError):
        AI_VS_AI.players[0].rendering.image.width = 640


@pytest.mark.parametrize("field,value", [
    ("decision_interval", 0), ("decision_interval", True), ("decision_interval", 1.5),
    ("decision_interval", "4"), ("decision_interval", 100_000),
    ("version", "latest"), ("schema_version", True), ("schema_version", 1.0),
    ("schema_version", 2), ("pacing", "turbo"), ("seed", 0), ("game_io", "other"),
    ("agent_adapter", {"resize": [128, 72]}),
])
def test_invalid_profile_fields(field: str, value: object) -> None:
    data = AI_VS_AI.model_dump(mode="json")
    data[field] = value
    with pytest.raises(ValidationError):
        GameProfile.model_validate_json(json.dumps(data))


@pytest.mark.parametrize("ticks", [1, 4200, 8400, 2**30 - 1])
def test_supported_episode_timeout(ticks: int) -> None:
    data = AI_VS_AI.model_dump(mode="json")
    data["rules"]["episode_timeout"] = ticks
    profile = GameProfile.model_validate_json(json.dumps(data))
    assert profile.rules.episode_timeout == ticks
    assert profile.io_for(0).fingerprint == AI_VS_AI.io_for(0).fingerprint
    assert COMPETITION_AI_VS_AI.rules.episode_timeout == 4200
    assert AI_VS_AI.rules.episode_timeout == 8400


@pytest.mark.parametrize("ticks", [2**30, 2**32 - 1])
def test_rejects_episode_timeout_outside_safe_clock_range(ticks: int) -> None:
    data = AI_VS_AI.model_dump(mode="json")
    data["rules"]["episode_timeout"] = ticks
    with pytest.raises(ValidationError, match=r"rules\.episode_timeout\n.*1073741823"):
        GameProfile.model_validate_json(json.dumps(data))


@pytest.mark.parametrize("case", ["position", "depth", "labels", "duplicate", "bad-resolution",
                                  "float-resolution", "bool-slot", "duplicate-slot", "range",
                                  "nan", "no-noop", "opposites", "unknown-button", "duplicate-button"])
def test_invalid_nested_profile(case: str) -> None:
    data = AI_VS_AI.model_dump(mode="json")
    if case in ("position", "depth", "labels"):
        data["players"][0]["measurements"][0]["name"] = case
    elif case == "duplicate":
        data["players"][0]["measurements"].append(data["players"][0]["measurements"][0])
    elif case == "bad-resolution":
        data["players"][0]["rendering"]["image"]["height"] = 480
    elif case == "float-resolution":
        data["players"][0]["rendering"]["image"]["width"] = 160.0
    elif case == "bool-slot":
        data["players"][0]["slot"] = False
    elif case == "duplicate-slot":
        data["players"][1]["slot"] = 0
    elif case == "range":
        data["players"][0]["measurements"][0]["minimum"] = 1000
    elif case == "nan":
        data["action"]["turn_delta"]["maximum"] = float("nan")
    elif case == "no-noop":
        data["action"]["turn_delta"] = {"minimum": 1., "maximum": 15.}
    elif case == "opposites":
        data["action"]["exclusive_groups"] = []
    elif case == "unknown-button":
        data["action"]["buttons"].append("teleport")
    elif case == "duplicate-button":
        data["action"]["buttons"].append("attack")
    with pytest.raises(ValidationError):
        GameProfile.model_validate_json(json.dumps(data))


@pytest.mark.parametrize("case", ["negative-seed", "large-seed", "bool-seed", "unknown-key",
                                  "io-override", "bad-slots", "wrong-kind", "same-id",
                                  "missing-image", "human-image", "path-traversal", "absolute-path",
                                  "unknown-version", "unknown-profile"])
def test_invalid_match(case: str) -> None:
    data = match_data()
    if case == "negative-seed": data["seed"] = -1
    elif case == "large-seed": data["seed"] = 2**32
    elif case == "bool-seed": data["seed"] = True
    elif case == "unknown-key": data["pacing"] = "realtime"
    elif case == "io-override": data["game_io"] = "other"
    elif case == "bad-slots": data["participants"][1]["slot"] = 0
    elif case == "wrong-kind":
        data["participants"][1].update(kind="human", image=None)
    elif case == "same-id": data["participants"][1]["id"] = "agent-a"
    elif case == "missing-image": data["participants"][0]["image"] = None
    elif case == "human-image":
        data = match_data(human=True)
        data["participants"][1]["image"] = "prepared/invalid:1"
    elif case == "path-traversal": data["recording"] = {"directory": "../escape"}
    elif case == "absolute-path": data["recording"] = {"directory": "/tmp/escape"}
    elif case == "unknown-version": data["game_profile"]["version"] = "9.0.0"
    elif case == "unknown-profile": data["game_profile"]["id"] = "missing"
    with pytest.raises(ValueError):
        resolve_match(parse_match(data))


@pytest.mark.parametrize("field", ["observation", "action", "decision_interval"])
def test_incompatible_agent(field: str) -> None:
    data = {"agent_profile_id": "different-adapter", "agent_profile_version": "1.0.0",
            "required_io": AI_VS_AI.io_for(0).model_dump(mode="json")}
    if field == "observation":
        data["required_io"][field]["image"].update(width=640, height=480)
    elif field == "action":
        data["required_io"][field]["buttons"].reverse()
    else:
        data["required_io"][field] = 4
    agent = AgentRequirements.model_validate_json(json.dumps(data))
    with pytest.raises(ValueError, match=field):
        validate_connection(parse_match(match_data()), 0, agent)


def test_scenario_asset_verification(tmp_path: Path) -> None:
    from hashlib import sha256
    data = AI_VS_AI.model_dump(mode="json")
    for name, content in (("config", b"config"), ("wad", b"wad")):
        (tmp_path / data["scenario"][name]).write_bytes(content)
        data["scenario"][name + "_sha256"] = sha256(content).hexdigest()
    profile = GameProfile.model_validate_json(json.dumps(data))
    verify_scenario_assets(profile, tmp_path)
    (tmp_path / "ssl2.wad").write_bytes(b"modified")
    with pytest.raises(ValueError, match="hash mismatch"):
        verify_scenario_assets(profile, tmp_path)

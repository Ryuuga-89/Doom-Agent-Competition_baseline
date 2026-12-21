"""公開I/Oの検証とRefereeからの明示的な投影。Agent Adapterは含まない。"""

from collections.abc import Mapping
from dataclasses import dataclass
from itertools import combinations
import math
from types import MappingProxyType
from typing import Annotated

from pydantic import Field, ValidationError

from vizdoom_battle.profiles import ActionSpec, GameIO, StrictModel


# 自分の状態と公開試合情報のみ。USER2はハッシュ固定ssl2のマップ変数。
# 任意のUSER変数、depth/labels/座標/敵情報は追加できない。
PUBLIC_VARIABLES = MappingProxyType({
    "health": "HEALTH", "armor": "ARMOR", "ammo": "SELECTED_WEAPON_AMMO", "dead": "DEAD",
    "selected_weapon": "SELECTED_WEAPON", "user2": "USER2",
    "attack_ready": "ATTACK_READY", "player_count": "PLAYER_COUNT",
    **{f"weapon{i}": f"WEAPON{i}" for i in range(8)},
    **{f"ammo{i}": f"AMMO{i}" for i in range(8)},
})


class ActionMessage(StrictModel):
    buttons: list[Annotated[int, Field(ge=0, le=1)]]
    turn_delta: float
    weapon: int


@dataclass(frozen=True)
class SafeAction:
    buttons: tuple[int, ...]
    turn_delta: float
    weapon: int

    def to_payload(self) -> dict:
        return {"buttons": list(self.buttons), "turn_delta": self.turn_delta, "weapon": self.weapon}


@dataclass(frozen=True)
class ActionResult:
    action: SafeAction
    accepted: bool
    reason: str | None = None


def validate_action(spec: ActionSpec, payload: object) -> ActionResult:
    """不正Actionは一部採用せず、全成分ゼロの安全なNo-opへ置き換える。"""
    noop = SafeAction((0,) * len(spec.buttons), 0., 0)
    try:
        action = ActionMessage.model_validate(payload)
        if len(action.buttons) != len(spec.buttons):
            raise ValueError("incorrect button array length")
        if not spec.turn_delta.minimum <= action.turn_delta <= spec.turn_delta.maximum:
            raise ValueError("turn_delta outside permitted range")
        if not spec.weapon_min <= action.weapon <= spec.weapon_max:
            raise ValueError("weapon outside permitted range")
        pressed = {button for button, value in zip(spec.buttons, action.buttons) if value}
        if any(len(pressed.intersection(group)) > 1 for group in spec.exclusive_groups):
            raise ValueError("mutually exclusive buttons pressed together")
        return ActionResult(SafeAction(tuple(action.buttons), action.turn_delta, action.weapon), True)
    except (ValidationError, ValueError, TypeError) as exc:
        # 入力値そのものや巨大なPydantic診断をプロトコル応答へ混ぜない。
        reason = "invalid action schema" if isinstance(exc, ValidationError) else str(exc)
        return ActionResult(noop, False, reason)


def action_json_schema(spec: ActionSpec) -> dict:
    """Profile固有の配列長・値域・同時押し制約を含むJSON Schema。"""
    schema = ActionMessage.model_json_schema()
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    properties = schema["properties"]
    properties["buttons"].update(minItems=len(spec.buttons), maxItems=len(spec.buttons))
    properties["turn_delta"].update(minimum=spec.turn_delta.minimum, maximum=spec.turn_delta.maximum)
    properties["weapon"].update(minimum=spec.weapon_min, maximum=spec.weapon_max)
    exclusions = []
    for group in spec.exclusive_groups:
        for first, second in combinations((spec.buttons.index(name) for name in group), 2):
            prefix = [{} for _ in range(max(first, second) + 1)]
            prefix[first] = {"const": 1}
            prefix[second] = {"const": 1}
            exclusions.append({"not": {"properties": {"buttons": {"prefixItems": prefix}}}})
    if exclusions:
        schema["allOf"] = exclusions
    return schema


@dataclass(frozen=True)
class RefereeFrame:
    """信頼された内部データ。公開送信用の型ではない。"""

    tic: int
    image: bytes
    variables: Mapping[str, object]
    privileged: Mapping[str, object]


@dataclass(frozen=True)
class PublicObservation:
    tic: int
    image: bytes
    measurements: tuple[tuple[str, int | bool], ...]

    def to_payload(self) -> dict:
        """新規の許可リストだけで構成された送信候補を返す。"""
        return {"tic": self.tic, "image": self.image, "measurements": dict(self.measurements)}


class ObservationMessage(StrictModel):
    tic: Annotated[int, Field(ge=0)]
    image: bytes
    measurements: dict[str, int | bool]


def validate_observation(io: GameIO, payload: object) -> PublicObservation:
    """値や特権情報を補完せず、不正Observationを拒否する。"""
    observation = ObservationMessage.model_validate(payload)
    spec = io.observation
    if len(observation.image) != 3 * spec.image.width * spec.image.height:
        raise ValueError("incorrect RGB8_CHW image byte length")
    if set(observation.measurements) != {field.name for field in spec.measurements}:
        raise ValueError("measurement keys differ from public allowlist")
    for field in spec.measurements:
        value = observation.measurements[field.name]
        expected_type = bool if field.dtype == "bool" else int
        if type(value) is not expected_type:
            raise ValueError(f"incorrect measurement type: {field.name}")
        if field.dtype == "int" and not field.minimum <= value <= field.maximum:
            raise ValueError(f"measurement outside permitted range: {field.name}")
    return PublicObservation(observation.tic, observation.image,
                             tuple((f.name, observation.measurements[f.name]) for f in spec.measurements))


def project_observation(io: GameIO, frame: RefereeFrame) -> PublicObservation:
    """Referee全体をシリアライズせず、公開許可項目だけを新規に組み立てる。"""
    measurements = {}
    for field in io.observation.measurements:
        value = frame.variables[PUBLIC_VARIABLES[field.name]]
        # ViZDoomのget_game_variableは整数値もfloatで返す。
        if type(value) not in (int, float, bool) or (type(value) is float and not math.isfinite(value)):
            raise ValueError(f"invalid engine variable: {field.name}")
        if field.dtype == "bool":
            if value not in (0, 1):
                raise ValueError("DEAD must be zero or one")
            measurements[field.name] = bool(value)
        else:
            if type(value) is bool or int(value) != value:
                raise ValueError(f"nonintegral engine variable: {field.name}")
            measurements[field.name] = int(value)
    return validate_observation(io, {"tic": frame.tic, "image": frame.image, "measurements": measurements})

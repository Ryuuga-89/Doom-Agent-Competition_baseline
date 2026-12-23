"""バージョン付きの不変Game Profileと、導出される公開I/O契約。"""

from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
from types import MappingProxyType
from typing import Annotated, Literal, Self, get_args, get_origin

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator, model_validator


Identifier = Annotated[str, Field(min_length=1, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._-]*$")]
Version = Annotated[str, Field(pattern=r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")]
PositiveInt = Annotated[int, Field(gt=0)]
Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
# ViZDoom's unsigned timeout adds one starting tic. Limit the resulting end
# tic to 2**30, leaving headroom in the engine's signed 32-bit clocks for
# startup tics and future-tic calculations (such as respawn deadlines).
MAX_EPISODE_TIMEOUT = 2**30 - 1
Button = Literal["move_forward", "move_backward", "move_left", "move_right", "attack", "speed", "use"]
Measurement = Literal[
    "health", "armor", "ammo", "dead", "selected_weapon", "user2", "attack_ready", "player_count",
    "weapon0", "weapon1", "weapon2", "weapon3", "weapon4", "weapon5", "weapon6", "weapon7",
    "ammo0", "ammo1", "ammo2", "ammo3", "ammo4", "ammo5", "ammo6", "ammo7",
]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True,
                              allow_inf_nan=False, validate_default=True,
                              revalidate_instances="always")

    @field_validator("*", mode="before")
    @classmethod
    def strict_integer_literals(cls, value: object, info: ValidationInfo) -> object:
        # Literal[0, 1]等もFalse/Trueや0.0/1.0を整数扱いさせない。
        annotation = cls.model_fields[info.field_name].annotation
        # JSON配列は不変tupleへ格納し、要素の型検証は緩めない。
        if get_origin(annotation) is tuple and type(value) is list:
            if get_origin(get_args(annotation)[0]) is tuple:
                value = [tuple(item) if type(item) is list else item for item in value]
            value = tuple(value)
        if get_origin(annotation) is Literal and all(type(v) is int for v in get_args(annotation)):
            if type(value) is not int:
                raise ValueError("integer literal requires an integer, not bool/float/string")
        return value


class ImageSpec(StrictModel):
    width: Literal[160, 640]
    height: Literal[120, 480]
    format: Literal["RGB8_CHW"] = "RGB8_CHW"

    @model_validator(mode="after")
    def supported_resolution(self) -> Self:
        if (self.width, self.height) not in ((160, 120), (640, 480)):
            raise ValueError("unsupported resolution pair")
        return self


class ScalarSpec(StrictModel):
    name: Measurement
    dtype: Literal["int", "bool"]
    minimum: int | None = None
    maximum: int | None = None

    @model_validator(mode="after")
    def valid_range(self) -> Self:
        if self.name == "dead":
            if self.dtype != "bool" or self.minimum is not None or self.maximum is not None:
                raise ValueError("dead must be a boolean without numeric bounds")
        elif (self.dtype != "int" or self.minimum is None or self.maximum is None
              or self.minimum > self.maximum):
            raise ValueError("integer measurement requires ordered bounds")
        return self


class ObservationSpec(StrictModel):
    image: ImageSpec
    measurements: tuple[ScalarSpec, ...]

    @model_validator(mode="after")
    def unique_measurements(self) -> Self:
        names = [field.name for field in self.measurements]
        if len(names) != len(set(names)):
            raise ValueError("duplicate measurement")
        return self


class NumericRange(StrictModel):
    minimum: float
    maximum: float

    @model_validator(mode="after")
    def contains_noop(self) -> Self:
        if not self.minimum <= 0 <= self.maximum:
            raise ValueError("action range must contain No-op zero")
        return self


class ActionSpec(StrictModel):
    buttons: tuple[Button, ...]
    exclusive_groups: tuple[tuple[Button, ...], ...]
    turn_delta: NumericRange
    weapon_min: Literal[0] = 0
    weapon_max: Annotated[int, Field(ge=0, le=7)] = 7

    @model_validator(mode="after")
    def valid_buttons(self) -> Self:
        if not self.buttons or len(self.buttons) != len(set(self.buttons)):
            raise ValueError("buttons must be nonempty and unique")
        for group in self.exclusive_groups:
            if len(group) < 2 or len(group) != len(set(group)) or not set(group) <= set(self.buttons):
                raise ValueError("exclusive group must reference distinct available buttons")
        # 対向方向の同時押しを、Profile作者の指定漏れでも許可しない。
        for pair in (("move_forward", "move_backward"), ("move_left", "move_right")):
            if set(pair) <= set(self.buttons) and not any(set(pair) <= set(g) for g in self.exclusive_groups):
                raise ValueError("opposite movement buttons must be exclusive")
        return self


class GameIO(StrictModel):
    version: Literal["1.0.0"] = "1.0.0"
    ticrate: Literal[35] = 35
    decision_interval: PositiveInt
    observation: ObservationSpec
    action: ActionSpec

    @property
    def fingerprint(self) -> str:
        """意味に影響するI/O全体のハッシュ。Agent実装の識別子ではない。"""
        encoded = json.dumps(self.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
        return sha256(encoded.encode()).hexdigest()


class Scenario(StrictModel):
    config: Literal["ssl2.cfg"] = "ssl2.cfg"
    config_sha256: Digest
    wad: Literal["ssl2.wad"] = "ssl2.wad"
    wad_sha256: Digest
    map: Literal["map01"] = "map01"
    engine_version: Literal["1.3.2"] = "1.3.2"


class Rules(StrictModel):
    mode: Literal["deathmatch"] = "deathmatch"
    ticrate: Literal[35] = 35
    episode_timeout: PositiveInt = Field(le=MAX_EPISODE_TIMEOUT)
    frag_limit: Annotated[int, Field(ge=0)] = 0
    respawn_delay_tics: Annotated[int, Field(ge=0)] = 70
    force_respawn: bool = True
    spawn_farthest: bool = True
    respawn_protect: bool = True
    autoaim: bool = False
    crouch: bool = False
    jump: bool = False
    freelook: bool = False
    level_exit: bool = False


class Rendering(StrictModel):
    image: ImageSpec
    hud: bool = True
    crosshair: bool = True
    weapon: bool = True
    decals: bool = False
    particles: bool = False


class PlayerProfile(StrictModel):
    slot: Literal[0, 1]
    kind: Literal["ai", "human"]
    rendering: Rendering
    measurements: tuple[ScalarSpec, ...]


class GameProfile(StrictModel):
    schema_version: Literal[1] = 1
    id: Identifier
    version: Version
    scenario: Scenario
    rules: Rules
    pacing: Literal["fast", "realtime"]
    decision_interval: PositiveInt
    players: tuple[PlayerProfile, PlayerProfile]
    action: ActionSpec

    @model_validator(mode="after")
    def coherent_players(self) -> Self:
        if tuple(player.slot for player in self.players) != (0, 1):
            raise ValueError("players must contain slots 0 and 1 in that order")
        if self.decision_interval > self.rules.episode_timeout:
            raise ValueError("decision interval exceeds episode timeout")
        for player in self.players:
            ObservationSpec(image=player.rendering.image, measurements=player.measurements)
        return self

    def io_for(self, slot: int) -> GameIO:
        if type(slot) is not int or slot not in (0, 1):
            raise ValueError("slot must be 0 or 1")
        player = self.players[slot]
        return GameIO(ticrate=self.rules.ticrate, decision_interval=self.decision_interval,
                      observation=ObservationSpec(image=player.rendering.image,
                                                  measurements=player.measurements),
                      action=self.action)


class ProfileRegistry:
    """同じID/versionの上書き・latestへの暗黙フォールバックを許可しない。"""

    def __init__(self, profiles: tuple[GameProfile, ...]):
        entries = {}
        for profile in profiles:
            profile = GameProfile.model_validate(profile)
            key = (profile.id, profile.version)
            if key in entries:
                raise ValueError(f"duplicate Game Profile: {key}")
            entries[key] = profile
        self._entries = MappingProxyType(entries)

    def resolve(self, profile_id: str, version: str) -> GameProfile:
        try:
            return self._entries[(profile_id, version)]
        except KeyError as exc:
            raise ValueError(f"unknown Game Profile: {profile_id}@{version}") from exc


def _standard_profile(profile_id: str, *, human_slots: tuple[int, ...] = ()) -> GameProfile:
    scalars = (
        ScalarSpec(name="health", dtype="int", minimum=-1_000_000, maximum=200),
        ScalarSpec(name="armor", dtype="int", minimum=0, maximum=200),
        ScalarSpec(name="ammo", dtype="int", minimum=-1, maximum=10_000),
        ScalarSpec(name="dead", dtype="bool"),
        ScalarSpec(name="selected_weapon", dtype="int", minimum=-1, maximum=9),
        ScalarSpec(name="user2", dtype="int", minimum=-(2**31), maximum=2**31 - 1),
        ScalarSpec(name="attack_ready", dtype="int", minimum=0, maximum=1),
        ScalarSpec(name="player_count", dtype="int", minimum=1, maximum=16),
        *(ScalarSpec(name=f"weapon{i}", dtype="int", minimum=0, maximum=2**31 - 1)
          for i in range(8)),
        *(ScalarSpec(name=f"ammo{i}", dtype="int", minimum=0, maximum=2**31 - 1)
          for i in range(8)),
    )
    return GameProfile(
        id=profile_id, version="1.0.0",
        scenario=Scenario(
            config_sha256="f2ad91c6265dcdd3ca16670d895d314b464db429a59a6dd75a3aa08734a7828d",
            wad_sha256="3a3165f3cc3e34ede782e2cb2e986802dba641a19ccf2bb8b65f60065f86a601"),
        rules=Rules(episode_timeout=8400), pacing="realtime" if human_slots else "fast",
        decision_interval=1,
        players=tuple(PlayerProfile(slot=slot, kind="human" if slot in human_slots else "ai",
                                    rendering=Rendering(image=ImageSpec(
                                        width=640 if slot in human_slots else 160,
                                        height=480 if slot in human_slots else 120)),
                                    measurements=scalars) for slot in (0, 1)),
        action=ActionSpec(
            buttons=("move_forward", "move_backward", "move_left", "move_right", "attack", "speed", "use"),
            exclusive_groups=(("move_forward", "move_backward"), ("move_left", "move_right")),
            turn_delta=NumericRange(minimum=-15., maximum=15.)),
    )


AI_VS_AI = _standard_profile("duel-ai-vs-ai")
HUMAN_VS_AI = _standard_profile("duel-human-vs-ai", human_slots=(1,))
AI_VS_HUMAN = _standard_profile("duel-ai-vs-human", human_slots=(0,))
HUMAN_VS_HUMAN = _standard_profile("duel-human-vs-human", human_slots=(0, 1))
COMPETITION_AI_VS_AI = GameProfile.model_validate({
    **AI_VS_AI.model_dump(),
    "id": "competition-ai-vs-ai",
    "rules": {**AI_VS_AI.rules.model_dump(), "episode_timeout": 4200},
    "decision_interval": 4,
})
STANDARD_PROFILES = ProfileRegistry((AI_VS_AI, HUMAN_VS_AI, AI_VS_HUMAN, HUMAN_VS_HUMAN, COMPETITION_AI_VS_AI))


def verify_scenario_assets(profile: GameProfile, directory: Path) -> None:
    """実ゲーム生成前に、Profileが指す固定素材の内容を照合する。"""
    for name, expected in ((profile.scenario.config, profile.scenario.config_sha256),
                           (profile.scenario.wad, profile.scenario.wad_sha256)):
        if sha256((directory / name).read_bytes()).hexdigest() != expected:
            raise ValueError(f"scenario asset hash mismatch: {name}")


class AgentRequirements(StrictModel):
    """Agentが接続時に宣言する要求のみ。変換コード・モデル形式は含まない。"""

    agent_profile_id: Identifier
    agent_profile_version: Version
    required_io: GameIO


def require_compatible(profile: GameProfile, slot: int, agent: AgentRequirements) -> None:
    """変換や欠損補完をせず、要求と実際の公開契約の完全一致を確認する。"""
    agent = AgentRequirements.model_validate(agent)
    offered = profile.io_for(slot)
    if offered != agent.required_io:
        fields = [name for name in GameIO.model_fields
                  if getattr(offered, name) != getattr(agent.required_io, name)]
        raise ValueError(f"incompatible Game I/O fields: {', '.join(fields)}")

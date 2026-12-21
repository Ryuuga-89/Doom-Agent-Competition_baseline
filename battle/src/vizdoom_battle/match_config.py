"""試合固有の情報と、生成時/接続時のProfile参照検証。"""

from pathlib import PurePosixPath
from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from vizdoom_battle.profiles import (
    AgentRequirements, GameIO, GameProfile, Identifier, ProfileRegistry,
    STANDARD_PROFILES, StrictModel, Version, require_compatible,
)


class VersionedRef(StrictModel):
    id: Identifier
    version: Version


class Participant(StrictModel):
    slot: Literal[0, 1]
    id: Identifier
    kind: Literal["ai", "human"]
    image: Annotated[str, Field(min_length=1, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._/:@-]*$")] | None = None

    @model_validator(mode="after")
    def prepared_image(self) -> Self:
        if (self.kind == "ai") != (self.image is not None):
            raise ValueError("AI requires a prepared image; Human must not specify an image")
        return self


class Recording(StrictModel):
    actions: bool = False
    observations: bool = False
    events: bool = False
    referee: Literal[False] = False
    demos: Literal[False] = False
    video: Literal[False] = False
    max_bytes: Annotated[int, Field(ge=1024, le=256 * 1024**2)] = 16 * 1024**2
    directory: str = "artifacts/matches"

    @model_validator(mode="after")
    def relative_directory(self) -> Self:
        path = PurePosixPath(self.directory)
        if (not self.directory or path.is_absolute() or ".." in path.parts
                or "\\" in self.directory or "\0" in self.directory):
            raise ValueError("recording directory must be a relative path without traversal")
        return self


class MatchConfig(StrictModel):
    schema_version: Literal[1] = 1
    match_id: Identifier
    game_profile: VersionedRef
    seed: Annotated[int, Field(ge=0, le=2**32 - 1)]
    participants: tuple[Participant, Participant]
    recording: Recording = Recording()
    sandbox_policy: VersionedRef

    @property
    def human_slots(self) -> tuple[int, ...]:
        return tuple(p.slot for p in self.participants if p.kind == "human")

    @model_validator(mode="after")
    def unique_participants(self) -> Self:
        if tuple(p.slot for p in self.participants) != (0, 1):
            raise ValueError("participants must contain slots 0 and 1 in order")
        if len({p.id for p in self.participants}) != 2:
            raise ValueError("participant IDs must be distinct")
        return self


def resolve_match(match: MatchConfig, registry: ProfileRegistry = STANDARD_PROFILES) -> GameProfile:
    """ゲーム起動前の生成時検証。I/O等の試合ごとの上書きは受け付けない。"""
    match = MatchConfig.model_validate(match)
    profile = registry.resolve(match.game_profile.id, match.game_profile.version)
    if tuple(p.kind for p in match.participants) != tuple(p.kind for p in profile.players):
        raise ValueError("participant kinds differ from Game Profile slots")
    return profile


def validate_connection(match: MatchConfig, slot: int, agent: AgentRequirements,
                        registry: ProfileRegistry = STANDARD_PROFILES) -> GameIO:
    """接続時は確定済みProfileの公開I/Oを照合。Adapterを実行しない。"""
    profile = resolve_match(match, registry)
    require_compatible(profile, slot, agent)
    return profile.io_for(slot)

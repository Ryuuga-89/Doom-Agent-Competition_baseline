"""Run a replaceable Teacher against a no-op player in standard SF doom_duel."""

import argparse
from collections.abc import Iterable, Mapping, Sequence
from contextlib import ExitStack
from typing import Any, Protocol

import numpy as np
from sample_factory.utils.attr_dict import AttrDict
from sf_examples.vizdoom.doom.doom_params import default_doom_cfg
from sf_examples.vizdoom.doom.multiplayer.doom_multiagent_wrapper import MultiAgentEnv

from vizdoom_training.duel_env import DUEL, duel_timelimit, prepare_duel
from vizdoom_training.sf_adapter import validate_sf_action


NO_OP = (0, 0, 0, 0, 0, 0, 10)


class Teacher(Protocol):
    def reset(self) -> None:
        """Reset episode-local state before the first decision of an episode."""

    def act(
        self,
        observation: Mapping[str, np.ndarray],
        player_info: Sequence[Mapping[str, Any]],
        slot: int,
    ) -> Iterable[int]:
        """Return seven SF actions using the observation and separate slot-ordered info."""


class HeadingTeacher:
    """Turn toward 180 degrees using the player's privileged ANGLE."""

    def reset(self) -> None:
        pass

    def act(
        self,
        observation: Mapping[str, np.ndarray],
        player_info: Sequence[Mapping[str, Any]],
        slot: int,
    ) -> tuple[int, ...]:
        angle = player_info[slot]["ANGLE"]
        error = (180.0 - angle + 180.0) % 360.0 - 180.0
        # Each bin adds 1.25 degrees clockwise per tic, repeated for four tics.
        turn = min(20, max(0, 10 - round(error / (4 * 1.25))))
        return (*NO_OP[:-1], turn)


def make_teacher_duel(*, timelimit: float | None = None) -> MultiAgentEnv:
    """Create the standard two-player training environment."""
    duel_timelimit(timelimit)
    cfg = default_doom_cfg(env=DUEL)
    cfg.timelimit = timelimit
    with ExitStack() as resources:
        make_env, engine = resources.enter_context(prepare_duel())
        env = make_env(DUEL, cfg, AttrDict(worker_index=0, vector_index=0))
        env.doom_duel_engine = engine
        # Let SF stop both workers before removing the scenario they use at reset.
        resources.callback(env.close)
        env.close = resources.pop_all().close
    return env


def duel_player_seeds(env: MultiAgentEnv) -> list[int]:
    # SF seeds each worker as worker_index * 1000 + vector_index * 10 + player_id.
    config = env.env_config
    base = config.worker_index * 1000 + config.vector_index * 10
    return [base, base + 1]


def run_teacher_demo(env: MultiAgentEnv, teacher: Teacher, *, slot: int, steps: int) -> int:
    """Play a fixed number of decisions and return the completed episode count."""
    if slot not in (0, 1):
        raise ValueError("doom_duel slot must be 0 or 1")
    if steps < 1:
        raise ValueError("steps must be positive")

    observations, _ = env.reset()
    teacher.reset()
    episodes = 0
    for _ in range(steps):
        # info() reads both players at the same decision boundary without advancing Doom.
        player_info = env.info()
        actions = [NO_OP, NO_OP]
        actions[slot] = validate_sf_action(teacher.act(observations[slot], player_info, slot))
        observations, _, terminated, truncated, _ = env.step(actions)
        if all(
            is_terminated or is_truncated
            for is_terminated, is_truncated in zip(terminated, truncated, strict=True)
        ):
            # SF already returned the new episode's observation in this step.
            episodes += 1
            teacher.reset()
    return episodes


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--slot", type=int, choices=(0, 1), default=0)
    parser.add_argument("--steps", type=int, default=16)
    args = parser.parse_args()
    if args.steps < 1:
        parser.error("--steps must be positive")

    try:
        env = make_teacher_duel()
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    try:
        episodes = run_teacher_demo(env, HeadingTeacher(), slot=args.slot, steps=args.steps)
    finally:
        env.close()
    print(f"Teacher slot {args.slot}: {args.steps} decisions, {episodes} episodes completed.")


if __name__ == "__main__":
    main()

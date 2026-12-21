"""Collect a small, ordered dataset from one Teacher slot in SF doom_duel."""

import argparse
from collections.abc import Iterable, Mapping
from importlib.metadata import version
import math
from pathlib import Path
from typing import Protocol

import numpy as np
from sample_factory.algo.utils.rl_utils import make_dones
from sf_examples.vizdoom.doom.doom_utils import doom_env_by_name

from vizdoom_training.duel_dataset import DuelDataset
from vizdoom_training.sf_adapter import validate_sf_action
from vizdoom_training.teacher import HeadingTeacher, NO_OP, Teacher, duel_player_seeds, make_teacher_duel


class Opponent(Protocol):
    def reset(self) -> None: ...

    def __call__(self, observation: Mapping[str, np.ndarray]) -> Iterable[int]: ...


def collect_teacher_dataset(
    teacher: Teacher,
    *,
    slot: int,
    steps: int,
    opponent: Opponent | None = None,
    timelimit: float | None = None,
) -> DuelDataset:
    """Record one row per decision for slot 0 or 1, including incomplete episodes."""
    if slot not in (0, 1) or steps < 1:
        raise ValueError("expected slot 0 or 1 and a positive number of steps")
    if timelimit is not None and (not math.isfinite(timelimit) or timelimit <= 0):
        raise ValueError("timelimit must be positive and finite")

    env = make_teacher_duel(timelimit=timelimit)
    try:
        dataset = DuelDataset.allocate(steps, {
            "environment": "doom_duel",
            "scenario": "ssl2.cfg",
            "sample_factory": version("sample-factory"),
            "vizdoom": version("vizdoom"),
            "frame_skip": env.skip_frames,
            "player_seeds": duel_player_seeds(env),
            "timelimit_minutes": doom_env_by_name("doom_duel").timelimit if timelimit is None else timelimit,
            "teacher": type(teacher).__qualname__,
            "opponent": "no_op" if opponent is None else type(opponent).__qualname__,
        })
        arrays = dataset.arrays
        arrays["slot"].fill(slot)
        opponent_slot = 1 - slot
        observations, _ = env.reset()
        episode_id = step = 0

        for index in range(steps):
            if step == 0:
                teacher.reset()
                if opponent is not None:
                    opponent.reset()

            observation = observations[slot]
            # SF reuses the measurements buffer. Copy both inputs before the environment steps.
            arrays["obs"][index] = observation["obs"]
            arrays["measurements"][index] = observation["measurements"]
            arrays["episode_id"][index] = episode_id
            arrays["step"][index] = step

            actions = [NO_OP, NO_OP]
            actions[slot] = validate_sf_action(teacher.act(observation, env.info(), slot))
            if opponent is not None:
                actions[opponent_slot] = validate_sf_action(opponent(observations[opponent_slot]))
            arrays["actions"][index] = actions[slot]
            observations, _, terminated, truncated, _ = env.step(actions)
            arrays["terminated"][index] = terminated[slot]
            arrays["truncated"][index] = truncated[slot]
            episode_end = all(make_dones(terminated, truncated))
            arrays["episode_end"][index] = episode_end
            if episode_end:
                # SF has already reset both players and returned the next episode's observation.
                episode_id += 1
                step = 0
            else:
                step += 1
        return dataset
    finally:
        env.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--slot", type=int, choices=(0, 1), default=0)
    parser.add_argument("--steps", type=int, default=16)
    parser.add_argument("--timelimit", type=float, help="match time limit in minutes")
    args = parser.parse_args()
    if args.steps < 1:
        parser.error("--steps must be positive")
    if args.timelimit is not None and (not math.isfinite(args.timelimit) or args.timelimit <= 0):
        parser.error("--timelimit must be positive and finite")
    if args.output.exists():
        parser.error(f"output already exists: {args.output}")

    dataset = collect_teacher_dataset(
        HeadingTeacher(), slot=args.slot, steps=args.steps, timelimit=args.timelimit
    )
    try:
        dataset.save(args.output)
    except FileExistsError:
        parser.error(f"output already exists: {args.output}")
    print(f"Saved {args.steps} decisions for slot {args.slot} to {args.output}")


if __name__ == "__main__":
    main()

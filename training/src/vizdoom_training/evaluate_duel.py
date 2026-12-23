"""Evaluate a checkpoint against a fixed opponent in Training's standard doom_duel."""

import argparse
from hashlib import file_digest
from importlib.metadata import version
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

import gymnasium as gym
import numpy as np
from sample_factory.algo.utils.rl_utils import make_dones
from sf_examples.vizdoom.doom.multiplayer.doom_multiagent_wrapper import MultiAgentEnv

from vizdoom_training.duel_env import duel_timelimit
from vizdoom_training.sf_adapter import ACTION_SIZES, validate_sf_action
from vizdoom_training.sf_policy import CheckpointPolicy
from vizdoom_training.teacher import NO_OP, make_teacher_duel


MAX_GAME_SEED = 2**32 - 2  # Slot 1 also needs to fit in an unsigned 32-bit seed.


class _SeededPlayer(gym.Wrapper):
    def __init__(self, env: gym.Env, game_seed: int):
        super().__init__(env)
        self.game_seed = game_seed

    def reset(self, **kwargs):
        # SF seeds the worker before reset, but Gymnasium's wrappers otherwise pass seed=None
        # into the first reset, which replaces that seed just before SF creates DoomGame.
        if not self.unwrapped.initialized:
            kwargs["seed"] = self.game_seed
        return self.env.reset(**kwargs)


def _checkpoint_path(model_dir: Path, explicit: Path | None) -> Path:
    if explicit is not None:
        return explicit
    bc_path = model_dir / "checkpoint.pth"
    if bc_path.is_file():
        return bc_path
    checkpoints = sorted((model_dir / "checkpoint_p0").glob("checkpoint_*.pth"))
    if not checkpoints:
        raise ValueError(f"no BC or Sample Factory policy-0 checkpoint in {model_dir}")
    return checkpoints[-1]


def play_episodes(
    env: MultiAgentEnv,
    policy: CheckpointPolicy,
    *,
    slot: int,
    opponent: str,
    opponent_seed: int,
    episodes: int,
    max_decisions: int,
) -> list[dict]:
    """Collect episode metrics using SF's rewards and per-slot info."""
    observations, _ = env.reset()
    results = []
    for index in range(episodes):
        policy.reset()
        seed = opponent_seed + index if opponent == "random" else None
        rng = np.random.default_rng(seed) if seed is not None else None
        rewards = [0.0, 0.0]
        for decision in range(1, max_decisions + 1):
            actions = [NO_OP, NO_OP]
            actions[slot] = validate_sf_action(policy(observations[slot]))
            if rng is not None:
                actions[1 - slot] = tuple(int(action) for action in rng.integers(0, ACTION_SIZES))
            observations, reward, terminated, truncated, info = env.step(actions)
            for player in (0, 1):
                rewards[player] += float(reward[player])
            finished = all(make_dones(terminated, truncated))
            if finished:
                break

        players = []
        for player, stats in enumerate(info):
            players.append({
                "slot": player,
                "reward": rewards[player],
                "frags": int(stats["FRAGCOUNT"]) if "FRAGCOUNT" in stats else None,
                "deaths": int(stats["DEATHCOUNT"]) if "DEATHCOUNT" in stats else None,
                "terminated": bool(terminated[player]),
                "truncated": bool(truncated[player]),
            })
        results.append({
            "episode": index + 1,
            "opponent_seed": seed,
            "decisions": decision,
            "end_reason": "episode_end" if finished else "decision_limit",
            "players": players,
        })
        if not finished and index + 1 < episodes:
            observations, _ = env.reset()
        # For finished episodes Sample Factory already supplied the reset observation.
    return results


def _file_sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model-dir", required=True, type=Path, help="BC output or SF experiment directory")
    parser.add_argument("--checkpoint", type=Path, help="evaluate this file instead of the default checkpoint")
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--slot", type=int, choices=(0, 1), default=0)
    parser.add_argument("--opponent", choices=("random", "noop"), default="random")
    parser.add_argument("--game-seed", type=int, default=0, help="initial Doom seed for slot 0 (slot 1 uses seed + 1)")
    parser.add_argument("--opponent-seed", type=int, default=42, help="starting action RNG seed for a random opponent")
    parser.add_argument("--episodes", type=int, default=2)
    parser.add_argument("--timelimit", type=float, default=0.1, help="Doom match time limit in minutes")
    parser.add_argument("--max-decisions", type=int, default=1024, help="maximum decisions per episode")
    args = parser.parse_args()
    if args.episodes < 1 or args.max_decisions < 1 or args.opponent_seed < 0:
        parser.error("episode and decision counts must be positive and the opponent seed nonnegative")
    if not 0 <= args.game_seed <= MAX_GAME_SEED:
        parser.error(f"--game-seed must be between 0 and {MAX_GAME_SEED}")
    if args.output.exists():
        parser.error(f"output already exists: {args.output}")

    config = args.model_dir / "config.json"
    try:
        timelimit = duel_timelimit(args.timelimit)
        checkpoint = _checkpoint_path(args.model_dir, args.checkpoint)
        policy = CheckpointPolicy(config, checkpoint, deterministic=True)
        if policy.cfg.env_frameskip != 4 or policy.cfg.get("env_framestack", 1) != 1:
            raise ValueError("evaluation requires the standard doom_duel frame skip of 4 and frame stack of 1")
        model = {
            "config": str(config.resolve()),
            "config_sha256": _file_sha256(config),
            "checkpoint": str(checkpoint.resolve()),
            "checkpoint_sha256": _file_sha256(checkpoint),
            "deterministic": True,
        }
    except (OSError, ValueError, RuntimeError, KeyError) as exc:
        parser.error(str(exc))

    try:
        env = make_teacher_duel(timelimit=timelimit)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    make_player = env.make_env_func
    players = {}

    def make_seeded_player(player_id: int) -> _SeededPlayer:
        player = _SeededPlayer(make_player(player_id), args.game_seed + player_id)
        players[player_id] = player.unwrapped
        return player

    env.make_env_func = make_seeded_player
    try:
        episodes = play_episodes(
            env, policy, slot=args.slot, opponent=args.opponent, opponent_seed=args.opponent_seed,
            episodes=args.episodes, max_decisions=args.max_decisions,
        )
        player_seeds = [players[slot].game.get_seed() for slot in range(env.num_agents)]
    finally:
        env.close()

    report = {
        "environment": "doom_duel",
        "scenario": "ssl2.cfg",
        "sample_factory": version("sample-factory"),
        "vizdoom": version("vizdoom"),
        "doom_duel_engine": env.doom_duel_engine,
        "model": model,
        "policy_slot": args.slot,
        "opponent": args.opponent,
        "player_seeds": player_seeds,
        "frame_skip": env.skip_frames,
        "timelimit_minutes": timelimit,
        "max_decisions_per_episode": args.max_decisions,
        "episodes_requested": args.episodes,
        "episodes": episodes,
    }
    try:
        with NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=args.output.parent, delete_on_close=False
        ) as staging:
            json.dump(report, staging, indent=2, allow_nan=False)
            staging.write("\n")
            staging.close()
            os.link(staging.name, args.output)
    except FileExistsError:
        parser.error(f"output already exists: {args.output}")
    print(f"Saved {len(episodes)} evaluation episodes to {args.output}")


if __name__ == "__main__":
    main()

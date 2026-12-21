"""Fit an SF doom_duel policy to ordered Teacher demonstrations on CPU."""

import argparse
from collections.abc import Callable, Sequence
import json
import math
from pathlib import Path
import shutil

import numpy as np
import torch
from torch import Tensor, nn
from sample_factory.algo.utils.rl_utils import prepare_and_normalize_obs
from sample_factory.model.actor_critic import ActorCritic
from sample_factory.model.model_utils import get_rnn_size
from sf_examples.vizdoom.doom.doom_params import default_doom_cfg

from vizdoom_training.duel_dataset import DuelDataset
from vizdoom_training.sf_adapter import ACTION_SIZES
from vizdoom_training.sf_policy import make_sf_model


Episode = tuple[dict[str, Tensor], Tensor]
SequenceLoss = Callable[
    [dict[str, Tensor], Tensor, Tensor | None], tuple[Tensor, Tensor | None]
]


def split_episodes(
    datasets: Sequence[DuelDataset], *, validation_fraction: float = 0.2
) -> tuple[list[Episode], list[Episode]]:
    """Hold out the last episodes, preserving file boundaries and decision order."""
    if not 0 < validation_fraction < 1:
        raise ValueError("validation_fraction must be between zero and one")
    episodes = []
    for dataset in datasets:
        if dataset.metadata.get("environment") != "doom_duel" or dataset.metadata.get("frame_skip") != 4:
            raise ValueError("BC requires a doom_duel dataset with frame_skip=4")
        arrays = dataset.arrays
        size = len(arrays["actions"])
        if size == 0 or arrays["slot"][0] not in (0, 1) or np.any(arrays["slot"] != arrays["slot"][0]):
            raise ValueError("a BC dataset must contain decisions from one valid slot")
        if np.any(arrays["actions"] >= ACTION_SIZES):
            raise ValueError("dataset contains an action outside the doom_duel action space")

        observations = {key: torch.from_numpy(arrays[key]) for key in ("obs", "measurements")}
        actions = torch.from_numpy(arrays["actions"]).long()
        ends = np.flatnonzero(arrays["episode_end"][:-1]) + 1
        start = 0
        for episode_id, stop in enumerate([*ends, size]):
            rows = slice(start, stop)
            if (
                np.any(arrays["episode_id"][rows] != episode_id)
                or not np.array_equal(arrays["step"][rows], np.arange(stop - start))
            ):
                raise ValueError("dataset episode boundaries or step order are inconsistent")
            episodes.append(({key: value[rows] for key, value in observations.items()}, actions[rows]))
            start = stop

    if len(episodes) < 2:
        raise ValueError("BC needs at least two episodes across the input files for train and validation")
    validation_count = min(len(episodes) - 1, math.ceil(len(episodes) * validation_fraction))
    return episodes[:-validation_count], episodes[-validation_count:]


def sf_sequence_loss(model: ActorCritic) -> SequenceLoss:
    """Use SF normalization, recurrent core and joint discrete action distribution."""
    cfg = model.cfg
    state_size = get_rnn_size(cfg)

    def loss(observations, actions, state):
        features = model.forward_head(prepare_and_normalize_obs(model, observations))
        if cfg.use_rnn:
            if state is None:
                state = features.new_zeros((1, state_size))
            outputs = []
            for step in features.split(1):
                output, state = model.forward_core(step, state)
                outputs.append(output)
            core_output = torch.cat(outputs)
        else:
            core_output, _ = model.forward_core(features, features.new_zeros((len(features), state_size)))
        model.forward_tail(core_output, values_only=False, sample_actions=False)
        return -model.action_distribution().log_prob(actions).mean(), state

    return loss


def _run_episodes(
    episodes: Sequence[Episode], sequence_loss: SequenceLoss, sequence_length: int,
    optimizer: torch.optim.Optimizer | None = None,
) -> float:
    total_loss = 0.0
    size = 0
    with torch.set_grad_enabled(optimizer is not None):
        for observations, actions in episodes:
            state = None
            for start in range(0, len(actions), sequence_length):
                rows = slice(start, start + sequence_length)
                batch = {key: value[rows] for key, value in observations.items()}
                targets = actions[rows]
                loss, state = sequence_loss(batch, targets, state)
                value = float(loss.detach())
                if not math.isfinite(value):
                    raise ValueError("BC loss is not finite")
                if optimizer is not None:
                    optimizer.zero_grad(set_to_none=True)
                    loss.backward()
                    optimizer.step()
                if state is not None:
                    state = state.detach()
                total_loss += value * len(targets)
                size += len(targets)
    if not size:
        raise ValueError("each split needs at least one decision")
    return total_loss / size


def fit_bc(
    student: nn.Module,
    optimizer: torch.optim.Optimizer,
    sequence_loss: SequenceLoss,
    train: Sequence[Episode],
    validation: Sequence[Episode],
    *,
    epochs: int = 5,
    sequence_length: int = 8,
) -> list[dict[str, int | float]]:
    """Train on contiguous chunks, carrying state within and resetting it between episodes."""
    if epochs < 1 or sequence_length < 1 or not train or not validation:
        raise ValueError("BC requires positive epochs and sequence length and two nonempty splits")
    history = []
    for epoch in range(epochs + 1):
        if epoch:
            student.train()
            _run_episodes(train, sequence_loss, sequence_length, optimizer)
        student.eval()
        history.append({
            "epoch": epoch,
            "train_loss": _run_episodes(train, sequence_loss, sequence_length),
            "validation_loss": _run_episodes(validation, sequence_loss, sequence_length),
        })
    return history


def save_bc_checkpoint(output: Path, cfg, model: ActorCritic, metrics: dict) -> None:
    output.mkdir()
    try:
        (output / "config.json").write_text(json.dumps(vars(cfg), indent=2) + "\n")
        (output / "loss.json").write_text(json.dumps(metrics, indent=2) + "\n")
        temporary = output / ".checkpoint.tmp"
        torch.save({"model": model.state_dict()}, temporary)
        temporary.rename(output / "checkpoint.pth")
    except BaseException:
        shutil.rmtree(output)
        raise


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", nargs="+", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--epochs", type=int, default=5)
    parser.add_argument("--sequence-length", type=int, default=8)
    parser.add_argument("--validation-fraction", type=float, default=0.2)
    parser.add_argument("--learning-rate", type=float, default=3e-4)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--no-rnn", action="store_true")
    args = parser.parse_args()
    if args.output.exists():
        parser.error(f"output already exists: {args.output}")
    if len(set(path.resolve() for path in args.dataset)) != len(args.dataset):
        parser.error("input dataset paths must be distinct")
    if not math.isfinite(args.learning_rate) or args.learning_rate <= 0:
        parser.error("--learning-rate must be positive and finite")

    torch.set_num_threads(1)
    torch.manual_seed(args.seed)
    cfg = default_doom_cfg(env="doom_duel", experiment="bc")
    cfg.device = "cpu"
    cfg.use_rnn = not args.no_rnn
    cfg.seed = args.seed
    cfg.learning_rate = args.learning_rate
    try:
        train, validation = split_episodes(
            [DuelDataset.load(path) for path in args.dataset],
            validation_fraction=args.validation_fraction,
        )
        model = make_sf_model(cfg)
        optimizer = torch.optim.Adam(model.parameters(), lr=args.learning_rate)
        history = fit_bc(
            model, optimizer, sf_sequence_loss(model), train, validation,
            epochs=args.epochs, sequence_length=args.sequence_length,
        )
        metrics = {
            "datasets": [str(path.resolve()) for path in args.dataset],
            "train_episodes": len(train),
            "validation_episodes": len(validation),
            "sequence_length": args.sequence_length,
            "learning_rate": args.learning_rate,
            "loss": history,
        }
        save_bc_checkpoint(args.output, cfg, model, metrics)
    except (ValueError, FileExistsError) as exc:
        parser.error(str(exc))

    for result in history:
        print(f"epoch {result['epoch']}: train_loss={result['train_loss']:.6f}, "
              f"validation_loss={result['validation_loss']:.6f}")
    print(f"Saved SF BC checkpoint to {args.output}")


if __name__ == "__main__":
    main()

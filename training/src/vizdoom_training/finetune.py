"""Start a fresh Sample Factory doom_duel experiment from trained BC weights."""

from functools import partial
import json
from pathlib import Path
from pickle import UnpicklingError

import torch
from torch import Tensor
from sample_factory.algo.utils.context import global_model_factory
from sample_factory.cfg.arguments import parse_full_cfg, parse_sf_args
from sample_factory.model.actor_critic import ActorCritic, default_make_actor_critic_func
from sample_factory.utils.utils import log
from sf_examples.vizdoom.doom.doom_params import add_doom_env_args, doom_override_defaults
from sf_examples.vizdoom.train_vizdoom import register_vizdoom_models

from vizdoom_training.sf_policy import policy_spaces
from vizdoom_training.train_duel import run_duel_rl, validate_duel_cfg


_DUEL_CONTRACT = {
    "env": "doom_duel",
    "res_w": 128,
    "res_h": 72,
    "pixel_format": "CHW",
    "wide_aspect_ratio": False,
    "env_frameskip": 4,
    "env_framestack": 1,
}
_MODEL_FIELDS = (
    "encoder_conv_architecture", "encoder_conv_mlp_layers", "encoder_mlp_layers",
    "decoder_mlp_layers", "nonlinearity", "actor_critic_share_weights", "use_rnn",
    "normalize_input", "normalize_input_keys", "obs_subtract_mean", "obs_scale",
)
_RNN_FIELDS = ("rnn_type", "rnn_size", "rnn_num_layers")


def _policy_weights(state: dict[str, Tensor]) -> dict[str, Tensor]:
    return {
        key: value for key, value in state.items()
        if not key.startswith(("critic_", "returns_normalizer."))
    }


def read_bc_weights(model_dir: Path, cfg) -> dict[str, Tensor]:
    """Check the source and target model settings before starting workers."""
    source = json.loads((model_dir / "config.json").read_text())
    if not isinstance(source, dict):
        raise ValueError("expected a BC model config.json object")
    for field, expected in _DUEL_CONTRACT.items():
        if source.get(field) != expected or getattr(cfg, field) != expected:
            raise ValueError(f"BC fine-tuning requires standard doom_duel {field}={expected!r}")

    fields = (*_MODEL_FIELDS, *_RNN_FIELDS) if cfg.use_rnn else _MODEL_FIELDS
    for field in fields:
        rl_value = getattr(cfg, field)
        if field not in source or source[field] != rl_value:
            raise ValueError(f"incompatible BC setting {field}: BC={source.get(field)!r}, RL={rl_value!r}")

    checkpoint = torch.load(model_dir / "checkpoint.pth", map_location="cpu", weights_only=True)
    state = checkpoint.get("model") if isinstance(checkpoint, dict) else None
    if not isinstance(state, dict) or not all(
        isinstance(key, str) and isinstance(value, Tensor) for key, value in state.items()
    ):
        raise ValueError("BC checkpoint must contain an SF model state dict")
    weights = _policy_weights(state)
    with torch.random.fork_rng(devices=[]):
        prototype = default_make_actor_critic_func(cfg, *policy_spaces())
    _check_weights(prototype, weights)
    return weights


def _check_weights(model: ActorCritic, weights: dict[str, Tensor]) -> None:
    expected = _policy_weights(model.state_dict())
    if expected.keys() != weights.keys():
        missing = sorted(expected.keys() - weights.keys())
        extra = sorted(weights.keys() - expected.keys())
        raise ValueError(f"incompatible BC model tensors, missing={missing}, extra={extra}")
    for key, target in expected.items():
        actual = weights[key]
        if actual.shape != target.shape or actual.dtype != target.dtype:
            raise ValueError(f"incompatible BC tensor {key}: shape or dtype differs")


def make_bc_initialized_model(cfg, obs_space, action_space, *, weights: dict[str, Tensor]) -> ActorCritic:
    """Use the standard SF model factory and warm-start only the policy state."""
    expected_obs, expected_actions = policy_spaces()
    if obs_space != expected_obs or action_space != expected_actions:
        raise ValueError("incompatible RL observation or action space for the BC policy")
    model = default_make_actor_critic_func(cfg, obs_space, action_space)
    state = model.state_dict()
    state.update(weights)
    model.load_state_dict(state, strict=True)
    log.info("Initialized the policy and observation normalizer from BC weights")
    return model


def main(argv: list[str] | None = None) -> int:
    parser, _ = parse_sf_args(argv=argv)
    parser.description = __doc__
    add_doom_env_args(parser)
    doom_override_defaults(parser)
    parser.add_argument("--bc-model-dir", help="directory from the SF BC trainer")
    cfg = parse_full_cfg(parser, argv)
    if not cfg.bc_model_dir:
        parser.error("--bc-model-dir is required to start fine-tuning")
    if cfg.restart_behavior != "resume":
        parser.error("use the default restart behavior with a new experiment directory for BC initialization")

    model_dir = Path(cfg.bc_model_dir).resolve()
    experiment_dir = Path(cfg.train_dir) / cfg.experiment
    if experiment_dir.exists():
        parser.error(f"BC initialization requires a new experiment directory: {experiment_dir}")
    cfg.bc_model_dir = str(model_dir)
    register_vizdoom_models()
    try:
        validate_duel_cfg(cfg)
        weights = read_bc_weights(model_dir, cfg)
        # Reserve the experiment before Sample Factory starts its usual checkpoint search.
        experiment_dir.mkdir(parents=True, exist_ok=False)
    except FileExistsError:
        parser.error(f"BC initialization requires a new experiment directory: {experiment_dir}")
    except (OSError, ValueError, RuntimeError, EOFError, UnpicklingError) as exc:
        parser.error(str(exc))

    factory = global_model_factory()
    original = factory.make_actor_critic_func
    factory.register_actor_critic_factory(partial(make_bc_initialized_model, weights=weights))
    try:
        return run_duel_rl(cfg)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    finally:
        factory.register_actor_critic_factory(original)
        try:
            experiment_dir.rmdir()
        except OSError:
            # Keep Sample Factory's logs and checkpoints if it wrote anything.
            pass


if __name__ == "__main__":
    raise SystemExit(main())

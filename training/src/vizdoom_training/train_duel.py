"""Train Sample Factory PPO/APPO on standard doom_duel with Battle's ViZDoom."""

import argparse

from sample_factory.algo.utils.misc import ExperimentStatus
from sample_factory.cfg.arguments import cfg_dict, parse_full_cfg, parse_sf_args
from sample_factory.envs.env_utils import register_env
from sample_factory.train import make_runner
from sf_examples.vizdoom.doom.doom_params import add_doom_env_args, doom_override_defaults
from sf_examples.vizdoom.train_vizdoom import register_vizdoom_models

from vizdoom_training.duel_env import DUEL, duel_timelimit, prepare_duel


def validate_duel_cfg(cfg) -> None:
    if cfg.env != DUEL:
        raise ValueError(f"--env must be {DUEL}")
    frameskip = cfg.get("env_frameskip", 4) if isinstance(cfg, dict) else getattr(cfg, "env_frameskip", 4)
    duel_timelimit(cfg.timelimit, frameskip=frameskip)


def run_duel_rl(cfg) -> int:
    validate_duel_cfg(cfg)
    with prepare_duel() as (make_env, engine):
        # SF converts Namespace to AttrDict only on resume; keep Namespace on resume so
        # maybe_load_from_checkpoint can inspect vars(cfg), and normalize restart/overwrite.
        runner_cfg = cfg if getattr(cfg, "restart_behavior", "resume") == "resume" else cfg_dict(cfg)
        # Use SF's runner selection, checkpoint config merge, and PBT registration.
        effective_cfg, runner = make_runner(runner_cfg)
        validate_duel_cfg(effective_cfg)
        effective_cfg.doom_duel_engine = engine
        register_vizdoom_models()
        register_env(DUEL, make_env)
        status = runner.init()
        return runner.run() if status == ExperimentStatus.SUCCESS else status


def main(argv: list[str] | None = None) -> int:
    parser, _ = parse_sf_args(argv=argv)
    parser.description = __doc__
    add_doom_env_args(parser)
    doom_override_defaults(parser)
    cfg = parse_full_cfg(parser, argv)
    try:
        return run_duel_rl(cfg)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    raise SystemExit(main())

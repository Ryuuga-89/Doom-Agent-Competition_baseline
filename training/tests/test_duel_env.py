import argparse
from contextlib import nullcontext
from hashlib import file_digest
from pathlib import Path
import sys

import pytest

pytest.importorskip("sample_factory")
import gymnasium as gym
import vizdoom
from sample_factory import train as sf_train
from sample_factory.algo.utils.context import global_env_registry
from sample_factory.algo.utils.misc import ExperimentStatus
from sample_factory.cfg.arguments import parse_full_cfg, parse_sf_args
from sample_factory.utils.attr_dict import AttrDict
from sf_examples.vizdoom.doom.doom_params import add_doom_env_args, doom_override_defaults
from sf_examples.vizdoom.doom.multiplayer.doom_multiagent_wrapper import MultiAgentEnv

from vizdoom_training import train_duel
from vizdoom_training.duel_env import DUEL, MAX_EPISODE_TICS, _make_duel, duel_timelimit, prepare_duel


def test_factory_seeds_only_the_first_reset_for_each_worker_vector_and_slot(monkeypatch):
    class Player(gym.Env):
        initialized = False

        def reset(self, *, seed=None, options=None):
            self.initialized = True
            return seed

    def make_env(*args, **kwargs):
        env = object.__new__(MultiAgentEnv)
        env.make_env_func = lambda player_id: Player()
        return env

    monkeypatch.setattr("vizdoom_training.duel_env.doom_utils.make_doom_env_from_spec", make_env)

    def initial_seeds(base, worker=0, vector=0):
        cfg = AttrDict(timelimit=None, seed=base)
        env = _make_duel(None, "doom_duel", cfg, AttrDict(worker_index=worker, vector_index=vector))
        players = [env.make_env_func(slot) for slot in (0, 1)]
        seeds = [player.reset(seed=None) for player in players]
        assert [player.reset(seed=None) for player in players] == [None, None]
        return seeds

    initial = initial_seeds(42)
    assert initial_seeds(42) == initial
    streams = initial + initial_seeds(43) + initial_seeds(42, worker=1) + initial_seeds(42, vector=1)
    assert len(set(streams)) == len(streams)
    assert all(type(seed) is int and 0 <= seed < 2**32 for seed in streams)
    assert initial_seeds(None) == [None, None]


@pytest.mark.parametrize(("minutes", "expected"), [
    (None, 4.0),
    (0.02, 0.02),
    (0.05, 0.05),
    (5.5 / 2100, 5.5 / 2100),
    ((MAX_EPISODE_TICS + 0.5) / 2100, (MAX_EPISODE_TICS + 0.5) / 2100),
])
def test_accepts_time_limits_after_sf_truncation(minutes, expected):
    assert duel_timelimit(minutes) == expected


def test_timelimit_minimum_tracks_frameskip():
    assert duel_timelimit(9.5 / 2100, frameskip=8) == 9.5 / 2100
    with pytest.raises(ValueError, match=r"timelimit.*9–1,073,741,823 tics"):
        duel_timelimit(8.5 / 2100, frameskip=8)


@pytest.mark.parametrize("minutes", [
    0, -1, float("inf"), float("nan"), 0.5 / 2100, 1.5 / 2100, 0.002, 4.5 / 2100,
    (MAX_EPISODE_TICS + 1) / 2100, 1e308,
])
def test_factory_rejects_invalid_time_limit_before_building_env(minutes):
    with pytest.raises(ValueError, match=r"timelimit.*5–1,073,741,823 tics"):
        _make_duel(None, "doom_duel", AttrDict(timelimit=minutes), None)


def test_resume_rejects_invalid_saved_time_limit_before_runner_init(monkeypatch):
    cli = AttrDict(env="doom_duel", timelimit=None)
    saved = AttrDict(env="doom_duel", timelimit=0.0)
    monkeypatch.setattr(train_duel, "prepare_duel", lambda: nullcontext((None, {})))
    monkeypatch.setattr(train_duel, "make_runner", lambda cfg: (saved, None))
    with pytest.raises(ValueError, match="timelimit"):
        train_duel.run_duel_rl(cli)


@pytest.mark.parametrize("engine", [None, "", "relative/vizdoom-battle", "/missing/vizdoom-battle"])
def test_no_stock_fallback_for_unconfigured_engine(engine, monkeypatch):
    if engine is None:
        monkeypatch.delenv("BATTLE_VIZDOOM_PATH", raising=False)
    else:
        monkeypatch.setenv("BATTLE_VIZDOOM_PATH", engine)
    with pytest.raises(ValueError, match="BATTLE_VIZDOOM_PATH"), prepare_duel():
        pytest.fail("started without a configured Battle engine")


def test_rejects_stock_executable_under_battle_name(tmp_path, monkeypatch):
    engine = tmp_path / "vizdoom-battle"
    engine.write_bytes(Path(vizdoom.exe_path).read_bytes())
    engine.chmod(0o755)
    monkeypatch.setenv("BATTLE_VIZDOOM_PATH", str(engine))
    with pytest.raises(ValueError, match="matches stock ViZDoom"), prepare_duel():
        pytest.fail("started with stock ViZDoom")


def test_pruned_wheel_rejects_stock_copy(tmp_path, monkeypatch):
    stock = tmp_path / "vizdoom"
    monkeypatch.setattr(vizdoom, "exe_path", str(stock))
    stock_copy = tmp_path / "vizdoom-battle"
    stock_copy.symlink_to(sys.executable)
    with stock_copy.open("rb") as stream:
        stock_sha256 = file_digest(stream, "sha256").hexdigest()
    stock.with_name("vizdoom-stock.sha256").write_text(stock_sha256 + "\n")
    monkeypatch.setenv("BATTLE_VIZDOOM_PATH", str(stock_copy))
    with pytest.raises(ValueError, match="matches stock ViZDoom"), prepare_duel():
        pytest.fail("started with stock ViZDoom")


def test_engine_is_validated_before_runner_can_overwrite_experiment(monkeypatch):
    cfg = AttrDict(env="doom_duel", timelimit=None, restart_behavior="overwrite")
    monkeypatch.delenv("BATTLE_VIZDOOM_PATH", raising=False)
    monkeypatch.setattr(train_duel, "make_runner", lambda _: pytest.fail("created runner before checking engine"))
    with pytest.raises(ValueError, match="BATTLE_VIZDOOM_PATH"):
        train_duel.run_duel_rl(cfg)


def _parse_cli_cfg(argv):
    parser, _ = parse_sf_args(argv=argv)
    add_doom_env_args(parser)
    doom_override_defaults(parser)
    return parse_full_cfg(parser, argv)


@pytest.mark.parametrize("restart_behavior", ["resume", "restart", "overwrite"])
def test_make_duel_and_run_duel_rl_support_all_restart_behaviors(tmp_path, monkeypatch, restart_behavior):
    cli_cfg = _parse_cli_cfg([
        "--env=doom_duel",
        f"--train_dir={tmp_path}",
        "--experiment=exp",
        "--seed=42",
        f"--restart_behavior={restart_behavior}",
        "--serial_mode=True",
    ])
    assert isinstance(cli_cfg, argparse.Namespace)
    seen = []

    def fake_make_env(spec, env_name, cfg, env_config, render_mode=None, **kwargs):
        assert isinstance(cfg, AttrDict)
        assert "fps" in cfg
        assert cfg.get("seed") == 42
        seen.append(cfg)
        return object()

    monkeypatch.setattr("vizdoom_training.duel_env.doom_utils.make_doom_env_from_spec", fake_make_env)
    _make_duel(None, DUEL, cli_cfg, AttrDict(worker_index=0, vector_index=0))
    assert len(seen) == 1

    class FakeRunner:
        def __init__(self, cfg):
            self.cfg = cfg

        def init(self):
            assert isinstance(self.cfg, AttrDict)
            assert self.cfg.get("seed") == 42
            global_env_registry()[DUEL](DUEL, self.cfg, AttrDict(worker_index=0, vector_index=0))
            return ExperimentStatus.SUCCESS

        def run(self):
            return ExperimentStatus.SUCCESS

    monkeypatch.setattr(sf_train, "SerialRunner", FakeRunner)
    monkeypatch.setattr(sf_train, "ParallelRunner", FakeRunner)
    monkeypatch.setattr(train_duel, "prepare_duel", lambda: nullcontext(
        (lambda env_name, cfg, env_config: _make_duel(None, env_name, cfg, env_config), {"path": "x", "sha256": "y"})
    ))
    monkeypatch.setattr(train_duel, "register_vizdoom_models", lambda: None)
    monkeypatch.setitem(global_env_registry(), DUEL, None)

    assert train_duel.run_duel_rl(cli_cfg) == ExperimentStatus.SUCCESS
    assert len(seen) == 2


def test_short_timelimit_rejected_before_overwrite_deletes_experiment(tmp_path, monkeypatch):
    exp_dir = tmp_path / "exp"
    exp_dir.mkdir()
    marker = exp_dir / "keep.txt"
    marker.write_text("existing")
    cfg = _parse_cli_cfg([
        "--env=doom_duel",
        f"--train_dir={tmp_path}",
        "--experiment=exp",
        "--restart_behavior=overwrite",
        "--timelimit=0.002",
    ])
    monkeypatch.setattr(train_duel, "make_runner", lambda _: pytest.fail("created runner for invalid timelimit"))
    with pytest.raises(ValueError, match=r"timelimit.*5–1,073,741,823 tics"):
        train_duel.run_duel_rl(cfg)
    assert marker.exists()

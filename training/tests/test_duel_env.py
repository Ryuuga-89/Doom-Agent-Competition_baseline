from contextlib import nullcontext
from hashlib import file_digest
from pathlib import Path
import sys

import pytest

pytest.importorskip("sample_factory")
import gymnasium as gym
import vizdoom
from sample_factory.utils.attr_dict import AttrDict
from sf_examples.vizdoom.doom.multiplayer.doom_multiagent_wrapper import MultiAgentEnv

from vizdoom_training import train_duel
from vizdoom_training.duel_env import MAX_EPISODE_TICS, _make_duel, duel_timelimit, prepare_duel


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
    (1.5 / 2100, 1.5 / 2100),
    ((MAX_EPISODE_TICS + 0.5) / 2100, (MAX_EPISODE_TICS + 0.5) / 2100),
])
def test_accepts_time_limits_after_sf_truncation(minutes, expected):
    assert duel_timelimit(minutes) == expected


@pytest.mark.parametrize("minutes", [
    0, -1, float("inf"), float("nan"), 0.5 / 2100, (MAX_EPISODE_TICS + 1) / 2100, 1e308,
])
def test_factory_rejects_invalid_time_limit_before_building_env(minutes):
    with pytest.raises(ValueError, match=r"timelimit.*1–1,073,741,823 tics"):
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

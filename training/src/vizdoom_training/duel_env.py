"""Use Battle's ViZDoom executable with the standard Sample Factory duel."""

from contextlib import contextmanager
from copy import copy
from functools import partial
from hashlib import file_digest
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory

import gymnasium as gym
from numpy.random import SeedSequence
import vizdoom
from sample_factory.cfg.arguments import cfg_dict
from sample_factory.utils.utils import log
from sf_examples.vizdoom.doom import doom_utils
from sf_examples.vizdoom.doom.multiplayer.doom_multiagent_wrapper import MultiAgentEnv


DUEL = "doom_duel"
MAX_EPISODE_TICS = 2**30 - 1  # Limit of the patched engine's multiplayer episode clock.
_SEED_MODULUS = 2**32
MAX_GAME_SEED = _SEED_MODULUS - 2  # Leave room for slot 1 in Teacher and basic evaluation.


class _SeededPlayer(gym.Wrapper):
    def __init__(self, env: gym.Env, game_seed: int):
        super().__init__(env)
        self.game_seed = game_seed

    def reset(self, **kwargs):
        # SF's seed() precedes the wrappers' first reset(seed=None). Set the
        # seed here before DoomGame is created, then leave new_episode to SF.
        if not self.unwrapped.initialized:
            kwargs["seed"] = self.game_seed
        return self.env.reset(**kwargs)


def duel_timelimit(minutes: float | None, *, frameskip: int = 4) -> float:
    if type(frameskip) is not int or not 1 <= frameskip < MAX_EPISODE_TICS:
        raise ValueError(f"env_frameskip must be an integer in 1–{MAX_EPISODE_TICS - 1:,} (got {frameskip!r})")
    min_tics = frameskip + 1
    if minutes is None:
        minutes = doom_utils.doom_env_by_name(DUEL).timelimit
    try:
        tics = int(minutes * 60 * 35)  # Same order of operations as SF's set_episode_timeout.
    except (TypeError, OverflowError, ValueError):
        tics = 0
    if not min_tics <= tics <= MAX_EPISODE_TICS:
        raise ValueError(f"timelimit must be finite and convert to {min_tics}–{MAX_EPISODE_TICS:,} tics at 35 Hz "
                         f"(in minutes, got {minutes!r})")
    return minutes


def _sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


@contextmanager
def prepare_duel():
    """Create the run's scenario and return a spawn-picklable SF factory and engine record."""
    setup = "Set BATTLE_VIZDOOM_PATH to the absolute path of vizdoom-battle from the Battle image (see Training README)."
    engine = Path(os.environ.get("BATTLE_VIZDOOM_PATH", ""))
    if not engine.is_absolute() or not engine.is_file() or not os.access(engine, os.X_OK):
        raise ValueError(f"Expected an executable Battle engine at {str(engine)!r}. {setup}")
    engine = engine.resolve()
    with engine.open("rb") as executable:
        if executable.read(4) != b"\x7fELF":
            raise ValueError(f"Battle engine at {engine} is not a Linux ELF executable. {setup}")
    digest = _sha256(engine)
    stock = Path(vizdoom.exe_path)
    try:
        if stock.is_file():
            stock_sha256 = _sha256(stock)
        else:
            fingerprint = stock.with_name("vizdoom-stock.sha256")
            stock_sha256 = fingerprint.read_text(encoding="ascii").strip()
            if re.fullmatch(r"[0-9a-f]{64}", stock_sha256) is None:
                raise ValueError(f"Invalid stock ViZDoom SHA-256 at {fingerprint}. {setup}")
    except (OSError, UnicodeError) as exc:
        raise ValueError(f"Cannot verify Battle engine at {engine} against stock ViZDoom. {setup}") from exc
    if digest == stock_sha256:
        raise ValueError(f"Battle engine at {engine} matches stock ViZDoom. {setup}")
    pk3 = engine.with_name("vizdoom.pk3")
    if not pk3.is_file() or _sha256(pk3) != _sha256(stock.with_name("vizdoom.pk3")):
        raise ValueError(f"Place the matching ViZDoom 1.3.2 vizdoom.pk3 beside {engine}. {setup}")

    try:
        libs = subprocess.run(["ldd", str(engine)], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError(f"Cannot check shared libraries for {engine} with ldd: {exc}") from exc
    if libs.returncode or "not found" in libs.stdout or libs.stderr:
        raise ValueError(f"Cannot load shared libraries for {engine}:\n{libs.stdout}{libs.stderr}"
                         "See the shared library setup in the Training README.")

    spec = copy(doom_utils.doom_env_by_name(DUEL))
    source = Path(doom_utils.__file__).with_name("scenarios") / spec.env_spec_file
    record = {"path": str(engine), "sha256": digest}
    with TemporaryDirectory(prefix="doom-duel.", dir=Path.cwd()) as directory:
        run = Path(directory)
        scenario = run / source.name
        wad = run / "ssl2.wad"
        shutil.copyfile(source.with_suffix(".wad"), wad)
        # ViZDoom 1.3.2 resolves config paths relative to the loaded cfg file.
        scenario.write_text(source.read_text() + f"\nvizdoom_path = {os.path.relpath(engine, run)}\n")
        game = vizdoom.DoomGame()
        if (not game.load_config(str(scenario))
                or Path(game.get_vizdoom_path()).resolve() != engine
                or Path(game.get_doom_scenario_path()).resolve() != wad):
            raise ValueError(f"ViZDoom could not select {engine} and {wad} from {scenario}")
        with run.with_name(f"{run.name}.engine.json").open("x") as provenance:
            json.dump(record, provenance, indent=2)
            provenance.write("\n")

        log.info("Training %s: ViZDoom executable %s (SHA-256 %s), scenario %s", DUEL, engine, digest, scenario)
        spec.env_spec_file = str(scenario)
        yield partial(_make_duel, spec), record


def _make_duel(spec, env_name, cfg, env_config, render_mode=None, *, game_seed=None, players=None, **kwargs):
    # Sample Factory leaves cfg as an argparse.Namespace on restart/overwrite,
    # or replaces it with an AttrDict from a checkpoint on resume.
    cfg = cfg_dict(cfg)
    duel_timelimit(cfg.timelimit, frameskip=cfg.get("env_frameskip", 4))
    if game_seed is None and cfg.get("seed") is not None:
        coordinates = env_config or {}
        entropy = [cfg.seed, coordinates.get("worker_index", 0), coordinates.get("vector_index", 0)]
        game_seed = int(SeedSequence(entropy).generate_state(1)[0])
    env = doom_utils.make_doom_env_from_spec(spec, env_name, cfg, env_config, render_mode, **kwargs)
    if game_seed is None and players is None:
        return env

    def prepare_player(player, slot):
        if players is not None:
            players[slot] = player.unwrapped
        if game_seed is not None:
            player = _SeededPlayer(player, (game_seed + slot) % _SEED_MODULUS)
        return player

    if isinstance(env, MultiAgentEnv):
        make_player = env.make_env_func

        def make_seeded_player(player_id):
            return prepare_player(make_player(player_id), player_id)

        env.make_env_func = make_seeded_player
        return env
    return prepare_player(env, 0)

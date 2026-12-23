"""Profile設定を適用する2 Engineの期限付き同期実行。"""

from concurrent.futures import FIRST_EXCEPTION, ThreadPoolExecutor, wait
from dataclasses import dataclass
from filecmp import cmp
from hashlib import file_digest
import multiprocessing as mp
import os
from pathlib import Path
import re
import signal
import socket
import tempfile
import time

import vizdoom as vzd

from vizdoom_battle.game_io import PUBLIC_VARIABLES, PublicObservation, RefereeFrame, SafeAction, project_observation
from vizdoom_battle.profiles import GameIO, GameProfile, verify_scenario_assets
from vizdoom_battle.process_utils import group_engines, terminate_worker, wait_for_engines
from vizdoom_battle.transport import checked_timeout


@dataclass(frozen=True)
class EngineFrame:
    tic: int
    finished: bool
    timeout: bool
    dead: bool
    frags: int
    deaths: int
    observation: PublicObservation | None


def engine_buttons(profile: GameProfile) -> list:
    return ([getattr(vzd.Button, name.upper()) for name in profile.action.buttons]
            + [vzd.Button.TURN_LEFT_RIGHT_DELTA]
            + [getattr(vzd.Button, f"SELECT_WEAPON{i}") for i in range(1, 8)])


def engine_action(action: SafeAction) -> list[int | float]:
    return [*action.buttons, action.turn_delta, *(int(action.weapon == i) for i in range(1, 8))]


def _battle_engine_path() -> Path:
    stock = Path(vzd.exe_path)
    engine = Path(os.environ.get("BATTLE_VIZDOOM_PATH", str(stock.with_name("vizdoom-battle"))))
    help_text = ("Use the Battle Docker runtime or set BATTLE_VIZDOOM_PATH to the absolute path "
                 "of a patched ViZDoom executable.")
    if not engine.is_absolute() or not engine.is_file():
        raise ValueError(f"Battle Engine path {engine} must be an absolute path to an existing file. {help_text}")
    try:
        if stock.is_file():
            is_stock = cmp(engine, stock, shallow=False)
        else:
            fingerprint = stock.with_name("vizdoom-stock.sha256")
            stock_sha256 = fingerprint.read_text(encoding="ascii").strip()
            if re.fullmatch(r"[0-9a-f]{64}", stock_sha256) is None:
                raise ValueError(f"Invalid stock ViZDoom SHA-256 at {fingerprint}. {help_text}")
            with engine.open("rb") as stream:
                is_stock = file_digest(stream, "sha256").hexdigest() == stock_sha256
    except (OSError, UnicodeError) as exc:
        raise ValueError(f"Cannot verify Battle Engine at {engine} against stock ViZDoom. {help_text}") from exc
    if is_stock:
        raise ValueError(f"Battle Engine at {engine} matches the stock ViZDoom executable. {help_text}")
    if not os.access(engine, os.X_OK):
        raise ValueError(f"Battle Engine at {engine} cannot be executed. {help_text}")
    return engine


def configure_game(game, profile: GameProfile, slot: int, assets: Path, seed: int, port: int) -> None:
    """固定cfgを読み、Profileに明記された全設定を上書きする。"""
    game.load_config(str(assets / profile.scenario.config))
    game.clear_game_args()
    game.set_doom_scenario_path(str(assets / profile.scenario.wad))
    game.set_doom_map(profile.scenario.map)
    game.set_seed(seed)
    game.set_mode(vzd.Mode.PLAYER)
    game.set_ticrate(profile.rules.ticrate)
    game.set_episode_start_time(0)
    game.set_episode_timeout(profile.rules.episode_timeout)
    player = profile.players[slot]
    image = player.rendering.image
    game.set_screen_resolution(getattr(vzd.ScreenResolution, f"RES_{image.width}X{image.height}"))
    game.set_screen_format(vzd.ScreenFormat.CRCGCB)
    game.set_window_visible(False)
    game.set_sound_enabled(False)
    for name in ("hud", "crosshair", "weapon", "decals", "particles"):
        getattr(game, f"set_render_{name}")(getattr(player.rendering, name))
    for name in ("depth_buffer", "labels_buffer", "automap_buffer", "objects_info", "sectors_info"):
        getattr(game, f"set_{name}_enabled")(False)
    game.set_available_buttons(engine_buttons(profile))
    names = [PUBLIC_VARIABLES[f.name] for f in player.measurements]
    game.set_available_game_variables([getattr(vzd.GameVariable, name) for name in dict.fromkeys(
        [*names, "FRAGCOUNT", "DEATHCOUNT"])])
    rules = profile.rules
    if rules.respawn_delay_tics % rules.ticrate:
        raise ValueError("ViZDoom 1.3.2 respawn delay requires whole seconds")
    if slot == 0:
        options = {
            "timelimit": 0, "fraglimit": rules.frag_limit,
            "sv_forcerespawn": int(rules.force_respawn),
            "sv_spawnfarthest": int(rules.spawn_farthest),
            "sv_respawnprotect": int(rules.respawn_protect),
            "sv_noautoaim": int(not rules.autoaim), "sv_nocrouch": int(not rules.crouch),
            "sv_nojump": int(not rules.jump), "sv_nofreelook": int(not rules.freelook),
            "sv_noexit": int(not rules.level_exit),
            "viz_respawn_delay": rules.respawn_delay_tics // rules.ticrate,
        }
        game.add_game_args(f"-host 2 -port {port} -deathmatch " + " ".join(
            f"+{key} {value}" for key, value in options.items()))
    else:
        game.add_game_args(f"-join 127.0.0.1:{port}")
    game.add_game_args(f"+name P{slot} +viz_connect_timeout 10")


def _frame(game, io: GameIO, update: bool) -> EngineFrame:
    finished = game.is_episode_finished()
    observation = None
    if update and not finished:
        state = game.get_state()
        if state is None:
            raise RuntimeError("missing nonterminal Engine state")
        variables = {PUBLIC_VARIABLES[f.name]: game.get_game_variable(
            getattr(vzd.GameVariable, PUBLIC_VARIABLES[f.name])) for f in io.observation.measurements}
        observation = project_observation(io, RefereeFrame(
            game.get_episode_time(), state.screen_buffer.tobytes(), variables, {}))
    return EngineFrame(game.get_episode_time(), finished, game.is_episode_timeout_reached(),
                       game.is_player_dead(), int(game.get_game_variable(vzd.GameVariable.FRAGCOUNT)),
                       int(game.get_game_variable(vzd.GameVariable.DEATHCOUNT)), observation)


def _worker(connection, profile, slot, assets, seed, port, directory, engine_path):
    os.setsid()
    os.chdir(directory)
    os.environ.update(SDL_VIDEODRIVER="dummy", SDL_AUDIODRIVER="dummy", ALSOFT_DRIVERS="null")
    signal.signal(signal.SIGTERM, terminate_worker)
    game = vzd.DoomGame()
    try:
        io = profile.io_for(slot)
        configure_game(game, profile, slot, assets, seed, port)
        game.set_vizdoom_path(str(engine_path))
        game.init()
        connection.send((True, game.get_instance_id(), _frame(game, io, True)))
        while True:
            command = connection.recv()
            if command == "close":
                break
            action, update = command
            game.set_action(engine_action(action))
            game.advance_action(1, update_state=update)
            connection.send((True, game.get_instance_id(), _frame(game, io, update)))
    except BaseException as exc:
        try:
            connection.send((False, type(exc).__name__, None))
        except (OSError, EOFError):
            pass
    finally:
        game.close()
        connection.close()


class EngineWorkers:
    def __init__(self, profile: GameProfile, assets: Path, seed: int, timeout: float = 20.):
        self.timeout = checked_timeout(timeout)
        self.profile, self.assets, self.seed = profile, Path(assets).resolve(), seed
        self.engine_path = _battle_engine_path()
        self.processes, self.connections = [], []
        self.instance_ids = set()
        self.executor = ThreadPoolExecutor(max_workers=2)
        self.directory = None
        self.closed = False
        self.cleanup = {}

    def _receive(self) -> tuple[EngineFrame, EngineFrame]:
        # recvを別threadに置き、Workerがpipe送信途中に固まっても本体は期限で停止できる。
        futures = [self.executor.submit(connection.recv) for connection in self.connections]
        done, pending = wait(futures, timeout=self.timeout, return_when=FIRST_EXCEPTION)
        for future in done:
            if future.exception() is not None:
                future.result()
        if pending:
            raise TimeoutError("Engine response deadline exceeded")
        frames = []
        for future in futures:
            ok, instance, frame = future.result()
            if not ok:
                raise RuntimeError(f"Engine worker failed: {instance}")
            self.instance_ids.add(instance)
            frames.append(frame)
        return tuple(frames)

    def start(self) -> tuple[EngineFrame, EngineFrame]:
        if self.closed or self.processes:
            raise RuntimeError("Engine workers are single-use")
        if {p.name for p in Path('/sys/class/net').iterdir()} != {"lo"}:
            raise RuntimeError("Engine requires a loopback-only namespace; use the container test script")
        if vzd.__version__ != self.profile.scenario.engine_version:
            raise ValueError("Engine version differs from Game Profile")
        verify_scenario_assets(self.profile, self.assets)
        context = mp.get_context("spawn")
        self.directory = tempfile.TemporaryDirectory(prefix="vizdoom-match-")
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        for slot in (0, 1):
            directory = Path(self.directory.name) / str(slot)
            directory.mkdir()
            parent, child = context.Pipe()
            process = context.Process(target=_worker, args=(child, self.profile, slot, self.assets,
                                                            self.seed, port, directory, self.engine_path))
            try:
                process.start()
            except BaseException:
                parent.close()
                raise
            finally:
                child.close()
            self.connections.append(parent)
            self.processes.append(process)
        return self._receive()

    def advance(self, actions: tuple[SafeAction, SafeAction], update_state: bool) -> tuple[EngineFrame, EngineFrame]:
        if self.closed or len(self.connections) != 2:
            raise RuntimeError("Engine workers are not running")
        # 両Workerへ要求してから待つ。advance_action(1)を片側ずつ待ってはいけない。
        for connection, action in zip(self.connections, actions, strict=True):
            connection.send((action, update_state))
        return self._receive()

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        engines = {pid: instance for p in self.processes for pid, instance in group_engines(p.pid).items()}
        self.instance_ids.update(engines.values())
        # 任意のWorkerがpipe中途送信で停止していても、killでrecv threadを解放できる。
        for connection in self.connections:
            try:
                connection.send("close")
            except OSError:
                pass
        deadline = time.monotonic() + 1
        for process in self.processes:
            process.join(max(0, deadline - time.monotonic()))
        for process in self.processes:
            if process.is_alive():
                process.terminate()
        deadline = time.monotonic() + 1
        for process in self.processes:
            process.join(max(0, deadline - time.monotonic()))
        for process in self.processes:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.join(1)
        for connection in self.connections:
            connection.close()
        self.executor.shutdown(wait=True, cancel_futures=True)
        engines_remaining = wait_for_engines([p.pid for p in self.processes])
        removed = []
        for instance in self.instance_ids:
            for prefix in ("ViZDoomMQCtr", "ViZDoomMQDoom", "ViZDoomSM"):
                path = Path('/dev/shm') / (prefix + instance)
                if path.exists():
                    path.unlink()
                    removed.append(path.name)
        self.cleanup = {"workers_alive": [p.pid for p in self.processes if p.is_alive()],
                        "engines_alive": engines_remaining,
                        "owned_ipc_remaining": [path.name for instance in self.instance_ids
                                                for path in Path('/dev/shm').glob(f'*ViZDoom*{instance}')],
                        "removed_owned_ipc": removed,
                        "exitcodes": [p.exitcode for p in self.processes]}
        if self.directory is not None:
            self.directory.cleanup()

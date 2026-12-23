"""Issue #3専用の同期検証。公開対戦API・Agentプロトコルではない。"""

from __future__ import annotations

import argparse
import hashlib
import json
import multiprocessing as mp
from multiprocessing.connection import Connection, wait
import os
from pathlib import Path
import platform
import random
import signal
import socket
import tempfile
import time
from typing import Any

import vizdoom as vzd

from vizdoom_battle.process_utils import group_engines as _group_engines, terminate_worker as _terminate_worker
from vizdoom_battle.process_utils import wait_for_engines


VARIABLES = ("POSITION_X", "POSITION_Y", "POSITION_Z", "ANGLE", "HEALTH",
             "ARMOR", "SELECTED_WEAPON", "SELECTED_WEAPON_AMMO", "FRAGCOUNT",
             "DEATHCOUNT", "PLAYER_COUNT", "PLAYER_NUMBER")
RESOLUTIONS = {"160x120": vzd.ScreenResolution.RES_160X120,
               "640x480": vzd.ScreenResolution.RES_640X480}


def _snapshot(game: vzd.DoomGame) -> dict[str, Any]:
    state = game.get_state()
    return {
        "tic": game.get_episode_time(),
        "finished": game.is_episode_finished(),
        "dead": game.is_player_dead(),
        "variables": {name: game.get_game_variable(getattr(vzd.GameVariable, name))
                      for name in VARIABLES},
        "screen_shape": list(state.screen_buffer.shape) if state else None,
        "screen_sha256": hashlib.sha256(state.screen_buffer.tobytes()).hexdigest()
        if state else None,
    }


def _worker(connection: Connection, config: dict[str, Any], player: int) -> None:
    # Engine子プロセスも同じグループに入れ、ハング時にまとめて停止できる。
    os.setsid()
    os.chdir(Path(config["workdir"]) / str(player))
    os.environ["SDL_VIDEODRIVER"] = "dummy"
    os.environ["SDL_AUDIODRIVER"] = "dummy"
    os.environ["ALSOFT_DRIVERS"] = "null"
    signal.signal(signal.SIGTERM, _terminate_worker)
    game = vzd.DoomGame()
    try:
        game.load_config(config["scenario"])
        game.set_vizdoom_path(vzd.exe_path)
        game.set_window_visible(False)
        game.set_sound_enabled(False)
        game.set_mode(vzd.Mode.PLAYER)
        game.set_screen_resolution(RESOLUTIONS[config["resolutions"][player]])
        game.set_screen_format(vzd.ScreenFormat.CRCGCB)
        game.set_seed(config["seed"] if player == 0 else config["join_seed"])
        game.set_episode_timeout(config["ticks"])
        if player == 0:
            game.add_game_args(
                f"-host 2 -port {config['port']} -deathmatch +timelimit 0 "
                "+sv_forcerespawn 1 +sv_noautoaim 1 +sv_respawnprotect 1 "
                "+sv_spawnfarthest 1 +sv_nocrouch 1 +sv_nojump 1 "
                "+sv_nofreelook 1 +sv_noexit 1 +viz_respawn_delay 2"
            )
        else:
            game.add_game_args(f"-join 127.0.0.1:{config['port']}")
        game.add_game_args(f"+name P{player} +viz_connect_timeout 10")
        if config["fault"] == "init-stall" and player == 1:
            time.sleep(3600)
        game.init()
        connection.send({"ok": True, "snapshot": _snapshot(game),
                         "worker_pid": os.getpid(), "instance_id": game.get_instance_id()})
        rng = random.Random(config["seed"] + player)
        buttons = list(game.get_available_buttons())
        while connection.recv() == "step":
            if config["fault"] == "stall" and player == 1:
                time.sleep(3600)
            if config["fault"] == "exit" and player == 1:
                os._exit(23)
            # 独立したRandomAgent。公開Actionの製品仕様は定義しない。
            action = [rng.uniform(-15, 15) if button == vzd.Button.TURN_LEFT_RIGHT_DELTA
                      else int(rng.random() < 0.3) for button in buttons]
            game.set_action(action)
            game.advance_action(1)
            connection.send({"ok": True, "snapshot": _snapshot(game)})
    except BaseException as exc:
        try:
            connection.send({"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        except (BrokenPipeError, EOFError):
            pass
    finally:
        game.close()
        connection.close()


def _receive(connections: list[Connection], timeout: float) -> list[dict[str, Any]]:
    deadline = time.monotonic() + timeout
    pending = set(connections)
    results: dict[Connection, dict[str, Any]] = {}
    while pending:
        ready = wait(pending, max(0, deadline - time.monotonic()))
        if not ready:
            raise TimeoutError("Engine response deadline exceeded")
        for connection in ready:
            response = connection.recv()
            if not response["ok"]:
                raise RuntimeError(response["error"])
            results[connection] = response
            pending.remove(connection)
    return [results[connection] for connection in connections]


def _ipc_entries() -> set[str]:
    return {path.name for path in Path("/dev/shm").glob("*ViZDoom*")}


def run_match(scenario: Path, *, seed: int = 42, join_seed: int | None = None,
              resolutions: tuple[str, str] = ("160x120", "160x120"),
              ticks: int = 210, timeout: float = 20, fault: str | None = None,
              port: int | None = None) -> dict[str, Any]:
    """2 Engineの初期化・各1 ticを並行要求し、期限付きで結果を回収する。"""
    if ticks < 5 or timeout <= 0 or any(r not in RESOLUTIONS for r in resolutions):
        raise ValueError("ticks >= 5, timeout > 0 and supported resolutions required")
    # 1.3.2のUDP実装はINADDR_ANYを使い、bind先を変更する公開引数がない。
    # この検証はloopbackだけの専用network namespace内に閉じ込める。
    if {path.name for path in Path('/sys/class/net').iterdir()} != {"lo"}:
        raise RuntimeError("PoC requires a loopback-only namespace; use run_sync_container.sh")
    scenario = scenario.resolve(strict=True)
    if fault not in (None, "stall", "exit", "init-stall"):
        raise ValueError("unknown fault")
    if port is None:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
    config = dict(scenario=str(scenario), seed=seed,
                  join_seed=seed if join_seed is None else join_seed,
                  resolutions=resolutions, ticks=ticks, port=port, fault=fault)
    context = mp.get_context("spawn")
    workdir = tempfile.TemporaryDirectory(prefix="vizdoom-sync-")
    for player in range(2):
        (Path(workdir.name) / str(player)).mkdir()
    config["workdir"] = workdir.name
    processes = []
    connections = []
    instance_ids: set[str] = set()
    started = time.monotonic()
    before = _ipc_entries()
    shm = os.statvfs('/dev/shm')
    shm_used_before = (shm.f_blocks - shm.f_bfree) * shm.f_frsize
    result: dict[str, Any] = {"config": config, "ok": False, "trace": [],
                             "environment": {"python": platform.python_version(),
                                             "platform": platform.platform(),
                                             "vizdoom": vzd.__version__,
                                             "shm_bytes": os.statvfs('/dev/shm').f_blocks
                                             * os.statvfs('/dev/shm').f_frsize},
                             "scenario_sha256": hashlib.sha256(scenario.read_bytes()).hexdigest(),
                             "wad_sha256": hashlib.sha256(scenario.with_suffix('.wad').read_bytes()).hexdigest()}
    try:
        for player in range(2):
            parent, child = context.Pipe()
            process = context.Process(target=_worker, args=(child, config, player))
            process.start()
            child.close()
            connections.append(parent)
            processes.append(process)
        initial = _receive(connections, timeout)
        result["initial"] = [item["snapshot"] for item in initial]
        result["worker_pids"] = [item["worker_pid"] for item in initial]
        instance_ids.update(item["instance_id"] for item in initial)
        result["ipc_allocated_bytes"] = sum(
            path.stat().st_size for path in Path("/dev/shm").glob("*ViZDoom*")
            if any(path.name.endswith(instance) for instance in instance_ids)
        )
        result["shm_peak_used_bytes"] = 0
        if len({snapshot["tic"] for snapshot in result["initial"]}) != 1:
            raise RuntimeError("Initial Engine tics diverged")
        for _ in range(ticks + 1):
            # 片側のrecvより前に両側へ送信することが重要。
            for connection in connections:
                connection.send("step")
            snapshots = [item["snapshot"] for item in _receive(connections, timeout)]
            shm = os.statvfs('/dev/shm')
            result["shm_peak_used_bytes"] = max(
                result["shm_peak_used_bytes"],
                (shm.f_blocks - shm.f_bfree) * shm.f_frsize - shm_used_before,
            )
            result["trace"].append(snapshots)
            if len({snapshot["tic"] for snapshot in snapshots}) != 1:
                raise RuntimeError("Engine tics diverged")
            previous_tic = result["initial"][0]["tic"] + len(result["trace"]) - 1
            if snapshots[0]["tic"] != previous_tic + 1:
                raise RuntimeError("advance_action(1) did not advance exactly one tic")
            if any(snapshot["finished"] for snapshot in snapshots):
                if not all(snapshot["finished"] for snapshot in snapshots):
                    raise RuntimeError("Engine finish states diverged")
                result["ok"] = True
                result["final"] = snapshots
                break
        else:
            raise RuntimeError("Episode did not finish within the tic budget")
    except (TimeoutError, RuntimeError, EOFError, OSError) as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        # 通常はcloseでIPCを解放。期限超過時はEngineを含む専用グループを停止。
        engines = {}
        for process in processes:
            engines.update(_group_engines(process.pid))
        instance_ids.update(engines.values())
        for connection in connections:
            try:
                connection.send("close")
            except (BrokenPipeError, OSError):
                pass
        cleanup_deadline = time.monotonic() + 2
        for process in processes:
            process.join(max(0, cleanup_deadline - time.monotonic()))
        for process in processes:
            if process.is_alive():
                process.terminate()
        terminate_deadline = time.monotonic() + 2
        for process in processes:
            process.join(max(0, terminate_deadline - time.monotonic()))
        for process in processes:
            if process.pid:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            process.join(2)
        for connection in connections:
            connection.close()
        engines_remaining = wait_for_engines([p.pid for p in processes])
        # SIGKILL/クラッシュはC++ destructorを実行しない。所有Engineだけを掃除。
        removed_ipc = []
        for instance in instance_ids:
            for prefix in ("ViZDoomMQCtr", "ViZDoomMQDoom", "ViZDoomSM"):
                path = Path("/dev/shm") / (prefix + instance)
                if path.exists():
                    path.unlink()
                    removed_ipc.append(path.name)
        result["cleanup"] = {"workers_alive": [p.pid for p in processes if p.is_alive()],
                             "new_ipc_entries": sorted(_ipc_entries() - before),
                             "removed_owned_ipc": removed_ipc,
                             "engines_alive": engines_remaining,
                             "exitcodes": [p.exitcode for p in processes]}
        result["elapsed_seconds"] = round(time.monotonic() - started, 3)
        workdir.cleanup()
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenario", type=Path, required=True)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--join-seed", type=int)
    parser.add_argument("--resolutions", nargs=2, choices=RESOLUTIONS,
                        default=("160x120", "160x120"))
    parser.add_argument("--ticks", type=int, default=210)
    parser.add_argument("--timeout", type=float, default=20)
    parser.add_argument("--fault", choices=("stall", "exit", "init-stall"))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = run_match(args.scenario, seed=args.seed, join_seed=args.join_seed,
                       resolutions=tuple(args.resolutions), ticks=args.ticks,
                       timeout=args.timeout, fault=args.fault)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps({key: value for key, value in result.items() if key != "trace"}))
    raise SystemExit(0 if result["ok"] else 1)


if __name__ == "__main__":
    main()

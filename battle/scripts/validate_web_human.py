"""K12 Docker acceptance checks using a local Fake Gateway."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import tempfile
import threading
import time
from types import SimpleNamespace

from vizdoom_battle import sandbox
from vizdoom_battle.evaluation import evaluate
from vizdoom_battle.match_config import MatchConfig
from vizdoom_battle.ownership import atomic_json, process_identity
from vizdoom_battle.transport import AgentListener
from vizdoom_battle.web_human_agent import FRAME_HEADER, INPUT_HEADER

MODES = ("normal", "silence", "inactive", "disconnect", "agent_kill", "worker_kill",
         "unavailable", "startup_timeout", "wall_timeout")


def kill_owned(record: Path) -> None:
    identity = json.loads(record.read_text())
    pidfd = os.pidfd_open(identity["pid"])
    try:
        assert process_identity(identity["pid"]) == identity
        signal.pidfd_send_signal(pidfd, signal.SIGKILL)
    finally:
        os.close(pidfd)


def process_gone(identity: dict) -> bool:
    pid = identity["pid"]
    if process_identity(pid) != identity:
        return True
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] == "Z"
    except FileNotFoundError:
        return True


def fake_gateway(listener, mode, state, wall_fault):
    frames = sent = 0
    last_tic = -1
    killed = False
    with listener.accept().socket as peer, peer.makefile("rb") as stream:
        peer.settimeout(25)
        while header := stream.read(FRAME_HEADER.size):
            if len(header) != FRAME_HEADER.size:
                break  # Shutdown may cut off one in-flight frame.
            magic, tic, width, height, size = FRAME_HEADER.unpack(header)
            assert (magic, width, height, size) == (b"WHF1", 640, 480, 640 * 480 * 3)
            assert tic > last_tic
            if len(stream.read(size)) != size:
                break
            frames += 1
            last_tic = tic
            if frames == 12:
                if mode == "disconnect":
                    break
                if mode in ("agent_kill", "worker_kill"):
                    filename = "human-process.json" if mode == "agent_kill" else "worker.json"
                    kill_owned(next((state / "jobs").glob(f"*/{filename}")))
                    killed = True
                if mode == "wall_timeout":
                    wall_fault.set()
            # Keep the peer connected until the killed process closes its side.
            if killed or (mode == "silence" and sent):
                continue
            active = mode != "inactive" or frames <= 12
            data = json.dumps({"seq": sent, "sent_ns": time.monotonic_ns(), "active": active,
                               "keys": ["d"] if active else [], "attack": active,
                               "dx": (12 if sent % 2 else -12) if active else 0,
                               "weapon": 3 if sent == 0 else 0}).encode()
            try:
                peer.sendall(INPUT_HEADER.pack(len(data)) + data)
            except (BrokenPipeError, ConnectionResetError):
                break
            sent += 1
    return {"frames": frames, "last_tic": last_tic, "input_messages": sent}


def verify(raw, gateway, mode, job):
    for cleanup in (raw.get("runtime"), raw.get("recovery")):
        if cleanup is not None:
            assert cleanup["containers_remaining"] == cleanup["filesystem_remaining"] == [], cleanup
    if raw.get("cleanup"):
        assert raw["cleanup"]["workers_alive"] == raw["cleanup"]["owned_ipc_remaining"] == []
        assert raw["cleanup"]["engines_alive"] == {}
    if job:
        for record in ("worker.json", "human-process.json"):
            assert process_gone(json.loads((job / record).read_text())), record
        labels = json.loads((job / "ownership.json").read_text())["labels"]
        filters = [arg for key, value in labels.items() for arg in ("--filter", f"label={key}={value}")]
        assert not sandbox.docker("ps", "-aq", *filters)
        assert not (job / "resources").exists()
    human = raw.get("human")
    if human:
        assert not human["alive"] and not human.get("ipc_thread_alive")
    if mode == "normal":
        assert raw["completed"] and raw["reason"] == "time_limit"
        assert raw["game_tics"] == raw["decisions"] == human["actions"] == 8400
        assert raw["invalid_actions"] == [0, 0] and human["exitcode"] == 0
        assert human["nonzero_actions"] > 8000 and gateway["frames"] > 8000
        assert 34 <= raw["pacing"]["game_tics_per_second"] <= 35.1
        return
    assert not raw["completed"] and raw.get("winner_slot") is None
    assert raw["reason"] == {"worker_kill": "worker_crash", "startup_timeout": "setup_error",
                             "wall_timeout": "wall_timeout"}.get(mode, "agent_error"), raw
    if mode == "agent_kill":
        assert human["exitcode"] == -signal.SIGKILL
    if mode == "silence":
        assert human["reason"] == "gateway_input_timeout"
        assert 0 < human["nonzero_actions"] < 15 and human["expired_actions"] >= 100
    if mode == "inactive":
        assert human["reason"] == "gateway_input_timeout"
        assert 0 < human["nonzero_actions"] <= 14
        assert gateway["input_messages"] > 150
    if mode in ("disconnect", "unavailable"):
        expected = "gateway_disconnected" if mode == "disconnect" else "gateway_unavailable"
        assert human["reason"] == expected
    if mode == "startup_timeout":
        assert raw["failure_class"] == "startup_timeout" and gateway["frames"] == 0
    if mode == "wall_timeout":
        assert len(raw["runtime"]["verified_containers"]) == 2
        assert human["exitcode"] != 0 and gateway["frames"] >= 12


def run_case(args, mode):
    match = MatchConfig.model_validate({
        "match_id": "web-human-validation-" + mode.replace("_", "-"),
        "game_profile": {"id": "duel-human-vs-ai", "version": "1.0.0"},
        "seed": 42,
        "participants": [
            {"slot": 0, "id": "prepared-ai", "kind": "ai", "image": args.ai_image},
            {"slot": 1, "id": "human", "kind": "human"},
        ],
        "sandbox_policy": {"id": "default-cpu", "version": "1.0.0"},
    })
    with tempfile.TemporaryDirectory(prefix="vz48-") as temp:
        root = Path(temp)
        state = root / "state"
        policy = sandbox.SandboxPolicy(wall_seconds=300, startup_seconds=2 if mode == "startup_timeout" else 60)
        if mode == "unavailable":
            # The endpoint passes metadata checks but has no listening process.
            path = root / "stale.sock"
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as endpoint:
                endpoint.bind(str(path))
                path.chmod(0o600)
            result = evaluate(match, assets=args.assets, server_image=args.server_image, state_dir=state,
                              web_human_socket=path, policy=policy)[match.match_id]
            assert result.outcome == "aborted"
            gateway = {"frames": 0, "input_messages": 0}
        else:
            wall_fault = threading.Event()
            with AgentListener(root / "gateway", 20) as listener, ThreadPoolExecutor() as pool:
                fake = pool.submit(fake_gateway, listener, mode, state, wall_fault)
                if mode in ("startup_timeout", "wall_timeout"):
                    clock = sandbox.time
                    if mode == "wall_timeout":
                        # Advance only the Runtime deadline after live frames, without a 300s hang.
                        sandbox.time = SimpleNamespace(
                            monotonic=lambda: time.monotonic() + (301 if wall_fault.is_set() else 0),
                            sleep=time.sleep)
                    command = {0: ["-c", "from time import sleep; sleep(20)"]} if mode == "startup_timeout" else None
                    try:
                        raw = sandbox.run_match(match, args.assets, args.server_image, policy=policy,
                                                web_human_socket=listener.path, agent_commands=command)
                    finally:
                        sandbox.time = clock
                else:
                    result = evaluate(match, assets=args.assets, server_image=args.server_image, state_dir=state,
                                      web_human_socket=listener.path, policy=policy)[match.match_id]
                    assert (result.outcome == "aborted") == (mode != "normal")
                gateway = fake.result(timeout=25)
            assert not listener.path.exists()
        job = next((state / "jobs").glob("*"), None)
        if job:
            raw = json.loads((job / "result.json").read_text())
        atomic_json(args.output / f"{mode}.json", {"result": raw, "fake_gateway": gateway})
        verify(raw, gateway, mode, job)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--assets", type=Path, required=True)
    parser.add_argument("--server-image", required=True)
    parser.add_argument("--ai-image", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--modes", nargs="+", choices=MODES, default=MODES)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    atomic_json(args.output / "run.json", {
        "revision": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
        "source_sha256": {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                          for p in Path("src/vizdoom_battle").glob("*.py")},
        "assets_sha256": {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in args.assets.iterdir()
                          if p.is_file()},
        "server_image": sandbox.docker("image", "inspect", "--format", "{{.Id}}", args.server_image),
        "ai_image": sandbox.docker("image", "inspect", "--format", "{{.Id}}", args.ai_image),
        "modes": args.modes, "seed": 42})
    completed = []
    for mode in args.modes:
        atomic_json(args.output / "status.json", {"state": "running", "phase": mode, "completed": completed})
        print(f"validating {mode}", flush=True)
        try:
            run_case(args, mode)
        except Exception:
            atomic_json(args.output / "status.json", {"state": "failed", "phase": mode, "completed": completed})
            raise
        completed.append(mode)
    atomic_json(args.output / "status.json", {"state": "succeeded", "completed": completed})
    print("passed:", ", ".join(completed), flush=True)


if __name__ == "__main__":
    main()

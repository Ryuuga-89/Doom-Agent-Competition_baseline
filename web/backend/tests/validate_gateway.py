"""K12 acceptance campaign with a Fake Frontend, real Web Human Agent and Docker."""

import argparse
import asyncio
from contextlib import AsyncExitStack
from io import BytesIO
import json
import os
from pathlib import Path
from secrets import token_hex
import signal
import socket
import subprocess
import sys
import tempfile
from time import monotonic
from urllib.request import urlopen

from PIL import Image

from fake_frontend import Frontend, state
from gateway_ipc import MEDIA_HEADER
from websockets.exceptions import ConnectionClosed, InvalidStatus


MODES = ("stop", "inactive", "silence", "disconnect", "agent_kill", "agent_hang", "worker_kill",
         "server_kill", "ai_kill", "artifact_error",
         "battle_worker_kill", "gateway_shutdown", "gateway_kill", "restart_recovery", "reconnect", "normal")
BACKEND = Path(__file__).resolve().parents[1]


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True, timeout=20).strip()


def read(path):
    return json.loads(path.read_text())


def proc(pid):
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        if fields[0] != "Z":
            return fields[19], (int(fields[11]) + int(fields[12])) / os.sysconf("SC_CLK_TCK"), int(fields[21]) * os.sysconf("SC_PAGE_SIZE")
    except FileNotFoundError:
        pass


def verified_signal(identity, sig=signal.SIGKILL):
    pid = identity["pid"]
    with_pidfd = os.pidfd_open(pid)
    try:
        assert proc(pid)[0] == identity["start"], identity
        assert Path(f"/proc/{pid}").stat().st_uid == os.getuid()
        signal.pidfd_send_signal(with_pidfd, sig)
    finally:
        os.close(with_pidfd)


def host_worker(gateway, directory):
    children = subprocess.check_output(["ps", "-o", "pid=", "--ppid", str(gateway.pid)], text=True).split()
    for child in map(int, children):
        command = Path(f"/proc/{child}/cmdline").read_bytes().split(b"\0")
        if os.fsencode(BACKEND / "worker.py") in command and os.fsencode(directory) in command:
            return {"pid": child, "start": proc(child)[0]}
    raise AssertionError("Gateway worker missing")


def percentiles(samples):
    sorted_samples = sorted(samples)
    return {f"p{n}": round(sorted_samples[(len(sorted_samples) - 1) * n // 100], 3) for n in (50, 95)}


async def poll(check, timeout):
    async with asyncio.timeout(timeout):
        while not (value := await check()):
            await asyncio.sleep(0.1)
        return value


async def validate(args, mode, root, output):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    frontend = Frontend(port)
    key = token_hex(32)
    credentials = {key}
    key_path = root / "key"
    key_path.write_text(key)
    key_path.chmod(0o600)
    agents = root / "agents.json"
    agents.write_text(json.dumps({"random": args.ai_image}))
    state_dir = root / "s"
    command = [sys.executable, str(BACKEND / "gateway.py"), "--port", str(port),
               "--state-dir", str(state_dir), "--operator-key-file", str(key_path),
               "--assets", str(args.assets), "--server-image", args.server_image, "--agents-file", str(agents)]

    async def gateway_process(log):
        return await asyncio.create_subprocess_exec(*command, stdout=log, stderr=log)

    async def ready():
        try:
            return (await frontend.http("GET", "/api/agents"))[0] == 401
        except OSError:
            return False

    with (output / "gateway.log").open("wb") as log:
        gateway = await gateway_process(log)
        try:
            await poll(ready, 10)
            sockets = subprocess.check_output(["ss", "-H", "-ltn", f"sport = :{port}"], text=True).splitlines()
            assert len(sockets) == 1 and sockets[0].split()[3] == frontend.host, sockets
            await frontend.session(key)
            credentials.add(frontend.cookie.split("=", 1)[1])
            if mode == "stop":
                old_cookie = frontend.cookie
                await frontend.session(key)
                credentials.add(frontend.cookie.split("=", 1)[1])
                assert (await frontend.http("GET", "/api/agents", headers={"Origin": "null"}))[0] == 403
                assert (await frontend.http("GET", "/api/agents", headers={"Cookie": old_cookie}))[0] == 401
                assert (await frontend.http("GET", "/api/agents"))[2] == {"agents": [{"id": "random"}]}
                index = BACKEND.parent / "frontend/dist/index.html"
                if index.is_file():
                    with urlopen(frontend.origin, timeout=5) as page:
                        assert page.read() == index.read_bytes()
            match_id = await frontend.start()
            directory = state_dir / match_id
            job = None
            async with AsyncExitStack() as stack:
                control = await stack.enter_async_context(frontend.ws(match_id, "control"))
                media = await stack.enter_async_context(frontend.ws(match_id, "frames"))
                generation = json.loads(await control.recv())["generation"]
                if mode == "stop":
                    status, _, _ = await frontend.http("POST", "/api/matches",
                                                       body='{"agent_id":"random","seed":1}')
                    assert status == 409
                    for options in ({}, {"origin": "https://other.example"}, {"cookie": old_cookie}):
                        try:
                            async with frontend.ws(match_id, "control", **options):
                                raise AssertionError("invalid control connection was accepted")
                        except InvalidStatus as exc:
                            assert exc.response.status_code == 403
                first_frame = asyncio.Event()
                frame_times = []
                bytes_received = 0

                async def media_loop():
                    nonlocal bytes_received
                    previous = -1
                    try:
                        while True:
                            await media.send(f"next {previous}")
                            packet = await media.recv()
                            tic, = MEDIA_HEADER.unpack_from(packet)
                            assert tic > previous
                            with Image.open(BytesIO(packet[MEDIA_HEADER.size:])) as image:
                                assert (image.format, image.size) == ("JPEG", (640, 480))
                                image.load()
                            previous = tic
                            bytes_received += len(packet)
                            frame_times.append(monotonic())
                            first_frame.set()
                            if len(frame_times) == 1:
                                await asyncio.sleep(0.25)  # Exercise replacement under media backpressure.
                    except ConnectionClosed:
                        return

                media_task = asyncio.create_task(media_loop())
                started = monotonic()
                delays = []
                round_trip = []
                usage = {}
                sample_at = 0
                forwarded = 0
                try:
                    await asyncio.wait_for(first_frame.wait(), 65)
                    job, = (directory / "b/jobs").iterdir()
                    labels = read(job / "ownership.json")["labels"]
                    filters = [item for k, v in labels.items() for item in ("--filter", f"label={k}={v}")]
                    worker = host_worker(gateway, directory)
                    human = read(job / "human-process.json")
                    battle_worker = read(job / "worker.json")
                    processes = {"gateway": gateway.pid, "gateway_worker": worker["pid"],
                                 "battle_worker": battle_worker["pid"], "human": human["pid"]}
                    assert (await frontend.http("GET", f"/api/matches/{match_id}"))[2]["status"] == "running"
                    started = monotonic()
                    next_progress = started + 60
                    seq = 0
                    fault_at = None
                    status_reader_times = []

                    async def status_reader():
                        while True:
                            before = monotonic()
                            code, _, _ = await frontend.http("GET", f"/api/matches/{match_id}")
                            assert code == 200
                            status_reader_times.append((monotonic() - before) * 1000)
                            await asyncio.sleep(1)

                    async with asyncio.TaskGroup() as tasks:
                        status_task = tasks.create_task(status_reader()) if mode == "normal" else None
                        try:
                            while True:
                                now = monotonic()
                                if mode == "normal" and now >= next_progress:
                                    print(f"normal {now - started:.0f}s {len(frame_times)} JPEG frames", flush=True)
                                    next_progress += 60
                                if media_task.done():
                                    media_task.result()
                                if now >= sample_at:
                                    for name, pid in processes.items():
                                        if sample := proc(pid):
                                            usage.setdefault(name, []).append((now, *sample[1:]))
                                    sample_at = now + 1
                                if mode != "normal" and fault_at is None and now - started >= 0.6:
                                    fault_at = now
                                    if mode == "stop":
                                        assert (await frontend.http("POST", f"/api/matches/{match_id}/stop"))[0] == 202
                                        break
                                    if mode == "disconnect":
                                        await control.close()
                                        break
                                    if mode == "silence":
                                        break
                                    if mode == "agent_kill":
                                        verified_signal(human)
                                        break
                                    if mode == "agent_hang":
                                        verified_signal(human, signal.SIGSTOP)
                                        break
                                    if mode in {"server_kill", "ai_kill"}:
                                        suffix = "-server" if mode == "server_kill" else "-a"
                                        owned = docker("ps", "--no-trunc", "--format", "{{.ID}} {{.Names}}", *filters)
                                        target, = [line.split()[0] for line in owned.splitlines()
                                                   if line.split()[1].endswith(suffix)]
                                        docker("kill", target)
                                        break
                                    if mode == "artifact_error":
                                        # Fail publication while retaining the private ownership records.
                                        (directory / "web-result.json").mkdir()
                                        assert (await frontend.http("POST", f"/api/matches/{match_id}/stop"))[0] == 202
                                        break
                                    if mode == "worker_kill":
                                        verified_signal(worker)
                                        break
                                    if mode == "battle_worker_kill":
                                        verified_signal(battle_worker)
                                        break
                                    if mode.startswith("gateway_") or mode == "restart_recovery":
                                        gateway.send_signal(signal.SIGTERM if mode == "gateway_shutdown" else signal.SIGKILL)
                                        if mode == "restart_recovery":
                                            verified_signal(worker)
                                        break
                                    if mode == "reconnect":
                                        await control.close()
                                        await asyncio.sleep(0.25)
                                        control = await stack.enter_async_context(frontend.ws(match_id, "control"))
                                        new_generation = json.loads(await control.recv())["generation"]
                                        assert new_generation == generation + 1
                                        generation, seq = new_generation, 0
                                if mode == "reconnect" and fault_at and now - fault_at > 6:
                                    assert (await frontend.http("POST", f"/api/matches/{match_id}/stop"))[0] == 202
                                    break
                                seq += 1
                                active = fault_at is None or mode == "reconnect"
                                moving = active and (fault_at is None or now - fault_at > 5.4)
                                before = monotonic()
                                try:
                                    await control.send(state(generation, seq, active=active, keys=["d"] if moving else [],
                                                             attack=moving, dx=(-12 if seq % 2 else 12) if moving else 0,
                                                             weapon=3 if seq == 1 and moving else 0))
                                    response = json.loads(await asyncio.wait_for(control.recv(), 2))
                                except ConnectionClosed:
                                    break
                                assert response["seq"] == seq
                                if response["forwarded"]:
                                    forwarded += 1
                                    delays.append(response["process_ms"])
                                    round_trip.append((monotonic() - before) * 1000)
                                assert monotonic() - started < 320
                                await asyncio.sleep(max(0, 1 / 35 - (monotonic() - before)))
                        finally:
                            if status_task:
                                status_task.cancel()

                    async def terminal():
                        status, _, reply = await frontend.http("GET", f"/api/matches/{match_id}")
                        assert status == 200, status
                        return reply if reply["status"] in {"aborted", "completed", "cleanup_error"} else None

                    if mode.startswith("gateway_") or mode == "restart_recovery":
                        await asyncio.wait_for(gateway.wait(), 45)
                        async def recovered():
                            return (directory / "web-result.json").exists() and not (directory / "g.sock").exists()
                        # For SIGKILL, confirm automatic cleanup before restarting the Gateway.
                        if mode != "restart_recovery":
                            await poll(recovered, 45)
                        else:
                            assert not (directory / "web-result.json").exists(), "restart did not need to recover the result"
                        gateway = await gateway_process(log)
                        await poll(ready, 10)
                        assert (await frontend.http("GET", f"/api/matches/{match_id}"))[0] == 401
                        await frontend.session(key)
                        credentials.add(frontend.cookie.split("=", 1)[1])
                    summary = await poll(terminal, 45)
                    finished = monotonic()
                    restart_seconds = None
                    if mode == "artifact_error":
                        assert summary["status"] == "cleanup_error" and summary["result"] is None, summary
                        assert (await frontend.http("POST", "/api/matches",
                                                    body='{"agent_id":"random","seed":1}'))[0] == 503
                        assert not docker("ps", "-aq", *filters)
                        assert not (job / "resources").exists() and not (directory / "g.sock").exists()
                        (directory / "web-result.json").rmdir()
                        gateway.terminate()
                        await asyncio.wait_for(gateway.wait(), 45)
                        restart_at = monotonic()
                        gateway = await gateway_process(log)
                        await poll(ready, 10)
                        await frontend.session(key)
                        credentials.add(frontend.cookie.split("=", 1)[1])
                        summary = await poll(terminal, 45)
                        assert summary["status"] == "aborted", summary
                        restart_seconds = round(monotonic() - restart_at, 3)
                finally:
                    media_task.cancel()
                    await asyncio.gather(media_task, return_exceptions=True)

            raw = read(job / "result.json")
            assert "Fatal Python error" not in (directory / "gateway-worker.log").read_text()
            assert summary["result"]["cleanup"]["verified"], summary
            result = summary["result"]
            assert str(root) not in json.dumps(result)
            outputs = [json.dumps(summary), (output / "gateway.log").read_text(),
                       (directory / "gateway-worker.log").read_text(), (job / "result.json").read_text()]
            assert not any(secret in text for secret in credentials for text in outputs), "credential in audit output"
            telemetry = raw.get("human") or {}
            assert not docker("ps", "-aq", *filters)
            assert not (job / "resources").exists() and not (directory / "g.sock").exists()
            for identity in (worker, battle_worker, human):
                current = proc(identity["pid"])
                assert current is None or current[0] != identity["start"], identity
            if raw.get("cleanup"):
                for key in ("workers_alive", "owned_ipc_remaining", "engines_alive"):
                    assert not raw["cleanup"][key], raw["cleanup"]
            assert 0 < forwarded and len(frame_times) > 1
            if mode == "normal":
                assert summary["status"] == "completed" and result["reason"] == "time_limit", result
                assert result["game_tics"] == result["decisions"] == telemetry["actions"] == 8400
                assert result["invalid_actions"] == [0, 0] and telemetry["exitcode"] == 0
                assert telemetry["nonzero_actions"] > 8000 and len(frame_times) > 8000
                assert summary["media"]["replaced_frames"] > 0
                assert 34 <= result["pacing"]["game_tics_per_second"] <= 35.1
                assert max(status_reader_times) < 500
            else:
                assert summary["status"] == "aborted" and result["winner_slot"] is None, result
                assert fault_at is not None and finished - fault_at < 25
            if mode in {"inactive", "silence", "disconnect"}:
                assert result["reason"] == "agent_error", result
                assert telemetry["reason"] == "gateway_input_timeout", telemetry
                assert 0 < telemetry["nonzero_actions"] <= (40 if mode == "silence" else 32), telemetry
                assert telemetry["actions"] - telemetry["nonzero_actions"] >= 140, telemetry
                assert 4.5 <= finished - fault_at < 10
                if mode == "inactive":
                    assert forwarded > 150
            if mode == "agent_kill":
                assert result["reason"] == "agent_error" and telemetry["exitcode"] == -signal.SIGKILL
            if mode == "agent_hang":
                assert result["reason"] == "agent_timeout" and telemetry["exitcode"] == -signal.SIGKILL
            if mode == "server_kill":
                assert result["failure_class"] == "server_crash", result
            if mode == "ai_kill":
                assert result["reason"] == "agent_error", result
            if mode in {"worker_kill", "battle_worker_kill"}:
                assert result["reason"] == "worker_crash", result
            if mode == "stop":
                assert summary["stop_reason"] == "operator_stop"
            if mode == "gateway_shutdown":
                assert summary["stop_reason"] == "gateway_shutdown"
            if mode == "reconnect":
                assert summary["stop_reason"] == "operator_stop"
                assert telemetry["actions"] > 200 and 25 < telemetry["nonzero_actions"] < 70, telemetry

            elapsed_media = frame_times[-1] - frame_times[0]
            measurements = {name: {"peak_rss_mib": round(max(row[2] for row in samples) / 2**20, 2),
                                   "mean_cpu_percent_one_core": round(
                                       100 * (samples[-1][1] - samples[0][1]) / (samples[-1][0] - samples[0][0]), 2
                                   ) if len(samples) > 1 else None}
                            for name, samples in usage.items()}
            return {"status": "PASS", "api": summary, "received_frames": len(frame_times),
                    "jpeg_bytes_with_header": bytes_received, "fps": round((len(frame_times) - 1) / elapsed_media, 2),
                    "mibit_per_second": round(bytes_received * 8 / 2**20 / elapsed_media, 3),
                    "forwarded_inputs": forwarded, "input_process_ms": percentiles(delays),
                    "input_rtt_ms": percentiles(round_trip), "http_status_ms": percentiles(status_reader_times) if status_reader_times else {},
                    "human": {key: value for key, value in telemetry.items() if key != "log_tail"},
                    "host_process_usage": measurements, "fault_to_terminal_seconds": round(finished - fault_at, 3) if fault_at else None,
                    "artifact_restart_to_terminal_seconds": restart_seconds,
                    "cleanup": {"matched_containers": 0, "ipc_remaining": False, "owned_processes_alive": 0}}
        finally:
            if gateway.returncode is None:
                gateway.terminate()
                await asyncio.wait_for(gateway.wait(), 50)
            if state_dir.exists():
                subprocess.run(["cp", "-a", str(state_dir), str(output / "state")], check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--assets", type=Path, required=True)
    parser.add_argument("--server-image", required=True)
    parser.add_argument("--ai-image", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--mode", action="append", choices=MODES)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    modes = args.mode or MODES
    sentinel = docker("run", "-d", "--pull", "never", "--network", "none", "alpine:3.20", "sleep", "900")
    guard = subprocess.Popen(["sleep", "900"])
    try:
        summary = {}
        for mode in modes:
            print(f"{mode} RUNNING", flush=True)
            output = args.output / mode
            output.mkdir()
            with tempfile.TemporaryDirectory(prefix="v49-", dir="/tmp") as temp:
                result = asyncio.run(validate(args, mode, Path(temp), output))
            assert docker("inspect", "-f", "{{.State.Running}}", sentinel) == "true" and guard.poll() is None
            result["cleanup"]["unrelated_container_and_process_preserved"] = True
            (output / "result.json").write_text(json.dumps(result, indent=2))
            summary[mode] = "PASS"
            pending = args.output / "status.pending"
            pending.write_text(json.dumps(summary, indent=2))
            pending.replace(args.output / "status.json")
            print(f"{mode} PASS", flush=True)
    finally:
        try:
            docker("rm", "-f", "--volumes", sentinel)
        finally:
            guard.terminate()
            guard.wait(timeout=5)


if __name__ == "__main__":
    main()

"""Run the built Frontend with Chromium, the real Gateway, and prepared Docker images."""

import argparse
import asyncio
import json
import os
from pathlib import Path
from secrets import token_hex
import socket
import subprocess
import sys
import tempfile
from time import monotonic, monotonic_ns

from validate_gateway import BACKEND, docker, host_worker, poll, proc, read
from fake_frontend import Frontend


async def measure_processes(processes, samples):
    while True:
        now = monotonic()
        for name, pid in processes.items():
            if sample := proc(pid):
                samples.setdefault(name, []).append((now, *sample[1:]))
        await asyncio.sleep(0.5)


def process_summary(samples):
    return {
        name: {"peak_rss_mib": round(max(row[2] for row in rows) / 2**20, 2),
               "mean_cpu_percent_one_core": round(
                   100 * (rows[-1][1] - rows[0][1]) / (rows[-1][0] - rows[0][0]), 2
               ) if len(rows) > 1 else None}
        for name, rows in samples.items()
    }


async def validate(args, root):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    frontend = Frontend(port)
    key_path = root / "key"
    key_path.touch(mode=0o600)
    key_path.write_text(token_hex(32))
    agents = root / "agents.json"
    agents.write_text(json.dumps({"random": args.ai_image, "opponent": args.ai_image}))
    state = root / "s"
    script = BACKEND.parent / "frontend/tests/browser-smoke.mjs"
    entry = Path(__file__).with_name("profile_gateway.py").resolve() if args.timing else BACKEND / "gateway.py"
    env = os.environ | ({"VIZDOOM_WEB_HUMAN_AUDIT_TIMING": "1"} if args.timing else {})

    with (args.output / "gateway.log").open("wb") as log:
        gateway = await asyncio.create_subprocess_exec(
            sys.executable, str(entry), "--port", str(port),
            "--state-dir", str(state), "--operator-key-file", str(key_path),
            "--assets", str(args.assets.resolve()), "--server-image", args.server_image, "--agents-file", str(agents),
            stdout=log, stderr=log, env=env,
        )

        async def ready():
            try:
                return (await frontend.http("GET", "/api/agents"))[0] == 401
            except OSError:
                return False

        browser = None
        matches = {}
        started = monotonic()
        try:
            await poll(ready, 10)
            sockets = subprocess.check_output(["ss", "-H", "-ltn", f"sport = :{port}"], text=True).splitlines()
            assert len(sockets) == 1 and sockets[0].split()[3] == frontend.host, sockets
            browser = await asyncio.create_subprocess_exec(
                "node", str(script), f"{frontend.origin}/", str(key_path), args.mode, "profile" if args.timing else "",
                stdout=asyncio.subprocess.PIPE, limit=4 * 1024 * 1024,
            )
            async with asyncio.timeout(420):
                async for line in browser.stdout:
                    noticed = monotonic_ns()
                    event = json.loads(line)
                    if "running" in event:
                        match_id = event["running"]
                        directory = state / match_id
                        job, = (directory / "b/jobs").iterdir()
                        identities = [host_worker(gateway, directory),
                                      read(job / "worker.json"), read(job / "human-process.json")]
                        usage = {}
                        monitor = None
                        if args.timing:
                            processes = dict(zip(("gateway", "gateway_worker", "battle_worker", "human"),
                                                 (gateway.pid, *(identity["pid"] for identity in identities)), strict=True))
                            monitor = asyncio.create_task(measure_processes(processes, usage))
                        matches[match_id] = directory, job, identities, monitor, usage
                        print(f"{match_id} running ({monotonic() - started:.1f}s)", flush=True)
                        continue
                    summary = event["verified"]["api"]
                    directory, job, identities, monitor, usage = matches.pop(summary["id"])
                    if monitor is not None:
                        monitor.cancel()
                        await asyncio.gather(monitor, return_exceptions=True)
                        event["host_process_usage"] = process_summary(usage)
                    assert summary["result"] == read(directory / "web-result.json")
                    raw = read(job / "result.json")
                    if args.timing:
                        assert "timing" not in summary["result"]["resources"]["human"]
                    if args.timing and (timing := (raw.get("human") or {}).get("timing")):
                        event["last_sample_to_browser_terminal_ms"] = (noticed - timing[-1][-1]) / 1e6
                    for field in ("workers_alive", "engines_alive", "owned_ipc_remaining"):
                        assert not (raw.get("cleanup") or {}).get(field), raw["cleanup"]
                    labels = read(job / "ownership.json")["labels"]
                    filters = [item for key, value in labels.items() for item in ("--filter", f"label={key}={value}")]
                    assert not docker("ps", "-aq", *filters)
                    assert not (job / "resources").exists() and not (directory / "g.sock").exists()
                    for identity in identities:
                        current = proc(identity["pid"])
                        assert current is None or current[0] != identity["start"], identity
                    event["cleanup"] = {"containers": 0, "sockets": 0, "processes": 0}
                    event["elapsed_seconds"] = round(monotonic() - started, 2)
                    (args.output / f"{summary['id']}.json").write_text(json.dumps(event, indent=2) + "\n")
                    print(f"{summary['id']} {summary['status']} verified ({event['elapsed_seconds']}s)", flush=True)
                assert await browser.wait() == 0, "browser failed"
            assert not matches
        finally:
            monitors = [match[3] for match in matches.values() if match[3] is not None]
            for monitor in monitors:
                monitor.cancel()
            await asyncio.gather(*monitors, return_exceptions=True)
            if browser and browser.returncode is None:
                browser.terminate()
                await browser.wait()
            if gateway.returncode is None:
                gateway.terminate()
                await asyncio.wait_for(gateway.wait(), 50)
            if state.exists():
                subprocess.run(["cp", "-a", str(state), str(args.output / "state")], check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--assets", type=Path, required=True)
    parser.add_argument("--server-image", required=True)
    parser.add_argument("--ai-image", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--mode", choices=("smoke", "full", "audit"), default="full")
    parser.add_argument("--timing", action="store_true", help="Sample process usage and private K12 stage timings")
    args = parser.parse_args()
    assert (BACKEND.parent / "frontend/dist/index.html").is_file(), "build the Frontend first"
    args.output.mkdir(parents=True, exist_ok=False)
    with tempfile.TemporaryDirectory(prefix="v50-", dir="/tmp") as temp:
        asyncio.run(validate(args, Path(temp)))
    if args.timing:
        assert (args.output / "state/audit-gateway.json").is_file(), "Gateway timing was not saved"
    (args.output / "status.json").write_text(json.dumps({"mode": args.mode, "status": "PASS"}) + "\n")


if __name__ == "__main__":
    main()

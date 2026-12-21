"""Host process entry point. This script runs in Battle's locked uv environment."""

import argparse
import json
import logging
import os
from pathlib import Path
import signal
import sys
from threading import Event, Thread

from vizdoom_battle.evaluation import evaluate
from vizdoom_battle.match_config import MatchConfig
from vizdoom_battle.orchestrator import recover_all
from vizdoom_battle.ownership import StateLock, atomic_json
from vizdoom_battle.results import formal_result


def publish(directory, result):
    # Keep Runtime diagnostics, host paths and container metadata in private state.
    human = result.resources.get("human") or {}
    resource_keys = ("actions", "nonzero_actions", "expired_actions", "frames_sent",
                     "frames_dropped", "exitcode", "reason")
    recovery = result.cleanup.get("recovery") or {}
    runtime = result.cleanup.get("runtime") or {}
    clean = not any(cleanup.get(key) for cleanup in (recovery, runtime)
                    for key in ("containers_remaining", "filesystem_remaining"))
    public = result.model_dump(mode="json", exclude={
        "resources", "cleanup", "failure", "recording", "provenance", "reproducibility",
    })
    public.update(resources={"human": {key: human[key] for key in resource_keys if key in human}},
                  cleanup={"verified": clean}, failure=None, recording={}, provenance={}, reproducibility={})
    atomic_json(directory / "web-result.json", public)


def recover(directory, match, reason):
    root = directory / "b"
    with StateLock(root):
        recovered = recover_all(root)
        jobs = list(recovered)
        if jobs:
            assert len(jobs) == 1
            raw = json.loads((root / "jobs" / jobs[0] / "result.json").read_text())
            if not raw["completed"] and reason == "worker_crash":
                raw.update(reason=reason, failure_class="worker_crash")
            elif raw["reason"] == "orchestrator_restart":
                raw["reason"] = reason
            # Successful recovery is the latest cleanup evidence.
            if raw.get("runtime"):
                raw["runtime"].update(containers_remaining=[], filesystem_remaining=[])
        else:
            raw = {"completed": False, "reason": reason, "failure_class": "interrupted"}
        publish(directory, formal_result(match, raw))


def cancel_on_eof(status: Path, done: Event) -> None:
    # A blocked buffered read would hold stdin's lock at interpreter shutdown.
    os.read(sys.stdin.fileno(), 1)
    # run_batch installs SIGTERM before writing its first status file. Until then
    # no job has been admitted. The main thread ignores SIGTERM again on return.
    while not done.is_set():
        if status.exists():
            os.kill(os.getpid(), signal.SIGTERM)
            return
        done.wait(0.02)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--assets", type=Path)
    parser.add_argument("--server-image")
    parser.add_argument("--recover")
    args = parser.parse_args()
    directory = args.directory
    endpoint = directory / "g.sock"
    match = MatchConfig.model_validate_json((directory / "match.json").read_text())
    try:
        if args.recover:
            recover(directory, match, args.recover)
            return
        finished = Event()
        # The Orchestrator installs its cancellation handler only while evaluating.
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        Thread(target=cancel_on_eof, args=(directory / "b" / "status.json", finished),
               daemon=True).start()
        try:
            results = evaluate(match, assets=args.assets, server_image=args.server_image,
                               state_dir=directory / "b", web_human_socket=endpoint)
            publish(directory, results[match.match_id])
        except Exception:
            logging.exception("evaluation failed for %s", match.match_id)
            recover(directory, match, "worker_error")
        finally:
            finished.set()
    finally:
        endpoint.unlink(missing_ok=True)


if __name__ == "__main__":
    main()

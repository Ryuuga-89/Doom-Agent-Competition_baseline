"""Issue #3: seed/解像度/故障の固定検証行列をJSONへ保存する。"""

import argparse
import json
from pathlib import Path

from vizdoom_battle.sync_poc import run_match


def measure(scenario: Path, output: Path) -> None:
    output.mkdir(parents=True, exist_ok=True)
    runs = []
    cases = [
        ("low-42-a", 42, 42, ("160x120", "160x120"), None),
        ("low-42-b", 42, 42, ("160x120", "160x120"), None),
        ("low-42-c", 42, 42, ("160x120", "160x120"), None),
        ("low-43", 43, 43, ("160x120", "160x120"), None),
        ("low-43-b", 43, 43, ("160x120", "160x120"), None),
        ("low-44", 44, 44, ("160x120", "160x120"), None),
        ("low-44-b", 44, 44, ("160x120", "160x120"), None),
        ("join-999", 42, 999, ("160x120", "160x120"), None),
        ("host-999", 999, 42, ("160x120", "160x120"), None),
        ("mixed-42-a", 42, 42, ("160x120", "640x480"), None),
        ("mixed-42-b", 42, 42, ("160x120", "640x480"), None),
        ("mixed-43", 43, 43, ("160x120", "640x480"), None),
        ("stall", 42, 42, ("160x120", "160x120"), "stall"),
        ("exit", 42, 42, ("160x120", "160x120"), "exit"),
        ("init-stall", 42, 42, ("160x120", "160x120"), "init-stall"),
    ]
    for name, seed, join_seed, resolutions, fault in cases:
        result = run_match(scenario, seed=seed, join_seed=join_seed,
                           resolutions=resolutions, ticks=2100,
                           timeout=3 if fault else 20, fault=fault)
        (output / f"{name}.json").write_text(json.dumps(result, indent=2) + "\n")
        row = {key: value for key, value in result.items() if key != "trace"}
        row["name"] = name
        row["steps"] = len(result["trace"])
        row["tic_mismatches"] = sum(a["tic"] != b["tic"] for a, b in result["trace"])
        runs.append(row)
        print(name, result["ok"], result.get("error"), result["elapsed_seconds"], flush=True)
    (output / "summary.json").write_text(json.dumps(runs, indent=2) + "\n")
    expected = all(row["ok"] == (row["config"]["fault"] is None) for row in runs)
    clean = all(not row["cleanup"]["new_ipc_entries"]
                and not row["cleanup"]["workers_alive"]
                and not row["cleanup"]["engines_alive"] for row in runs)
    if not expected or not clean:
        raise SystemExit("Unexpected outcome or cleanup failure; inspect summary.json")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenario", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    measure(args.scenario, args.output)

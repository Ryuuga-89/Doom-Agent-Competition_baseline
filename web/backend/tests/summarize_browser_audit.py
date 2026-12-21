"""Summarize recorded timings without comparing absolute browser and K12 clocks."""

import argparse
import json
from math import ceil
from pathlib import Path
from statistics import mean


def read(path):
    return json.loads(path.read_text())


def stats(values):
    ordered = sorted(values)
    assert ordered and ordered[0] >= 0
    return {"n": len(ordered), "mean": round(mean(ordered), 3),
            "p50": round(ordered[ceil(len(ordered) * .50) - 1], 3),
            "p95": round(ordered[ceil(len(ordered) * .95) - 1], 3),
            "max": round(ordered[-1], 3)}


def summarize(directory):
    event, = [entry for path in directory.glob("*.json") if (entry := read(path)).get("browser")]
    api = event["verified"]["api"]
    match_id = api["id"]
    job, = (directory / "state" / match_id / "b/jobs").iterdir()
    host_frames = read(directory / "state/audit-gateway.json")[0]
    timing = read(job / "result.json")["human"]["timing"]
    agent_frames = {row[0]: row for row in timing}
    frames = [f for f in event["mediaSamples"] if "drawEnd" in f and str(f["tic"]) in host_frames
              and "send_end_ns" in host_frames[str(f["tic"])]]
    matched = [host_frames[str(f["tic"])] for f in frames]

    def host_ms(begin, end):
        return stats((f[end] - f[begin]) / 1e6 for f in matched)

    def browser_ms(begin, end):
        return stats(f[end] - f[begin] for f in frames)

    inputs = [row for row in timing if row[1] is not None]
    echoes = [row for row in event["echoes"] if row["forwarded"]]
    return {
        "id": match_id,
        "game_tics": api["result"]["game_tics"],
        "game_tics_per_second": api["result"]["pacing"].get("game_tics_per_second"),
        "media": api["media"],
        "browser_ui": event["verified"]["metrics"],
        "process_usage": event["host_process_usage"],
        "control_ms": {
            "browser_echo": stats(f["received"] - f["sent"] for f in echoes),
            "gateway_to_ipc_write": stats(f["process_ms"] for f in echoes),
            "gateway_received_to_agent_applied": stats((row[2] - row[1]) / 1e6 for row in inputs),
            "agent_applied_to_action_ready": stats((row[4] - row[2]) / 1e6 for row in inputs),
            "gateway_received_to_action_ready": stats((row[4] - row[1]) / 1e6 for row in inputs),
        },
        "frame_ms": {
            "agent_observation_to_gateway_rgb": stats(
                (host_frames[str(tic)]["rgb_ns"] - row[3]) / 1e6
                for tic, row in agent_frames.items() if str(tic) in host_frames),
            "gateway_rgb_to_encode_start": host_ms("rgb_ns", "encode_begin_ns"),
            "gateway_pull_received_to_encode_start": host_ms("request_ns", "encode_begin_ns"),
            "jpeg_encode_wall": host_ms("encode_begin_ns", "encode_end_ns"),
            "jpeg_encode_cpu": stats(f["encode_cpu_ns"] / 1e6 for f in matched),
            "jpeg_ready_to_ws_send": host_ms("encode_end_ns", "send_begin_ns"),
            "gateway_send_await": host_ms("send_begin_ns", "send_end_ns"),
            "browser_pull_to_jpeg_receive": browser_ms("requestAt", "received"),
            "browser_receive_to_decode_start": browser_ms("received", "decodeBegin"),
            "browser_decode": browser_ms("decodeBegin", "decodeEnd"),
            "browser_decode_end_to_canvas_return": browser_ms("decodeEnd", "drawEnd"),
        },
        "jpeg_bytes": stats(f["bytes"] for f in frames),
        "last_sample_to_browser_terminal_ms": event["last_sample_to_browser_terminal_ms"],
        "cleanup": event["cleanup"],
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    print(json.dumps(summarize(args.directory), indent=2))

"""Run the regular Gateway with sampled K12 timings written only to private state."""

from pathlib import Path
import json
import signal
import sys
from time import monotonic_ns, thread_time_ns

from fastapi import WebSocket

import gateway
from gateway_ipc import MEDIA_HEADER
from web_transport import LatestFrame


def main():
    batches = []
    last_queue = None
    request_ns = None
    offer = LatestFrame.offer
    encode = gateway.encode_frame
    send = WebSocket.send_bytes
    read_text = gateway.read_text

    async def timed_read(ws):
        nonlocal request_ns
        value = await read_text(ws)
        if ws.scope["path"].endswith("/frames") and value and value.startswith("next "):
            request_ns = monotonic_ns()
        return value

    def timed_offer(queue, frame):
        nonlocal last_queue
        if queue is not last_queue:
            batches.append({})
            last_queue = queue
        if frame.tic % 7 == 0:
            batches[-1][frame.tic] = {"rgb_ns": monotonic_ns()}
        offer(queue, frame)

    def timed_encode(frame):
        sample = batches[-1].get(frame.tic) if batches else None
        if sample is None:
            return encode(frame)
        sample.update(request_ns=request_ns, encode_begin_ns=monotonic_ns())
        cpu_start = thread_time_ns()
        payload = encode(frame)
        sample.update(encode_cpu_ns=thread_time_ns() - cpu_start, encode_end_ns=monotonic_ns())
        return payload

    async def timed_send(ws, payload):
        tic, = MEDIA_HEADER.unpack_from(payload)
        sample = batches[-1].get(tic)
        if sample is None:
            await send(ws, payload)
            return
        sample["send_begin_ns"] = monotonic_ns()
        await send(ws, payload)
        sample["send_end_ns"] = monotonic_ns()

    LatestFrame.offer = timed_offer
    gateway.encode_frame = timed_encode
    gateway.read_text = timed_read
    WebSocket.send_bytes = timed_send
    path = Path(sys.argv[sys.argv.index("--state-dir") + 1]) / "audit-gateway.json"
    # Uvicorn re-raises its shutdown signal after restoring the previous handler.
    signal.signal(signal.SIGTERM, lambda *_: None)
    try:
        gateway.main()
    finally:
        if batches:
            path.write_text(json.dumps(batches))


if __name__ == "__main__":
    main()

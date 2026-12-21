"""Loopback-only browser input and JPEG transport PoC."""

import asyncio
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
import re
from struct import Struct
from time import perf_counter
from typing import Annotated, Literal

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.staticfiles import StaticFiles
from PIL import Image, ImageDraw
from pydantic import BaseModel, ConfigDict, Field
import uvicorn

from web_transport import (
    MAX_CONTROL_BYTES, MAX_JPEG_BYTES, LatestFrame, loopback_config, read_text,
)

WIDTH, HEIGHT = 640, 480
FRAME_PERIOD = 1 / 35
FRAME_HEADER = Struct("!QdddI")
DIST = Path(__file__).resolve().parent.parent / "frontend" / "dist"
KEY = Literal[
    "KeyW", "KeyA", "KeyS", "KeyD", "KeyE", "Space", "ShiftLeft", "ShiftRight",
    "Digit1", "Digit2", "Digit3", "Digit4", "Digit5", "Digit6", "Digit7",
]


class Input(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)

    seq: int = Field(ge=1, le=2**53 - 1)
    clientMs: float = Field(ge=0, le=2**53 - 1)
    keys: list[KEY] = Field(max_length=15)
    buttons: list[Annotated[int, Field(ge=0, le=4)]] = Field(max_length=5)
    dx: float = Field(ge=-100_000, le=100_000)
    dy: float = Field(ge=-100_000, le=100_000)
    reset: bool


def test_chart() -> Image.Image:
    image = Image.new("RGB", (WIDTH, HEIGHT), "#111b2b")
    draw = ImageDraw.Draw(image)
    for y in range(HEIGHT):
        draw.line((0, y, WIDTH, y), fill=(15 + y // 24, 24 + y // 12, 41 + y // 8))
    for x in range(0, WIDTH, 32):
        draw.line((x, 0, x, HEIGHT), fill="#374c63")
    for y in range(0, HEIGHT, 32):
        draw.line((0, y, WIDTH, y), fill="#374c63")
    for index, color in enumerate(("#dbeafe", "#5eead4", "#60a5fa", "#a78bfa", "#fb7185", "#fbbf24")):
        x = 32 + index * 96
        draw.rectangle((x, 352, x + 95, 415), fill=color)
    draw.line((304, 240, 336, 240), fill="white", width=2)
    draw.line((320, 224, 320, 256), fill="white", width=2)
    return image


CHART = test_chart()


@dataclass(frozen=True)
class Frame:
    seq: int
    jpeg: bytes
    started_at: float
    encode_ms: float


def make_frame(seq: int) -> Frame:
    started_at = perf_counter()
    image = CHART.copy()
    draw = ImageDraw.Draw(image)
    draw.text((32, 32), f"JPEG TEST CHART 640 x 480 / {seq}", fill="white", font_size=20)
    x = 32 + (seq * 8) % (WIDTH - 64)
    draw.line((x, 80, x, 184), fill="#5eead4", width=4)

    with BytesIO() as output:
        encode_start = perf_counter()
        image.save(output, "JPEG", quality=80)
        encode_ms = (perf_counter() - encode_start) * 1000
        jpeg = output.getvalue()
    if len(jpeg) > MAX_JPEG_BYTES:
        raise RuntimeError("test JPEG exceeded the media size limit")
    return Frame(seq, jpeg, started_at, encode_ms)


async def produce(latest: LatestFrame) -> None:
    loop = asyncio.get_running_loop()
    seq = 1
    while True:
        next_tick = loop.time() + FRAME_PERIOD
        latest.offer(await asyncio.to_thread(make_frame, seq))
        seq += 1
        await asyncio.sleep(max(0, next_tick - loop.time()))


app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


async def accept_loopback(socket: WebSocket) -> bool:
    host = socket.headers.get("host", "")
    if not re.fullmatch(r"(?:127\.0\.0\.1|localhost)(?::[0-9]{1,5})?", host):
        await socket.close()
        return False
    if socket.headers.get("origin") != f"http://{host}":
        await socket.close()
        return False
    await socket.accept()
    return True


@app.websocket("/ws/control")
async def control(socket: WebSocket) -> None:
    if not await accept_loopback(socket):
        return
    seq = 0
    client_ms = 0.0
    previous_send_ms = None
    try:
        while True:
            raw = await read_text(socket)
            received_at = perf_counter()
            if raw is None:
                await socket.close(1003)
                return
            if len(raw.encode("utf-8")) > MAX_CONTROL_BYTES:
                await socket.close(1009)
                return
            try:
                state = Input.model_validate_json(raw)
                if (
                    state.seq != seq + 1
                    or state.clientMs < client_ms
                    or len(set(state.keys)) != len(state.keys)
                    or len(set(state.buttons)) != len(state.buttons)
                    or (state.reset and (state.keys or state.buttons or state.dx or state.dy))
                ):
                    raise ValueError("invalid input state or sequence")
            except ValueError:
                await socket.close(1008)
                return

            seq, client_ms = state.seq, state.clientMs
            response = state.model_dump()
            response["previousSendMs"] = previous_send_ms
            send_at = perf_counter()
            response["processMs"] = (send_at - received_at) * 1000
            await socket.send_json(response)
            previous_send_ms = (perf_counter() - send_at) * 1000
    except WebSocketDisconnect:
        pass


@app.websocket("/ws/frames")
async def frames(socket: WebSocket) -> None:
    if not await accept_loopback(socket):
        return
    latest = LatestFrame()
    seq = 0
    previous_send_ms = 0.0
    next_send = 0.0
    async with asyncio.TaskGroup() as tasks:
        producer = tasks.create_task(produce(latest))
        try:
            while True:
                if await read_text(socket) != f"next {seq}":
                    await socket.close(1008)
                    return
                await asyncio.sleep(max(0, next_send - perf_counter()))
                frame = await latest.take()
                assert frame is not None
                seq = frame.seq
                send_at = perf_counter()
                await socket.send_bytes(
                    FRAME_HEADER.pack(
                        seq, frame.encode_ms, (send_at - frame.started_at) * 1000,
                        previous_send_ms, latest.replaced,
                    ) + frame.jpeg
                )
                previous_send_ms = (perf_counter() - send_at) * 1000
                next_send = send_at + FRAME_PERIOD
        except WebSocketDisconnect:
            pass
        finally:
            producer.cancel()


# Vite can run separately in development before the first build exists.
if DIST.is_dir():
    app.mount("/", StaticFiles(directory=DIST, html=True))


def server_config(**kwargs) -> uvicorn.Config:
    return loopback_config(app, **kwargs)


if __name__ == "__main__":
    uvicorn.Server(server_config(port=8470)).run()

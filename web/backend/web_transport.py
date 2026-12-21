"""Bounded transport helpers shared with the browser PoC."""

import asyncio

from fastapi import WebSocket, WebSocketDisconnect
import uvicorn

MAX_CONTROL_BYTES = 1024
MAX_JPEG_BYTES = 256 * 1024


class LatestFrame[T]:
    """One pending frame. Offering another frame overwrites it."""

    def __init__(self) -> None:
        self.frame: T | None = None
        self.ready = asyncio.Event()
        self.replaced = 0
        self.closed = False

    def offer(self, frame: T) -> None:
        if self.closed:
            return
        if self.frame is not None:
            self.replaced += 1
        self.frame = frame
        self.ready.set()

    async def take(self) -> T | None:
        await self.ready.wait()
        frame = self.frame
        self.frame = None
        if not self.closed:
            self.ready.clear()
        return frame

    def close(self) -> None:
        self.closed = True
        self.frame = None
        self.ready.set()


async def read_text(socket: WebSocket) -> str | None:
    message = await socket.receive()
    if message["type"] == "websocket.disconnect":
        raise WebSocketDisconnect(message["code"])
    return message.get("text")


def loopback_config(app, **kwargs) -> uvicorn.Config:
    return uvicorn.Config(
        app, host="127.0.0.1", ws="websockets", ws_max_size=MAX_CONTROL_BYTES,
        ws_max_queue=1, ws_per_message_deflate=False, proxy_headers=False, **kwargs,
    )

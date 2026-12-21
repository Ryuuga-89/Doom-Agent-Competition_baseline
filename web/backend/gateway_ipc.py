"""Gateway side of the private Web Human Agent IPC."""

import asyncio
from dataclasses import dataclass
from io import BytesIO
import json
import os
from pathlib import Path
import socket
from struct import Struct
from time import monotonic_ns

from PIL import Image

from web_transport import MAX_JPEG_BYTES, LatestFrame

INPUT_HEADER = Struct("!I")
AGENT_FRAME_HEADER = Struct("!4sQHHI")
PEER_CREDENTIALS = Struct("3i")
MEDIA_HEADER = Struct("!Q")
WIDTH, HEIGHT = 640, 480
PLANE = WIDTH * HEIGHT
NEUTRAL = dict(active=False, keys=[], attack=False, dx=0, weapon=0)


@dataclass(frozen=True)
class Frame:
    tic: int
    rgb: bytes


def encode_frame(frame: Frame) -> bytes:
    planes = [Image.frombytes("L", (WIDTH, HEIGHT), frame.rgb[i:i + PLANE])
              for i in range(0, 3 * PLANE, PLANE)]
    with BytesIO() as output:
        Image.merge("RGB", planes).save(output, "JPEG", quality=80)
        if output.tell() > MAX_JPEG_BYTES:
            raise ValueError("encoded frame exceeds JPEG limit")
        return MEDIA_HEADER.pack(frame.tic) + output.getvalue()


class AgentIPC:
    def __init__(self, path: Path):
        self.path = path
        self.frames = LatestFrame[Frame]()
        self.server: asyncio.Server | None = None
        self.peer: asyncio.StreamWriter | None = None
        self.connected = False
        self.stopped = False
        self.seq = 0
        self.raw_received = self.agent_frame_gaps = 0

    async def listen(self) -> None:
        self.server = await asyncio.start_unix_server(
            self.receive_frames, path=self.path, start_serving=False, backlog=1,
        )
        self.path.chmod(0o600)
        await self.server.start_serving()

    async def receive_frames(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            peer = writer.get_extra_info("socket")
            _, uid, _ = PEER_CREDENTIALS.unpack(
                peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, PEER_CREDENTIALS.size))
            if uid != os.getuid() or self.connected or self.stopped:
                return
            self.connected = True
            self.peer = writer
            writer.transport.set_write_buffer_limits(high=0)
            # The private IPC lasts for the match, independent of browser reconnects.
            assert self.server is not None
            self.server.close()
            previous = -1
            while True:
                header = await reader.readexactly(AGENT_FRAME_HEADER.size)
                magic, tic, width, height, size = AGENT_FRAME_HEADER.unpack(header)
                if (magic, width, height, size) != (b"WHF1", WIDTH, HEIGHT, 3 * PLANE) or tic <= previous:
                    return
                frame = Frame(tic, await reader.readexactly(size))
                if previous >= 0:
                    self.agent_frame_gaps += tic - previous - 1
                previous = tic
                self.raw_received += 1
                self.frames.offer(frame)
        except (OSError, asyncio.IncompleteReadError):
            pass
        finally:
            if writer is self.peer:
                self.peer = None
                self.frames.close()
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass

    async def send(self, state: dict, received_ns: int) -> bool:
        peer = self.peer
        if self.stopped or peer is None:
            return False
        data = json.dumps(state | {"seq": self.seq, "sent_ns": received_ns},
                          separators=(",", ":"), allow_nan=False).encode()
        self.seq += 1
        try:
            peer.write(INPUT_HEADER.pack(len(data)) + data)
            async with asyncio.timeout(0.1):
                await peer.drain()
            return True
        except (OSError, TimeoutError):
            self.close()
            return False

    async def neutralize(self) -> None:
        await self.send(NEUTRAL, monotonic_ns())

    def close(self) -> None:
        self.stopped = True
        if self.server:
            self.server.close()
        if self.peer:
            # Drop queued writes. Agent treats EOF as input loss and aborts.
            self.peer.transport.abort()
            self.peer = None
        self.frames.close()
        self.path.unlink(missing_ok=True)

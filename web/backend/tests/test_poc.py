import asyncio
from contextlib import asynccontextmanager
from io import BytesIO
import json
import socket
import unittest

from PIL import Image
import uvicorn
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

from poc import FRAME_HEADER, MAX_CONTROL_BYTES, LatestFrame, make_frame, server_config


def input_state(**fields):
    state = dict(seq=1, clientMs=10.25, keys=[], buttons=[], dx=0, dy=0, reset=False)
    return json.dumps(state | fields)


class FrameTest(unittest.IsolatedAsyncioTestCase):
    async def test_latest_frame_overwrites_pending_frame(self):
        latest = LatestFrame()
        first = make_frame(1)
        newest = make_frame(2)
        latest.offer(first)
        latest.offer(newest)
        self.assertEqual(latest.replaced, 1)
        self.assertIs(await latest.take(), newest)
        self.assertIsNone(latest.frame)
        self.assertFalse(latest.ready.is_set())
        with Image.open(BytesIO(newest.jpeg)) as image:
            self.assertEqual((image.size, image.format), ((640, 480), "JPEG"))


class WebSocketTest(unittest.IsolatedAsyncioTestCase):
    @asynccontextmanager
    async def server(self):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
            server = uvicorn.Server(server_config(port=port, log_level="error"))
            task = asyncio.create_task(server.serve(sockets=[listener]))
            try:
                async with asyncio.timeout(3):
                    while not server.started:
                        await asyncio.sleep(0.01)
                yield f"127.0.0.1:{port}"
            finally:
                server.should_exit = True
                await asyncio.wait_for(task, 3)

    async def test_connection_echo_disconnect_and_fresh_state(self):
        async with self.server() as host:
            for keys, buttons, delta in [(["KeyA"], [0], -17.5), ([], [], 0)]:
                async with connect(f"ws://{host}/ws/control", origin=f"http://{host}") as control:
                    sent = input_state(keys=keys, buttons=buttons, dx=delta, reset=not keys)
                    await control.send(sent)
                    echo = json.loads(await asyncio.wait_for(control.recv(), 1))
                    self.assertEqual(echo.keys() - json.loads(sent).keys(), {"processMs", "previousSendMs"})
                    self.assertDictEqual({key: echo[key] for key in json.loads(sent)}, json.loads(sent))
                    self.assertGreaterEqual(echo["processMs"], 0)
                    self.assertIsNone(echo["previousSendMs"])
                self.assertEqual(control.close_code, 1000)

    async def test_invalid_control_messages(self):
        cases = [
            (b"binary", 1003),
            ("x" * (MAX_CONTROL_BYTES + 1), 1009),
            ("{", 1008),
            (input_state(seq=2), 1008),
            (input_state(seq=True), 1008),
            (input_state(keys=["Shift"]), 1008),
            (input_state(keys=["KeyA", "KeyA"]), 1008),
            (input_state(buttons=[True]), 1008),
            (input_state(dx=float("nan")), 1008),
            (input_state(dx=100_001), 1008),
            (input_state(reset=True, keys=["KeyW"]), 1008),
            (input_state(extra=1), 1008),
        ]
        async with self.server() as host:
            for raw, code in cases:
                with self.subTest(raw=str(raw)[:80]):
                    async with connect(f"ws://{host}/ws/control", origin=f"http://{host}") as control:
                        await control.send(raw)
                        with self.assertRaises(ConnectionClosed) as err:
                            await asyncio.wait_for(control.recv(), 1)
                        self.assertEqual(err.exception.rcvd.code, code)

    async def test_other_origin_rejected(self):
        async with self.server() as host:
            with self.assertRaises(InvalidStatus) as err:
                async with connect(f"ws://{host}/ws/control", origin="https://example.test"):
                    self.fail("foreign origin unexpectedly accepted")
            self.assertEqual(err.exception.response.status_code, 403)

    async def test_stalled_media_replaces_frames_while_control_echoes(self):
        async with self.server() as host:
            async with (
                connect(f"ws://{host}/ws/frames", origin=f"http://{host}") as media,
                connect(f"ws://{host}/ws/control", origin=f"http://{host}") as control,
            ):
                await media.send("next 0")
                first = await asyncio.wait_for(media.recv(), 1)
                first_seq, *_ = FRAME_HEADER.unpack_from(first)
                self.assertTrue(first[FRAME_HEADER.size:].startswith(b"\xff\xd8"))

                # Leave the previous frame unacknowledged. Control must still reply.
                await control.send(input_state(dx=-12))
                echo = json.loads(await asyncio.wait_for(control.recv(), 1))
                self.assertEqual(echo["dx"], -12)
                with self.assertRaises(TimeoutError):
                    await asyncio.wait_for(media.recv(), 0.25)

                await media.send(f"next {first_seq}")
                newest = await asyncio.wait_for(media.recv(), 1)
                newest_seq, _, _, _, replaced = FRAME_HEADER.unpack_from(newest)
                self.assertGreater(newest_seq, first_seq + 1)
                self.assertEqual(replaced, newest_seq - 2)

                await media.send(f"next {first_seq}")
                with self.assertRaises(ConnectionClosed) as err:
                    await asyncio.wait_for(media.recv(), 1)
                self.assertEqual(err.exception.rcvd.code, 1008)
            self.assertEqual(control.close_code, 1000)

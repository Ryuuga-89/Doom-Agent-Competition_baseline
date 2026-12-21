import asyncio
from base64 import b64encode
from contextlib import asynccontextmanager
from io import BytesIO
import json
import os
from pathlib import Path
from secrets import token_hex
import socket
import stat
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from PIL import Image
import uvicorn
from websockets.exceptions import ConnectionClosed, InvalidStatus

from fake_frontend import Frontend, state
from gateway import create_app, server_config
from gateway_ipc import AGENT_FRAME_HEADER, INPUT_HEADER, MEDIA_HEADER, PLANE, AgentIPC
from gateway_runtime import RuntimeConfig
from web_transport import MAX_CONTROL_BYTES


# Only the host evaluation process is stubbed. HTTP, WS and private IPC are real.
STUB = """
import json, pathlib, sys
sys.stdin.buffer.read(1)
directory = pathlib.Path(sys.argv[1])
(directory / 'web-result.json').write_text(json.dumps({'completed': False, 'cleanup': {'verified': True}}))
"""
MATCH = '{"agent_id":"random","seed":42}'


class GatewayTest(unittest.IsolatedAsyncioTestCase):
    @asynccontextmanager
    async def gateway(self, *, session_seconds=3600):
        with tempfile.TemporaryDirectory(prefix="t49-", dir="/tmp") as temp, socket.socket() as listener:
            root = Path(temp)
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
            key = token_hex(32)
            stub = root / "worker.py"
            stub.write_text(STUB)
            config = RuntimeConfig(root / "s", Path(sys.executable), root, "server:test", {"random": "agent:test"})
            app = create_app(config, port=port, operator_key=key, session_seconds=session_seconds)
            server = uvicorn.Server(server_config(app, port=port, log_level="error"))
            with patch("gateway_runtime.WORKER", stub):
                task = asyncio.create_task(server.serve(sockets=[listener]))
                try:
                    async with asyncio.timeout(3):
                        while not server.started:
                            await asyncio.sleep(0.01)
                    yield Frontend(port), key, config.state_dir
                finally:
                    server.should_exit = True
                    await asyncio.wait_for(task, 5)

    @asynccontextmanager
    async def peer(self, root, match):
        path = root / match / "g.sock"
        self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(path.stat().st_uid, os.getuid())
        reader, writer = await asyncio.open_unix_connection(path)

        async def receive():
            async with asyncio.timeout(1):
                size, = INPUT_HEADER.unpack(await reader.readexactly(INPUT_HEADER.size))
                self.assertLessEqual(size, MAX_CONTROL_BYTES)
                return json.loads(await reader.readexactly(size))

        async def send(tic):
            writer.write(AGENT_FRAME_HEADER.pack(b"WHF1", tic, 640, 480, 3 * PLANE)
                         + bytes([200]) * PLANE + bytes([80]) * PLANE + bytes([20]) * PLANE)
            await writer.drain()

        try:
            yield receive, send
        finally:
            writer.close()
            await writer.wait_closed()

    async def rejected_ws(self, frontend, match, channel, **kwargs):
        with self.assertRaises(InvalidStatus) as error:
            async with frontend.ws(match, channel, **kwargs):
                self.fail("WebSocket was accepted")
        self.assertEqual(error.exception.response.status_code, 403)

    async def test_ipc_rejects_a_peer_with_different_uid(self):
        with tempfile.TemporaryDirectory(prefix="t51-", dir="/tmp") as directory:
            ipc = AgentIPC(Path(directory) / "g.sock")
            await ipc.listen()
            try:
                # Keep the actual Unix socket and SO_PEERCRED. Simulate a different expected UID.
                with patch("gateway_ipc.os", SimpleNamespace(getuid=lambda: os.getuid() + 1)):
                    reader, writer = await asyncio.open_unix_connection(ipc.path)
                    try:
                        self.assertEqual(await asyncio.wait_for(reader.read(), 1), b"")
                        self.assertFalse(ipc.connected)
                    finally:
                        writer.close()
                        await writer.wait_closed()
            finally:
                ipc.close()

    async def test_http_auth_origin_allowlist_and_parallel_start(self):
        async with self.gateway() as (web, key, _root):
            self.assertEqual((await web.http("GET", "/api/agents"))[0], 401)
            self.assertEqual((await web.http("POST", "/api/session"))[0], 401)
            self.assertEqual((await web.http("POST", "/api/session", headers={
                "Origin": "http://127.0.0.1:9", "Authorization": f"Bearer {key}",
            }))[0], 403)
            await web.session(key)
            old_cookie = web.cookie
            await web.session(key)
            self.assertNotEqual(old_cookie, web.cookie)
            self.assertEqual((await web.http("GET", "/api/agents", headers={"Cookie": old_cookie}))[0], 401)
            self.assertEqual((await web.http("GET", "/api/agents", headers={"Host": "localhost"}))[0], 403)
            self.assertEqual((await web.http("GET", "/api/agents", headers={"Origin": "null"}))[0], 403)
            status, headers, body = await web.http("GET", "/api/agents")
            self.assertEqual((status, body), (200, {"agents": [{"id": "random"}]}))
            self.assertEqual(headers["cache-control"], "no-store")
            for body in ('{"agent_id":"unknown","seed":0}', '{"agent_id":"random","seed":true}',
                         '{"agent_id":"random","seed":0,"image":"other"}',
                         '{"agent_id":"random","seed":0,"command":["sh"]}',
                         '{"agent_id":"random","seed":0,"state_dir":"/"}'):
                self.assertEqual((await web.http("POST", "/api/matches", body=body))[0], 422)
            self.assertEqual((await web.http("POST", "/api/matches", body=" " * 1025))[0], 413)
            starts = await asyncio.gather(*(web.http("POST", "/api/matches", body=MATCH) for _ in range(2)))
            self.assertEqual(sorted(row[0] for row in starts), [202, 409])
            match = next(row[2]["id"] for row in starts if row[0] == 202)
            self.assertEqual((await web.http("POST", "/api/session", headers={"Authorization": f"Bearer {key}"}))[0], 409)
            self.assertEqual((await web.http("POST", f"/api/matches/{match}/stop", headers={"Cookie": old_cookie}))[0], 401)
            self.assertEqual((await web.http("GET", f"/api/matches/{match}"))[2]["status"], "starting")
            await self.rejected_ws(web, match, "control", cookie=old_cookie)
            await self.rejected_ws(web, match, "control", cookie="")
            await self.rejected_ws(web, match, "control", origin="http://127.0.0.1:9")
            await self.rejected_ws(web, match, "frames", cookie="")
            await self.rejected_ws(web, match, "frames", origin="http://127.0.0.1:9")
            # Use a single wrong Host while keeping a valid origin and Cookie.
            reader, writer = await asyncio.open_connection("127.0.0.1", int(web.host.split(":")[1]))
            try:
                nonce = b64encode(os.urandom(16)).decode()
                writer.write((
                    f"GET /ws/matches/{match}/control HTTP/1.1\r\nHost: localhost\r\n"
                    f"Origin: {web.origin}\r\nCookie: {web.cookie}\r\n"
                    f"Sec-WebSocket-Key: {nonce}\r\nSec-WebSocket-Version: 13\r\n"
                    "Connection: Upgrade\r\nUpgrade: websocket\r\n\r\n"
                ).encode())
                await writer.drain()
                self.assertEqual((await asyncio.wait_for(reader.readline(), 1)).split()[1], b"403")
            finally:
                writer.close()
                await writer.wait_closed()
            self.assertEqual((await web.http("POST", f"/api/matches/{match}/stop"))[0], 202)

    async def test_ipc_input_reset_and_reconnect_generation(self):
        async with self.gateway() as (web, key, root):
            await web.session(key)
            match = await web.start()
            async with self.peer(root, match) as (receive, send):
                await send(0)  # Deliver a frame so the Gateway has already accepted the IPC peer.
                async with web.ws(match, "control") as control:
                    generation = json.loads(await control.recv())["generation"]
                    await self.rejected_ws(web, match, "control")
                    await control.send(state(generation, 1, keys=["w"], attack=True, dx=10, weapon=3))
                    self.assertTrue(json.loads(await control.recv())["forwarded"])
                    event = await receive()
                    self.assertEqual((event["seq"], event["keys"], event["dx"], event["weapon"]), (0, ["w"], 10, 3))
                    await control.send(state(generation, 2, active=False))
                    self.assertTrue(json.loads(await control.recv())["forwarded"])
                    self.assertFalse((await receive())["active"])
                    await control.send(state(generation, 3, keys=["a"]))
                    await control.recv()
                    self.assertEqual((await receive())["keys"], ["a"])
                    silent = await receive()
                    self.assertEqual((silent["active"], silent["keys"], silent["dx"]), (False, [], 0))
                    with self.assertRaises(ConnectionClosed):
                        await control.recv()
                async with web.ws(match, "control") as control:
                    next_gen = json.loads(await control.recv())["generation"]
                    self.assertEqual(next_gen, generation + 1)
                    await control.send(state(generation, 1, keys=["w"]))
                    with self.assertRaises(ConnectionClosed) as error:
                        await control.recv()
                    self.assertEqual(error.exception.rcvd.code, 1008)
                    rejected = await receive()
                    self.assertEqual((rejected["seq"], rejected["keys"], rejected["dx"]), (4, [], 0))
                async with web.ws(match, "control") as control:
                    new_gen = json.loads(await control.recv())["generation"]
                    await control.send(state(new_gen, 1))
                    await control.recv()
                    resumed = await receive()
                    self.assertEqual((resumed["seq"], resumed["active"], resumed["keys"]), (5, True, []))
                    await control.send(state(new_gen, 1, keys=["w"]))
                    with self.assertRaises(ConnectionClosed) as error:
                        await control.recv()
                    self.assertEqual(error.exception.rcvd.code, 1008)
                disconnected = await receive()
                self.assertEqual((disconnected["seq"], disconnected["active"]), (6, False))

    async def test_bad_messages_and_input_rate_limit(self):
        async with self.gateway() as (web, key, _root):
            await web.session(key)
            match = await web.start()
            for message, expected in [
                (lambda g: b"binary", 1003),
                (lambda g: "x" * (MAX_CONTROL_BYTES + 1), 1009),
                (lambda g: "{", 1008),
                (lambda g: state(g, 2), 1008),
                (lambda g: state(g, 1, keys=["w", "w"]), 1008),
                (lambda g: state(g, 1, active=False, dx=6), 1008),
                (lambda g: state(g, 1, dx=float("inf")), 1008),
                (lambda g: state(g, 1, sent_ns=42), 1008),
            ]:
                async with web.ws(match, "control") as control:
                    generation = json.loads(await control.recv())["generation"]
                    await control.send(message(generation))
                    with self.assertRaises(ConnectionClosed) as error:
                        await control.recv()
                    self.assertEqual(error.exception.rcvd.code, expected)
            await asyncio.sleep(1)
            async with web.ws(match, "control") as control:
                generation = json.loads(await control.recv())["generation"]
                for i in range(1, 122):
                    await control.send(state(generation, i))
                for i in range(1, 121):
                    self.assertEqual(json.loads(await control.recv())["seq"], i)
                with self.assertRaises(ConnectionClosed) as error:
                    await control.recv()
                self.assertEqual(error.exception.rcvd.code, 1008)

    async def test_jpeg_and_read_only_media(self):
        async with self.gateway() as (web, key, root):
            await web.session(key)
            match = await web.start()
            async with self.peer(root, match) as (receive, send), web.ws(match, "frames") as media:
                await self.rejected_ws(web, match, "frames")
                await send(0)
                await send(1)
                await send(2)
                async with asyncio.timeout(1):
                    while (await web.http("GET", f"/api/matches/{match}"))[2]["media"]["raw_frames"] < 3:
                        await asyncio.sleep(0.01)
                await media.send("next -1")
                packet = await asyncio.wait_for(media.recv(), 1)
                self.assertEqual(MEDIA_HEADER.unpack_from(packet), (2,))
                with Image.open(BytesIO(packet[MEDIA_HEADER.size:])) as frame:
                    self.assertEqual((frame.format, frame.size), ("JPEG", (640, 480)))
                    self.assertTrue(all(abs(a - b) <= 4 for a, b in zip(frame.getpixel((0, 0)), (200, 80, 20))))
                await media.send(state(1, 1, keys=["w"]))
                with self.assertRaises(ConnectionClosed) as error:
                    await media.recv()
                self.assertEqual(error.exception.rcvd.code, 1008)
                with self.assertRaises(TimeoutError):
                    await asyncio.wait_for(receive(), 0.05)

    async def test_media_refuses_a_second_pending_request(self):
        async with self.gateway() as (web, key, _root):
            await web.session(key)
            match = await web.start()
            async with web.ws(match, "frames") as media:
                await media.send("next -1")
                await media.send("next -1")
                with self.assertRaises(ConnectionClosed) as error:
                    await asyncio.wait_for(media.recv(), 1)
                self.assertEqual(error.exception.rcvd.code, 1008)

    async def test_expired_session_stops_match_and_cannot_upgrade(self):
        async with self.gateway(session_seconds=1) as (web, key, _root):
            await web.session(key)
            await asyncio.sleep(0.25)
            match = await web.start()
            async with web.ws(match, "control") as control:
                await control.recv()
                with self.assertRaises(ConnectionClosed):
                    await asyncio.wait_for(control.recv(), 2)
            self.assertEqual((await web.http("GET", "/api/agents"))[0], 401)
            await self.rejected_ws(web, match, "control")
            async with asyncio.timeout(3):
                while (await web.http("POST", "/api/session", headers={"Authorization": f"Bearer {key}"}))[0] != 201:
                    await asyncio.sleep(0.05)
            await web.session(key)
            status, _, terminal = await web.http("GET", f"/api/matches/{match}")
            self.assertEqual((status, terminal["status"], terminal["stop_reason"]),
                             (200, "aborted", "session_expired"))
            await self.rejected_ws(web, match, "control")

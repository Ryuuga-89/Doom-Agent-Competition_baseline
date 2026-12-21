"""Bounded per-match Web service. Secrets only cross a peer-checked private UDS."""

import asyncio
from collections import deque
from contextlib import suppress
import json
from pathlib import Path
from secrets import compare_digest, token_urlsafe
import socket
import struct
from time import monotonic
from typing import Literal, Self
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator
from vizdoom_battle.profiles import Identifier

from .controller import HumanController, encode_frame

COOKIE = "__Secure-vizdoom-human"
TTL = .25


class Schema(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)


class ControlInput(Schema):
    generation: int = Field(ge=1, le=2**53 - 1)
    seq: int = Field(ge=1, le=2**53 - 1)
    active: bool
    keys: list[Literal["w", "a", "s", "d", "space", "lshift", "rshift", "e"]] = Field(max_length=8)
    attack: bool
    dx: float = Field(ge=-2048, le=2048)
    weapon: int = Field(ge=0, le=7)

    @model_validator(mode="after")
    def valid_state(self) -> Self:
        if len(set(self.keys)) != len(self.keys):
            raise ValueError("duplicate keys")
        if not self.active and (self.keys or self.attack or self.dx or self.weapon):
            raise ValueError("inactive input must be neutral")
        return self

class HumanService:
    def __init__(self, match_id: str, slot: int, origin: str, *, invite_seconds=120., session_seconds=600.):
        TypeAdapter(Identifier).validate_python(match_id)
        if type(slot) is not int or slot not in (0, 1):
            raise ValueError("Human slot must be 0 or 1")
        parsed = urlsplit(origin)
        if (parsed.scheme != "https" or not parsed.netloc or parsed.path or parsed.query
                or parsed.fragment or parsed.username or parsed.password):
            raise ValueError("an exact HTTPS origin is required")
        if not 0 < invite_seconds <= 600 or not 0 < session_seconds <= 3600:
            raise ValueError("invalid credential lifetime")
        self.match_id, self.slot, self.origin = match_id, slot, origin
        self.host = parsed.netloc
        self.base = f"/matches/{match_id}/slots/{slot}"
        self.invite = token_urlsafe(32)
        self.invite_expires = monotonic() + invite_seconds
        self.session_seconds = session_seconds
        self.session = None
        self.session_expires = 0
        self.control = self.media = None
        self.generation = 0
        self.input_times = deque()
        self.login_times = deque()
        self.active_at = 0
        self.closed = False
        self.phase = "web_listening"
        self.controller = HumanController()

    def join_info(self):
        if self.closed or not self.invite or monotonic() >= self.invite_expires:
            return {"available": False}
        return {"match_id": self.match_id, "slot": self.slot, "url": self.origin + self.base + "/",
                "invite": self.invite, "expires_in_seconds": max(0, self.invite_expires - monotonic())}

    def origin_valid(self, headers):
        return headers.getlist("host") == [self.host] and headers.getlist("origin") == [self.origin]

    def authenticated(self, cookies):
        return (not self.closed and self.session is not None and monotonic() < self.session_expires
                and compare_digest(cookies.get(COOKIE, "").encode(), self.session.encode()))

    def ready(self):
        return (not self.closed and self.control is not None and self.media is not None
                and self.session is not None and monotonic() < self.session_expires
                and monotonic() - self.active_at < TTL)

    def neutralize(self):
        self.active_at = 0
        self.controller.neutralize()

    async def close(self):
        self.closed = True
        self.phase = "closed"
        self.invite = self.session = None
        self.neutralize()
        self.controller.close()
        for ws in (self.control, self.media):
            if ws is not None:
                with suppress(RuntimeError, OSError):
                    await ws.close(1001)


def rate_limit(times, maximum):
    now = monotonic()
    while times and now - times[0] >= 1:
        times.popleft()
    if len(times) >= maximum:
        return False
    times.append(now)
    return True


async def read_text(ws):
    event = await ws.receive()
    if event["type"] == "websocket.disconnect":
        raise WebSocketDisconnect(event["code"])
    raw = event.get("text")
    if raw is None or len(raw.encode()) > 1024:
        raise ValueError("invalid WebSocket message")
    return raw


def create_app(service: HumanService, dist: Path) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    base = service.base

    @app.middleware("http")
    async def protect(request: Request, call_next):
        if request.headers.getlist("host") != [service.host] or request.url.query:
            response = JSONResponse({"detail": "invalid request"}, 403)
        else:
            response = await call_next(request)
        response.headers.update({"Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
                                 "X-Content-Type-Options": "nosniff",
                                 "Content-Security-Policy": "default-src 'self'; connect-src 'self'; img-src 'self' blob:; object-src 'none'; frame-ancestors 'none'"})
        return response

    @app.post(base + "/api/session", status_code=201)
    async def login(request: Request, response: Response):
        if not service.origin_valid(request.headers):
            raise HTTPException(403, "invalid origin")
        if not rate_limit(service.login_times, 10):
            raise HTTPException(429, "too many attempts")
        values = request.headers.getlist("authorization")
        if (service.closed or not service.invite or monotonic() >= service.invite_expires
                or len(values) != 1 or not compare_digest(values[0].encode(), f"Bearer {service.invite}".encode())):
            raise HTTPException(401, "invitation required")
        # No awaits between verification and consumption: only one exchange succeeds.
        service.invite = None
        service.session = token_urlsafe(32)
        service.session_expires = monotonic() + service.session_seconds
        response.set_cookie(COOKIE, service.session, max_age=int(service.session_seconds), path=base + "/",
                            secure=True, httponly=True, samesite="strict")
        return {"expires_in_seconds": service.session_seconds}

    @app.get(base + "/api/status")
    async def status(request: Request):
        if not service.authenticated(request.cookies):
            raise HTTPException(401, "session required")
        return {"phase": service.phase, "control": service.control is not None,
                "frames": service.media is not None, "operation_ready": service.ready()}

    def allowed(ws):
        return (not ws.url.query and service.origin_valid(ws.headers)
                and service.authenticated(ws.cookies))

    @app.websocket(base + "/ws/control")
    async def control(ws: WebSocket):
        if not allowed(ws) or service.control is not None:
            await ws.close(1008)
            return
        service.neutralize()
        service.control = ws
        service.generation += 1
        generation = service.generation
        previous = 0
        active = False
        received = monotonic()
        code = 1000
        try:
            await ws.accept()
            await ws.send_json({"generation": generation})
            while service.authenticated(ws.cookies):
                try:
                    async with asyncio.timeout(max(0, received + TTL - monotonic()) if active else TTL):
                        raw = await read_text(ws)
                except TimeoutError:
                    if active:
                        raise ValueError("stale input")
                    continue
                now = monotonic()
                if (active and now - received >= TTL) or not rate_limit(service.input_times, 120):
                    raise ValueError("input limit")
                data = ControlInput.model_validate_json(raw)
                if data.generation != generation or data.seq != previous + 1:
                    raise ValueError("invalid input generation/sequence")
                previous, received, active = data.seq, now, data.active
                if not service.authenticated(ws.cookies):
                    break
                state = data.model_dump(exclude={"generation", "seq"})
                service.controller.receive(state)
                service.active_at = now if active else 0
                async with asyncio.timeout(TTL):
                    await ws.send_json({"seq": data.seq, "forwarded": service.controller.io is not None,
                                        "process_ms": (monotonic() - now) * 1000})
        except WebSocketDisconnect:
            return
        except (ValueError, TimeoutError):
            code = 1008
        finally:
            service.neutralize()
            service.control = None
        await ws.close(code)

    @app.websocket(base + "/ws/frames")
    async def frames(ws: WebSocket):
        if not allowed(ws) or service.media is not None:
            await ws.close(1008)
            return
        service.media = ws
        previous = -1
        code = 1000
        try:
            await ws.accept()
            while service.authenticated(ws.cookies):
                async with asyncio.timeout(10):
                    raw = await read_text(ws)
                if raw != f"next {previous}":
                    raise ValueError("invalid frame credit")
                # A second receive detects disconnects / excess credits while waiting for a frame.
                receive = asyncio.create_task(read_text(ws))
                try:
                    item = None
                    while service.authenticated(ws.cookies):
                        if receive.done():
                            receive.result()
                            raise ValueError("frame already requested")
                        item = service.controller.take_frame()
                        if item is not None:
                            break
                        await asyncio.sleep(.01)
                    if item is None:
                        break
                    payload = await asyncio.to_thread(encode_frame, item)
                    if not service.authenticated(ws.cookies):
                        break
                    async with asyncio.timeout(1):
                        await ws.send_bytes(payload)
                    previous = item[0].tic
                finally:
                    receive.cancel()
                    await asyncio.gather(receive, return_exceptions=True)
        except WebSocketDisconnect:
            return
        except (ValueError, TimeoutError):
            code = 1008
        finally:
            service.media = None
            service.neutralize()
            # Video loss also releases operation ownership; reconnect requires a new gesture.
            if service.control is not None:
                with suppress(RuntimeError, OSError):
                    await service.control.close(1008)
        await ws.close(code)

    app.mount(base + "/", StaticFiles(directory=dist, html=True))
    return app


async def serve_join_info(service, path: Path, trusted_uid: int):
    """No HTTP management API. Only the explicitly configured host UID may retrieve invitations."""
    async def handle(reader, writer):
        try:
            peer = writer.get_extra_info("socket")
            _, uid, _ = struct.unpack("3i", peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
            if uid != trusted_uid:
                return
            async with asyncio.timeout(1):
                if await reader.readexactly(7) != f"JOIN {service.slot}\n".encode("ascii"):
                    return
                writer.write(json.dumps(service.join_info()).encode() + b"\n")
                await writer.drain()
        except (OSError, asyncio.IncompleteReadError, TimeoutError):
            pass
        finally:
            writer.close()
            with suppress(OSError):
                await writer.wait_closed()

    server = await asyncio.start_unix_server(handle, path=path, backlog=1, limit=1024)
    path.chmod(0o666)  # Parent is a dedicated private host mount; SO_PEERCRED is mandatory.
    return server

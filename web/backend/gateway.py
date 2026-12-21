"""Deprecated loopback Gateway. Use the MatchRuntime and Human Ingress Quickstart."""

import argparse
import asyncio
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
from secrets import compare_digest, token_urlsafe
import subprocess
from time import monotonic, monotonic_ns
from typing import Literal, Self

from fastapi import FastAPI, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, model_validator
from starlette.requests import ClientDisconnect
import uvicorn

from gateway_ipc import encode_frame
from gateway_runtime import Match, Runtime, RuntimeConfig
from web_transport import MAX_CONTROL_BYTES, loopback_config, read_text

DIST = Path(__file__).resolve().parent.parent / "frontend" / "dist"
BATTLE = DIST.parents[2] / "battle"
COOKIE = "vizdoom_session"
SESSION_SECONDS = 3600
INPUT_TTL = 0.25
INPUT_TTL_NS = 250_000_000
INPUTS_PER_SECOND = 120
AGENT_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
IMAGE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/:@-]*")


class Schema(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)


class StartMatch(Schema):
    agent_id: str = Field(max_length=64)
    seed: int = Field(ge=0, le=2**32 - 1)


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


@dataclass(frozen=True)
class Session:
    token: str
    expires: float

    def valid(self) -> bool:
        return monotonic() < self.expires


def matches_secret(value: str, secret: str) -> bool:
    return compare_digest(value.encode(), secret.encode())


async def read_start(request: Request) -> StartMatch:
    if request.headers.get("content-type", "").partition(";")[0].strip().lower() != "application/json":
        raise HTTPException(415, "JSON is required")
    body = bytearray()
    try:
        async with asyncio.timeout(2):
            async for chunk in request.stream():
                if len(body) + len(chunk) > MAX_CONTROL_BYTES:
                    raise HTTPException(413, "request too large")
                body.extend(chunk)
    except TimeoutError:
        raise HTTPException(408, "request timed out") from None
    except ClientDisconnect:
        raise HTTPException(400, "incomplete request") from None
    try:
        return StartMatch.model_validate_json(body)
    except ValueError:
        raise HTTPException(422, "invalid match request") from None


async def forward_inputs(socket: WebSocket, match: Match, session: Session, generation: int) -> int:
    await socket.send_json({"generation": generation})
    timestamps = match.input_times
    previous = 0
    active = False
    last_received = 0
    while session.valid() and not match.ipc.frames.closed and not match.stopped.is_set():
        try:
            remaining = (last_received + INPUT_TTL_NS - monotonic_ns()) / 1e9 if active else INPUT_TTL
            async with asyncio.timeout(max(0, remaining)):
                raw = await read_text(socket)
        except TimeoutError:
            if active:
                return 1008  # Reconnect to discard any old input still in transit.
            continue
        received_ns = monotonic_ns()
        if active and received_ns - last_received >= INPUT_TTL_NS:
            return 1008
        last_received = received_ns
        if not session.valid() or match.stopped.is_set() or match.generation != generation:
            return 1008
        if raw is None:
            return 1003
        if len(raw.encode("utf-8")) > MAX_CONTROL_BYTES:
            return 1009
        while timestamps and received_ns - timestamps[0] >= 1_000_000_000:
            timestamps.popleft()
        if len(timestamps) >= INPUTS_PER_SECOND:
            return 1008
        timestamps.append(received_ns)
        try:
            data = ControlInput.model_validate_json(raw)
        except ValueError:
            return 1008
        if data.generation != generation or data.seq != previous + 1:
            return 1008
        previous = data.seq
        forwarded = await match.ipc.send(data.model_dump(exclude={"seq", "generation"}), received_ns)
        active = data.active and forwarded
        async with asyncio.timeout(INPUT_TTL):
            await socket.send_json({"seq": data.seq, "forwarded": forwarded,
                                    "process_ms": (monotonic_ns() - received_ns) / 1e6})
    return 1000


async def next_frame(socket: WebSocket, match: Match):
    # While a frame is pending, any second request violates the one-request protocol.
    frame = asyncio.create_task(match.ipc.frames.take())
    receive = asyncio.create_task(read_text(socket))
    try:
        done, _ = await asyncio.wait((frame, receive), return_when=asyncio.FIRST_COMPLETED)
        if receive in done:
            receive.result()  # Propagate a WebSocket disconnect.
            raise ValueError("frame already requested")
        return frame.result()
    finally:
        for task in (frame, receive):
            task.cancel()
        await asyncio.gather(frame, receive, return_exceptions=True)


def create_app(config: RuntimeConfig, *, port: int, operator_key: str,
               session_seconds: int = SESSION_SECONDS) -> FastAPI:
    runtime = Runtime(config)
    host = f"127.0.0.1:{port}"
    origin = f"http://{host}"
    session: Session | None = None
    admission = asyncio.Lock()

    def from_origin(headers, *, browser_get=False) -> bool:
        if headers.getlist("host") != [host]:
            return False
        origins = headers.getlist("origin")
        return origins == [origin] or (
            browser_get and not origins and headers.getlist("sec-fetch-site") == ["same-origin"]
        )

    def authenticated(cookies) -> Session | None:
        if session and session.valid() and matches_secret(cookies.get(COOKIE, ""), session.token):
            return session
        return None

    async def expire_session():
        while True:
            await asyncio.sleep(INPUT_TTL)
            if runtime.active and session and not session.valid():
                runtime.active.stop("session_expired")

    @asynccontextmanager
    async def lifespan(_app):
        try:
            await runtime.setup()
            expiry = asyncio.create_task(expire_session())
            try:
                yield
            finally:
                expiry.cancel()
                with suppress(asyncio.CancelledError):
                    await expiry
        finally:
            await runtime.close()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def protect(request: Request, call_next):
        if request.headers.getlist("host") != [host]:
            return JSONResponse({"detail": "invalid host"}, 403)
        if not request.url.path.startswith("/api/"):
            return await call_next(request)
        if not from_origin(request.headers, browser_get=request.method == "GET"):
            response = JSONResponse({"detail": "invalid origin"}, 403)
        elif request.url.path != "/api/session" and not authenticated(request.cookies):
            response = JSONResponse({"detail": "session required"}, 401)
        else:
            response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.post("/api/session", status_code=201)
    async def open_session(request: Request, response: Response):
        nonlocal session
        if not matches_secret(request.headers.get("authorization", ""), f"Bearer {operator_key}"):
            raise HTTPException(401, "operator authentication required")
        async with admission:
            if runtime.active:
                raise HTTPException(409, "a match already owns the session")
            session = Session(token_urlsafe(32), monotonic() + session_seconds)
            response.set_cookie(COOKIE, session.token, max_age=session_seconds,
                                httponly=True, samesite="strict")
            return {"expires_in_seconds": session_seconds}

    @app.get("/api/agents")
    async def agents():
        return {"agents": [{"id": agent_id} for agent_id in config.agents]}

    @app.post("/api/matches", status_code=202)
    async def start(request: Request):
        body = await read_start(request)
        async with admission:
            if not authenticated(request.cookies):
                raise HTTPException(401, "session expired")
            if runtime.blocked:
                raise HTTPException(503, "previous match cleanup could not be verified")
            if runtime.active:
                raise HTTPException(409, "a match is already active")
            if body.agent_id not in config.agents:
                raise HTTPException(422, "Agent ID is not allowed")
            match = await runtime.start(body.agent_id, body.seed)
            return match.summary()

    @app.get("/api/matches/{match_id}")
    async def status(match_id: str):
        result = runtime.status(match_id)
        if result is None:
            raise HTTPException(404, "unknown match")
        return result

    @app.post("/api/matches/{match_id}/stop", status_code=202)
    async def stop(match_id: str):
        match = runtime.active
        if match is None or match.id != match_id:
            if runtime.status(match_id) is None:
                raise HTTPException(404, "unknown match")
            raise HTTPException(409, "match already ended")
        match.stop("operator_stop")
        return match.summary()

    def ws_match(socket: WebSocket, match_id: str):
        match = runtime.active
        auth = authenticated(socket.cookies)
        if (socket.url.query or not from_origin(socket.headers) or not auth or not match or match.id != match_id
                or match.stopped.is_set() or match.ipc.frames.closed):
            return None, None
        return match, auth

    @app.websocket("/ws/matches/{match_id}/control")
    async def control(socket: WebSocket, match_id: str):
        match, auth = ws_match(socket, match_id)
        if match is None or match.control is not None:
            await socket.close(1008)
            return
        match.control = socket
        match.generation += 1
        try:
            await socket.accept()
            code = await forward_inputs(socket, match, auth, match.generation)
        except WebSocketDisconnect:
            return
        except TimeoutError:
            code = 1008
        finally:
            # Clear state and edges before another connection can take ownership.
            try:
                await match.ipc.neutralize()
            finally:
                match.control = None
        await socket.close(code)

    @app.websocket("/ws/matches/{match_id}/frames")
    async def frames(socket: WebSocket, match_id: str):
        match, auth = ws_match(socket, match_id)
        if match is None or match.media is not None:
            await socket.close(1008)
            return
        match.media = socket
        previous = -1
        code = 1000
        try:
            await socket.accept()
            while auth.valid() and not match.ipc.frames.closed and not match.stopped.is_set():
                async with asyncio.timeout(10):
                    raw = await read_text(socket)
                if raw != f"next {previous}":
                    code = 1008
                    break
                frame = await next_frame(socket, match)
                if frame is None or not auth.valid() or match.stopped.is_set():
                    break
                payload = await asyncio.to_thread(encode_frame, frame)
                if not auth.valid() or match.stopped.is_set():
                    break
                async with asyncio.timeout(1):
                    await socket.send_bytes(payload)
                previous = frame.tic
                match.frames_sent += 1
                match.media_bytes += len(payload)
        except WebSocketDisconnect:
            return
        except (TimeoutError, ValueError):
            code = 1008
        finally:
            match.media = None
        await socket.close(code)

    if DIST.is_dir():
        app.mount("/", StaticFiles(directory=DIST, html=True))
    return app


def server_config(app: FastAPI, port: int, **kwargs) -> uvicorn.Config:
    options = {"log_level": "warning", **kwargs}
    return loopback_config(app, port=port, access_log=False, timeout_graceful_shutdown=3, **options)


def prepared_images(images: list[str]) -> dict[str, str]:
    names = list(dict.fromkeys(images))
    result = subprocess.run(
        ["docker", "image", "inspect", "--format", "{{.Id}}", *names],
        check=True, capture_output=True, text=True, timeout=30,
    ).stdout.splitlines()
    if len(names) != len(result) or any(not re.fullmatch(r"sha256:[0-9a-f]{64}", image) for image in result):
        raise ValueError("Docker did not resolve all prepared images")
    return dict(zip(names, result, strict=True))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8471)
    parser.add_argument("--state-dir", type=Path, default=Path.home() / ".vzweb")
    parser.add_argument("--operator-key-file", type=Path, required=True)
    parser.add_argument("--battle-python", type=Path, default=BATTLE / ".venv/bin/python")
    parser.add_argument("--assets", type=Path, required=True)
    parser.add_argument("--server-image", required=True)
    parser.add_argument("--agents-file", type=Path, required=True, help="JSON object mapping Agent IDs to prepared local images")
    args = parser.parse_args()
    path = args.operator_key_file
    if path.is_symlink() or path.stat().st_uid != os.getuid() or path.stat().st_mode & 0o077:
        parser.error("operator key file must be private and owned by the operator")
    operator_key = path.read_text().strip()
    if not re.fullmatch(r"[0-9a-f]{64}", operator_key):
        parser.error("generate a 32-byte random operator key in hexadecimal")
    agents = json.loads(args.agents_file.read_text())
    if not isinstance(agents, dict) or not agents or any(
        not AGENT_ID.fullmatch(agent) or agent == "human" or not isinstance(image, str) or not IMAGE.fullmatch(image)
        for agent, image in agents.items()
    ):
        parser.error("invalid prepared Agent allowlist")
    if not IMAGE.fullmatch(args.server_image) or not 1 <= args.port <= 65535:
        parser.error("invalid server image or port")
    if not args.battle_python.is_file() or not os.access(args.battle_python, os.X_OK):
        parser.error("sync Battle's uv environment or pass its Python interpreter")
    try:
        resolved = prepared_images([args.server_image, *agents.values()])
    except (subprocess.SubprocessError, OSError, ValueError):
        parser.error("could not resolve all prepared local Docker images")
    config = RuntimeConfig(args.state_dir, args.battle_python.absolute(), args.assets.resolve(),
                           resolved[args.server_image], {agent: resolved[image] for agent, image in agents.items()})
    uvicorn.Server(server_config(create_app(config, port=args.port, operator_key=operator_key), args.port)).run()


if __name__ == "__main__":
    main()

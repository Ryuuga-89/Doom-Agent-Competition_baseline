"""Standalone Human Agent entrypoint. PREPARE is mandatory; no listener uses TCP."""

import argparse
import asyncio
from contextlib import contextmanager, suppress
import os
from pathlib import Path
import signal
import socket
from time import monotonic

import uvicorn
from vizdoom_battle.agent_runner import AgentRunner
from vizdoom_battle.participant_control import CONTROL_ENV, PREPARE, READY, START, FAILED
from vizdoom_battle.profiles import AgentRequirements, STANDARD_PROFILES
from vizdoom_battle.transport import connect

from .server import HumanService, create_app, serve_join_info
from .transport import BoundedHTTPProtocol


class HumanWebServer(uvicorn.Server):
    @contextmanager
    def capture_signals(self):
        # Uvicorn re-raises SIGTERM after shutdown. The participant owns cleanup
        # outside serve(), so its event loop handles signals instead.
        yield


async def participate(service, args):
    loop = asyncio.get_running_loop()
    deadline = monotonic() + args.prepare_seconds
    with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as preparation:
        preparation.setblocking(False)
        async with asyncio.timeout(args.prepare_seconds):
            await loop.sock_connect(preparation, os.environ[CONTROL_ENV])
            if await loop.sock_recv(preparation, 32) != PREPARE:
                raise RuntimeError("invalid PREPARE")
        start = None
        connection = None
        runner = None
        announced = False
        try:
            # Observe control EOF even while waiting for browser authentication.
            start = asyncio.create_task(loop.sock_recv(preparation, 32))
            while not service.ready():
                if start.done():
                    raise RuntimeError("preparation control lost or premature START")
                if monotonic() >= deadline:
                    raise TimeoutError("Human preparation timed out")
                await asyncio.sleep(.01)
            await loop.sock_sendall(preparation, READY)
            announced = True
            generation, media = service.generation, service.media

            def still_ready():
                return service.ready() and service.generation == generation and service.media is media

            service.phase = "ready"
            while not start.done():
                if not still_ready():
                    raise RuntimeError("Human readiness lost")
                if monotonic() >= deadline + args.startup_seconds:
                    raise TimeoutError("START timed out")
                await asyncio.sleep(.01)
            if start.result() != START or not still_ready():
                raise RuntimeError("invalid START or lost readiness")
            service.phase = "starting"
            io = STANDARD_PROFILES.resolve(args.profile, args.profile_version).io_for(args.slot)
            # connect() is a local bounded operation; run blocking Game I/O outside the Web loop.
            connection = connect(args.socket, args.timeout)
            requirements = AgentRequirements(agent_profile_id="web-human", agent_profile_version="1.0.0", required_io=io)
            runner = asyncio.create_task(asyncio.to_thread(
                AgentRunner(connection, args.match_id, requirements, service.controller).run))
            while not runner.done():
                if service.controller.io is None:
                    if not still_ready():
                        raise RuntimeError("Human readiness lost before RESET")
                else:
                    service.phase = "running"
                    service.controller.deadline()
                if service.closed or service.controller.stopped.is_set():
                    break
                await asyncio.sleep(.01)
            return await runner
        except BaseException:
            if not announced:
                with suppress(OSError):
                    await loop.sock_sendall(preparation, FAILED)
            raise
        finally:
            if start is not None:
                start.cancel()
                await asyncio.gather(start, return_exceptions=True)
            service.controller.close()
            if connection is not None:
                connection.close()
            if runner is not None:
                await asyncio.gather(runner, return_exceptions=True)


async def run(args):
    profile = STANDARD_PROFILES.resolve(args.profile, args.profile_version)
    if profile.players[args.slot].kind != "human":
        raise ValueError("Human Agent requires a Human slot in the Game Profile")
    service = HumanService(args.match_id, args.slot, args.origin,
                           invite_seconds=args.invite_seconds, session_seconds=args.session_seconds)
    sockets = (args.web_socket, args.join_socket)
    if len(set(sockets + (args.socket, Path(os.environ[CONTROL_ENV])))) != 4:
        raise ValueError("Web, Join, preparation and Game I/O sockets must be distinct")
    for path in sockets:
        if not path.is_absolute() or len(os.fsencode(path)) >= 104 or path.exists():
            raise ValueError("endpoint must be a new, short absolute path")
    join = None
    participant = None
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server = HumanWebServer(uvicorn.Config(
        create_app(service, args.dist), http=BoundedHTTPProtocol,
        ws="websockets-sansio", ws_max_size=1024, ws_max_queue=1,
        ws_per_message_deflate=False, proxy_headers=False, access_log=False, log_level="critical",
        limit_concurrency=16, backlog=8, timeout_keep_alive=2, timeout_graceful_shutdown=2,
    ))
    loop = asyncio.get_running_loop()
    previous_handlers = {sig: signal.getsignal(sig) for sig in (signal.SIGINT, signal.SIGTERM)}
    for sig in previous_handlers:
        loop.add_signal_handler(sig, lambda: setattr(server, 'should_exit', True))
    try:
        listener.bind(str(args.web_socket))
        args.web_socket.chmod(0o666)
        listener.listen(8)
        join = await serve_join_info(service, args.join_socket, args.trusted_uid)

        async def lifecycle():
            while not server.started:
                await asyncio.sleep(.01)
            try:
                reason = await participate(service, args)
                if args.owned_web and reason in ("time_limit", "frag_limit", "episode_end"):
                    # The host revokes the public route before removing this listener and its mount.
                    (args.join_socket.parent / "complete").touch()
                    while not server.should_exit:
                        await asyncio.sleep(.05)
                return reason
            finally:
                await service.close()
                server.should_exit = True

        participant = asyncio.create_task(lifecycle())
        await server.serve(sockets=[listener])
        if participant.done():
            return participant.result()
        return "stopped"
    finally:
        await service.close()
        if participant is not None:
            participant.cancel()
            await asyncio.gather(participant, return_exceptions=True)
        if join is not None:
            join.close()
            await join.wait_closed()
        listener.close()
        if not args.owned_web:
            for path in sockets:
                path.unlink(missing_ok=True)
        for sig, handler in previous_handlers.items():
            loop.remove_signal_handler(sig)
            signal.signal(sig, handler)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("socket", "web-socket", "join-socket"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--match-id", required=True)
    parser.add_argument("--slot", type=int, choices=(0, 1), required=True)
    parser.add_argument("--origin", required=True)
    parser.add_argument("--trusted-uid", type=int, required=True)
    parser.add_argument("--profile", default="duel-human-vs-ai")
    parser.add_argument("--profile-version", default="1.0.0")
    parser.add_argument("--timeout", type=float, default=5.)
    parser.add_argument("--prepare-seconds", type=float, default=120.)
    parser.add_argument("--startup-seconds", type=float, default=0.)
    parser.add_argument("--owned-web", action="store_true")
    parser.add_argument("--invite-seconds", type=float, default=120.)
    parser.add_argument("--session-seconds", type=float, default=600.)
    parser.add_argument("--dist", type=Path, default=Path("/app/ui"))
    args = parser.parse_args()
    if (not 0 < args.prepare_seconds <= 600 or not 0 < args.timeout <= 60 or not 0 <= args.startup_seconds <= 300
            or args.trusted_uid < 0):
        parser.error("invalid runtime configuration")
    try:
        reason = asyncio.run(run(args))
    except Exception:
        # Never include exception payloads, HTTP headers or credentials in logs.
        print("human_agent_failed", flush=True)
        raise SystemExit(1) from None
    print("human_agent_closed", flush=True)
    raise SystemExit(0 if reason in ("time_limit", "frag_limit", "episode_end", "stopped") else 1)


if __name__ == "__main__":
    main()

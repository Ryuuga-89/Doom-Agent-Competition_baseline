"""Own one Gateway worker and recover only this Gateway's recorded matches."""

import asyncio
from collections import deque
from dataclasses import dataclass, field
import fcntl
import json
import logging
import os
from pathlib import Path
import re
from secrets import token_hex
from typing import BinaryIO

from gateway_ipc import AgentIPC

WORKER = Path(__file__).with_name("worker.py").resolve()
MATCH_ID = re.compile(r"[0-9a-f]{16}")
LOG = logging.getLogger(__name__)


@dataclass(frozen=True)
class RuntimeConfig:
    state_dir: Path
    battle_python: Path
    assets: Path
    server_image: str
    agents: dict[str, str]


def read_result(directory: Path) -> dict | None:
    try:
        result = json.loads((directory / "web-result.json").read_text())
    except (OSError, ValueError):
        # An unreadable result cannot prove cleanup. The ownership records
        # remain the source for recovery even when publication has failed.
        return None
    if not isinstance(result, dict) or type(result.get("completed")) is not bool:
        return None
    cleanup = result.get("cleanup")
    if not isinstance(cleanup, dict) or type(cleanup.get("verified")) is not bool:
        return None
    return result


@dataclass
class Match:
    directory: Path
    ipc: AgentIPC
    worker: asyncio.subprocess.Process
    stopped: asyncio.Event = field(default_factory=asyncio.Event)
    stop_reason: str | None = None
    control: object | None = None
    generation: int = 0
    input_times: deque[int] = field(default_factory=deque)
    media: object | None = None
    frames_sent: int = 0
    media_bytes: int = 0
    task: asyncio.Task | None = None

    @property
    def id(self) -> str:
        return self.directory.name

    def stop(self, reason: str) -> None:
        if self.stop_reason is not None:
            return
        self.stop_reason = reason
        self.stopped.set()
        self.ipc.close()
        assert self.worker.stdin is not None
        self.worker.stdin.close()

    def summary(self) -> dict:
        if self.stop_reason is not None:
            status = "stopping"
        else:
            status = "running" if self.ipc.raw_received else "starting"
        return {"id": self.id, "status": status, "result": None,
                "stop_reason": self.stop_reason, "media": self.media_metrics()}

    def media_metrics(self) -> dict:
        return {"raw_frames": self.ipc.raw_received, "agent_tic_gaps": self.ipc.agent_frame_gaps,
                "replaced_frames": self.ipc.frames.replaced, "sent_frames": self.frames_sent,
                "sent_bytes": self.media_bytes}


class Runtime:
    def __init__(self, config: RuntimeConfig):
        self.config = config
        self.root = config.state_dir.absolute()
        self.lock: BinaryIO | None = None
        self.active: Match | None = None
        self.blocked = False

    async def setup(self) -> None:
        # Include Battle's downstream UDS suffix in the path limit.
        longest = self.root / ("0" * 16) / "b/jobs" / ("0" * 32) / "resources/0/uds/agent.sock"
        if len(os.fsencode(longest)) >= 104:
            raise ValueError("use a shorter Gateway state directory")
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.root.is_symlink() or self.root.stat().st_uid != os.getuid() or self.root.stat().st_mode & 0o077:
            raise ValueError("Gateway state directory must be private and owned by the operator")
        self.lock = (self.root / "lock").open("ab")
        fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for directory in self.root.iterdir():
            if not MATCH_ID.fullmatch(directory.name):
                continue
            if not directory.is_dir() or directory.is_symlink():
                raise ValueError("invalid Gateway match directory")
            if not (directory / "match.json").is_file():
                continue  # No worker is launched before this file has been committed.
            (directory / "g.sock").unlink(missing_ok=True)
            result = read_result(directory)
            summary = directory / "summary.json"
            if (not result or not result["cleanup"]["verified"]
                    or (summary.exists() and not json.loads(summary.read_text())["cleanup_verified"])):
                await self.recover(directory, "gateway_restart")

    async def close(self) -> None:
        try:
            if match := self.active:
                match.stop("gateway_shutdown")
                assert match.task is not None
                await match.task
        finally:
            if self.lock is not None:
                self.lock.close()

    async def spawn(self, directory: Path, *options: str) -> asyncio.subprocess.Process:
        assert self.lock is not None
        with (directory / "gateway-worker.log").open("ab") as log:
            return await asyncio.create_subprocess_exec(
                self.config.battle_python, "-I", WORKER, directory, *options,
                stdin=asyncio.subprocess.PIPE, stdout=log, stderr=log,
                start_new_session=True, pass_fds=(self.lock.fileno(),),
            )

    async def recover(self, directory: Path, reason: str) -> dict:
        process = await self.spawn(directory, "--recover", reason)
        try:
            await asyncio.wait_for(process.wait(), 120)
        except TimeoutError:
            await self.kill(process)
            raise
        result = read_result(directory)
        if process.returncode or not result or not result["cleanup"]["verified"]:
            raise RuntimeError("owned Battle recovery could not be verified")
        summary_path = directory / "summary.json"
        if summary_path.exists():
            summary = json.loads(summary_path.read_text())
            summary["cleanup_verified"] = True
            self.write_summary(directory, summary)
        return result

    @staticmethod
    def write_summary(directory: Path, summary: dict) -> None:
        path = directory / "summary.pending"
        path.write_text(json.dumps(summary))
        path.replace(directory / "summary.json")

    async def start(self, agent_id: str, seed: int) -> Match:
        directory = self.root / token_hex(8)
        directory.mkdir(mode=0o700)
        config = {
            "match_id": directory.name,
            "game_profile": {"id": "duel-human-vs-ai", "version": "1.0.0"},
            "seed": seed,
            "participants": [{"slot": 0, "id": agent_id, "kind": "ai", "image": self.config.agents[agent_id]},
                             {"slot": 1, "id": "human", "kind": "human"}],
            "sandbox_policy": {"id": "default-cpu", "version": "1.0.0"},
        }
        # Commit the request before any process can acquire resources.
        pending = directory / "match.pending"
        with pending.open("x") as stream:
            json.dump(config, stream)
            stream.flush()
            os.fsync(stream.fileno())
        pending.replace(directory / "match.json")
        for path in (directory, self.root):
            fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        ipc = AgentIPC(directory / "g.sock")
        try:
            await ipc.listen()
            process = await self.spawn(directory, "--assets", str(self.config.assets),
                                       "--server-image", self.config.server_image)
        except BaseException:
            ipc.close()
            raise
        match = Match(directory, ipc, process)
        self.active = match
        match.task = asyncio.create_task(self.watch(match))
        return match

    @staticmethod
    async def kill(process: asyncio.subprocess.Process) -> None:
        try:
            process.kill()
        except ProcessLookupError:
            pass
        await process.wait()

    async def watch(self, match: Match) -> None:
        worker = asyncio.create_task(match.worker.wait())
        stopped = asyncio.create_task(match.stopped.wait())
        try:
            await asyncio.wait((worker, stopped), timeout=500, return_when=asyncio.FIRST_COMPLETED)
            if not worker.done():
                if not match.stopped.is_set():
                    match.stop("worker_timeout")
                try:
                    await asyncio.wait_for(asyncio.shield(worker), 40)
                except TimeoutError:
                    await self.kill(match.worker)
            match.ipc.close()
            result = read_result(match.directory)
            if match.worker.returncode or not result or not result["cleanup"]["verified"]:
                reason = "worker_crash" if match.worker.returncode else "worker_error"
                await self.recover(match.directory, reason)
        except Exception:
            self.blocked = True
            LOG.exception("could not verify cleanup for match %s", match.id)
        finally:
            stopped.cancel()
            match.ipc.close()
            summary = {"stop_reason": match.stop_reason, "media": match.media_metrics(),
                       "cleanup_verified": not self.blocked}
            try:
                self.write_summary(match.directory, summary)
            finally:
                self.active = None

    def status(self, match_id: str) -> dict | None:
        if self.active and self.active.id == match_id:
            return self.active.summary()
        if not MATCH_ID.fullmatch(match_id):
            return None
        directory = self.root / match_id
        result = read_result(directory)
        summary_path = directory / "summary.json"
        summary = json.loads(summary_path.read_text()) if summary_path.exists() else {}
        if result is None and not summary:
            return None
        verified = bool(result and result["cleanup"]["verified"] and summary.get("cleanup_verified", True))
        status = ("completed" if result["completed"] else "aborted") if verified else "cleanup_error"
        return {"id": match_id, "status": status, "result": result,
                "stop_reason": summary.get("stop_reason"), "media": summary.get("media")}

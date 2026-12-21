"""Host-only, single-owner lifecycle for local HTTPS ingress and bounded routes.

The private state directory records used IDs and unfinished Docker creation.
Active routes are never restored. Docker restart policies are disabled.
"""

from dataclasses import dataclass
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import socket
import stat
import subprocess
import threading
from time import monotonic, sleep, time
from urllib.parse import urlsplit
import uuid

from . import config

IMAGE = "nginx:1.30.7-alpine@sha256:caf4e1e032a20f9c3c5e28fc7f25ffd768ad8677b4975c54193075997b3a97e3"
ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}\Z")
LABEL = "vizdoom.ingress.owner"
MATCH_STATE = "match-state"
CREATION = "docker-creation.json"
CREATION_LABEL = "vizdoom.ingress.creation"


def docker(*args, lock=None):
    result = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=20,
                            pass_fds=() if lock is None else (lock.fileno(),))
    if result.returncode:
        # Docker errors can contain configuration/paths. Never echo request contents.
        raise RuntimeError("ingress Docker operation failed: " + args[0])
    return result.stdout.strip()


def inspect(name):
    return json.loads(docker("inspect", name))[0]


def identity(path):
    value = path.lstat()
    if not stat.S_ISSOCK(value.st_mode):
        raise ValueError("a real Web UDS file is required")
    return value.st_dev, value.st_ino


def state_path(state):
    path = Path(state).absolute()
    if not re.fullmatch(r"/[a-zA-Z0-9_./-]+", str(path)):
        raise ValueError("a plain absolute ingress state path is required")
    return path


def lock_state(state, *, create=False):
    if os.geteuid() == 0:
        raise ValueError("run ingress ownership as a non-root host user")
    if create:
        state.mkdir(mode=0o700, parents=True, exist_ok=True)
    value = state.lstat()
    if (not stat.S_ISDIR(value.st_mode) or value.st_uid != os.getuid() or value.st_mode & 0o077
            or state.resolve() != state):
        raise ValueError("state must be a private owned directory, not a symlink")
    marker = state / "ingress-v1"
    if create and not marker.exists():
        if any(state.iterdir()):
            raise ValueError("state must be an empty dedicated directory or existing ingress state")
        marker.touch(mode=0o600, exist_ok=False)
    if not marker.is_file() or marker.is_symlink():
        raise ValueError("recovery requires the original ingress state directory")
    fd = os.open(state / "owner.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    stream = os.fdopen(fd, "r+")
    try:
        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        stream.close()
        raise RuntimeError("ingress state already has an owner") from None
    return stream


def owner_names(state):
    owner = hashlib.sha256(os.fsencode(state)).hexdigest()[:20]
    edge = "vz-ingress-" + owner
    return owner, edge, edge + "-net"


class Unverified(RuntimeError):
    def __init__(self, step, targets):
        self.step, self.targets = step, sorted(str(target) for target in targets)
        super().__init__(f"ingress {step} unverified: {', '.join(self.targets)}")


def _sync_state(state):
    fd = os.open(state, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _finish_creation(state):
    (state / CREATION).unlink()
    _sync_state(state)


def write_state_json(path, value):
    pending = path.with_suffix(".pending")
    with pending.open("w") as stream:
        json.dump(value, stream)
        stream.flush()
        os.fsync(stream.fileno())
    pending.replace(path)
    _sync_state(path.parent)


def check_creation(state, owner):
    """Resolve an ambiguous request from a verified object and its daemon create event."""
    marker = state / CREATION
    if not marker.exists() and not marker.is_symlink():
        return
    try:
        if not marker.is_file() or marker.is_symlink():
            raise ValueError("invalid creation ledger")
        operation = json.loads(marker.read_text())
        kind, name, token = (operation[key] for key in ("kind", "name", "token"))
        if not all(isinstance(value, str) and value for value in (kind, name, token)):
            raise ValueError("invalid creation ledger")
    except (KeyError, OSError, ValueError, TypeError) as exc:
        raise Unverified("creation", [marker]) from exc
    filters = ("--filter", f"label={LABEL}={owner}", "--filter", f"label={CREATION_LABEL}={token}")
    try:
        if kind == "network":
            ids = docker("network", "ls", "-q", "--no-trunc", *filters).splitlines()
            if len(ids) == 1:
                record = json.loads(docker("network", "inspect", ids[0]))[0]
                actual_name, labels = record["Name"], record.get("Labels") or {}
        elif kind == "container":
            ids = docker("ps", "-aq", "--no-trunc", *filters).splitlines()
            if len(ids) == 1:
                record = inspect(ids[0])
                actual_name, labels = record["Name"].removeprefix("/"), record["Config"].get("Labels") or {}
        else:
            raise ValueError("unexpected Docker object kind")
        if len(ids) != 1 or record["Id"] != ids[0] or actual_name != name or (
                labels.get(LABEL), labels.get(CREATION_LABEL)) != (owner, token):
            raise ValueError("no committed object with the original name and labels")
        events = docker("events", "--since", "1", "--until", f"{time():.9f}", "--format", "{{json .}}",
                        "--filter", f"type={kind}", "--filter", "event=create", "--filter", f"{kind}={ids[0]}")
        if not any(event["Type"] == kind and event["Action"] == "create" and event["Actor"]["ID"] == ids[0]
                   for event in map(json.loads, events.splitlines())):
            raise ValueError("no daemon completion event for the original Docker object")
    except Exception as exc:
        raise Unverified("creation", [f"{kind}:{name}"]) from exc
    _finish_creation(state)


@dataclass(frozen=True)
class Route:
    match_id: str
    slot: int
    generation: str
    url: str


@dataclass
class _Active:
    route: Route
    container: str
    human_id: str
    human_started: str
    web: Path
    inode: tuple[int, int]
    deadline: float
    group: object | None = None


class Ingress:
    """Use as a context manager on a trusted host. No methods accept credentials.

    register/unregister are serialized with supervision. Caller must keep this owner
    alive and call unregister before deleting Human resources. Human exit is also
    detected independently. Reopening this owner always invalidates every old route.
    """

    def __init__(self, state: Path, origin: str, cert: Path, key: Path, *, image=IMAGE, match_state=None):
        if os.geteuid() == 0:
            raise ValueError("run ingress ownership as a non-root host user")
        parsed = urlsplit(origin)
        if (parsed.scheme != "https" or parsed.hostname not in ("127.0.0.1", "localhost")
                or not parsed.port or parsed.path or parsed.query or parsed.fragment
                or parsed.username or parsed.password or parsed.netloc != f"{parsed.hostname}:{parsed.port}"):
            raise ValueError("an exact loopback HTTPS origin with port is required")
        self.origin, self.host, self.port = origin, parsed.netloc, parsed.port
        self.state = state_path(state)
        self.match_state = match_state
        self.cert, self.key, self.image = Path(cert).resolve(strict=True), Path(key).resolve(strict=True), image
        self.owner, self.edge, self.network = owner_names(self.state)
        self.active = {}
        self.lock = threading.RLock()
        self.stopping = threading.Event()
        self.thread = None
        self.file = None
        self.failed = False
        self.edge_started = None

    def _flags(self, name):
        return ["--pull", "never", "--name", name, "--label", f"{LABEL}={self.owner}",
                "--user", f"{os.getuid()}:{os.getgid()}", "--read-only", "--cap-drop", "ALL",
                "--security-opt", "no-new-privileges:true", "--cpus", "0.5", "--memory", "128m",
                "--pids-limit", "32", "--restart", "no", "--log-driver", "none",
                "--tmpfs", "/tmp:rw,noexec,nosuid,size=16m,mode=1777"]

    @staticmethod
    def _mount(source, target, readonly=True):
        if any(c in str(source) for c in (",", "\n", "\r", "\x00")):
            raise ValueError("mount paths cannot contain Docker option delimiters")
        return ["--mount", f"type=bind,src={source},dst={target},readonly={str(readonly).lower()}"]

    def _remove_container(self, name):
        filters = ("--filter", f"label={LABEL}={self.owner}", "--filter", f"name=^/{name}$")
        ids = docker("ps", "-aq", "--no-trunc", *filters).splitlines()
        if ids:
            docker("rm", "-f", *ids)
        if docker("ps", "-aq", "--no-trunc", *filters):
            raise RuntimeError("unable to verify ingress relay removal")

    def _remove_owned(self):
        check_creation(self.state, self.owner)
        names = docker("ps", "-aq", "--filter", f"label={LABEL}={self.owner}")
        if names:
            docker("rm", "-f", *names.splitlines())
        networks = docker("network", "ls", "-q", "--filter", f"label={LABEL}={self.owner}")
        for network in networks.splitlines():
            docker("network", "rm", network)

    def _create(self, kind, name, args):
        check_creation(self.state, self.owner)
        token = uuid.uuid4().hex
        write_state_json(self.state / CREATION, {"kind": kind, "name": name, "token": token})
        prefix = ("network", "create") if kind == "network" else ("create",)
        # The child retains the flock after host SIGKILL. If the CLI disappears or
        # returns an error, the durable marker still fences an in-flight daemon request.
        result = docker(*prefix, "--label", f"{CREATION_LABEL}={token}", *args, lock=self.file)
        _finish_creation(self.state)
        return result

    def _heartbeat(self, name):
        path = self.state / "leases" / name
        temporary = path / "next"
        temporary.write_text(str(int(time()) + 8) + "\n")
        temporary.replace(path / "deadline")

    def _lease(self, name):
        path = self.state / "leases" / name
        path.mkdir(mode=0o700)
        self._heartbeat(name)
        script = self.state / "configs/watch.sh"
        if not script.exists():
            script.write_text(config.WATCH)
        return self._mount(path, "/lease", False) + self._mount(script, "/watch.sh")

    def __enter__(self):
        self.file = lock_state(self.state, create=True)
        try:
            if self.match_state is not None:
                if any(p.name not in ("ingress-v1", "owner.lock") for p in self.state.iterdir()):
                    raise ValueError("a Human CLI run requires fresh ingress state")
                with (self.state / MATCH_STATE).open("x") as stream:
                    stream.write(str(self.match_state) + "\n")
                    stream.flush()
                    os.fsync(stream.fileno())
                _sync_state(self.state)
        except BaseException:
            self.file.close()
            self.file = None
            raise
        try:
            self._remove_owned()
            for part in ("routes", "configs", "leases"):
                if (self.state / part).exists():
                    shutil.rmtree(self.state / part)
                (self.state / part).mkdir(mode=0o700)
            (self.state / "used").mkdir(mode=0o700, exist_ok=True)
            edge_conf = self.state / "configs/edge.conf"
            edge_conf.write_text(config.edge(self.host))
            self._create("network", self.network, [
                "--opt", "com.docker.network.bridge.enable_icc=false", "--label", f"{LABEL}={self.owner}",
                self.network])
            lease_flags = self._lease(self.edge)
            container = self._create("container", self.edge, [
                *self._flags(self.edge), "--network", self.network, "-p", f"127.0.0.1:{self.port}:8443",
                *self._mount(edge_conf, "/etc/nginx/nginx.conf"),
                *self._mount(self.cert, "/tls/cert.pem"), *self._mount(self.key, "/tls/key.pem"),
                *self._mount(self.state / "routes", "/routes"),
                *lease_flags, self.image, "/bin/sh", "/watch.sh"])
            docker("start", container, lock=self.file)
            deadline = monotonic() + 5
            while True:
                record = inspect(self.edge)
                if not record["State"]["Running"]:
                    raise RuntimeError("TLS ingress failed to start")
                try:
                    with socket.create_connection(("127.0.0.1", self.port), timeout=.2):
                        break
                except OSError:
                    if monotonic() > deadline:
                        raise TimeoutError("TLS ingress readiness timed out")
                    sleep(.05)
            self.edge_started = record["State"]["StartedAt"]
            self.thread = threading.Thread(target=self._watch, name="ingress-owner", daemon=True)
            self.thread.start()
            return self
        except BaseException:
            self.close()
            raise

    def register(self, match_id: str, slot: int, web_socket: Path, human_container: str, *,
                 lifetime=600., group: object | None = None) -> Route:
        with self.lock:
            if not ID.fullmatch(match_id) or type(slot) is not int or slot not in (0, 1):
                raise ValueError("expected a bounded match ID and Human slot 0 or 1")
            if self.file is None or self.failed or self.stopping.is_set() or self.edge_started is None:
                raise RuntimeError("ingress is not available")
            if not math.isfinite(lifetime) or not 0 < lifetime <= 3600 or len(self.active) >= 32:
                raise ValueError("route lifetime or capacity exceeded")
            check_creation(self.state, self.owner)
            web = Path(web_socket).absolute()
            if web.resolve(strict=True) != web:
                raise ValueError("Web UDS symlinks are forbidden")
            inode = identity(web)
            record = inspect(human_container)
            cmd = record["Config"]["Cmd"]
            def argument(flag):
                if not isinstance(cmd, list) or cmd.count(flag) != 1 or cmd.index(flag) + 1 >= len(cmd):
                    raise ValueError("Human route argument missing or duplicated")
                return cmd[cmd.index(flag) + 1]
            # Verify the exact Human contract without reading Join information.
            expected = {"--match-id": match_id, "--slot": str(slot), "--origin": self.origin}
            for flag, value in expected.items():
                if argument(flag) != value:
                    raise ValueError("Human configuration does not match route")
            target = Path(argument("--web-socket"))
            mounts = record["Mounts"]
            if not any(m["Type"] == "bind" and Path(m["Source"]) / target.name == web
                       and Path(m["Destination"]) == target.parent for m in mounts):
                raise ValueError("Web UDS is not the Human's declared dedicated mount")
            if not record["State"]["Running"] or record["HostConfig"]["NetworkMode"] != "none":
                raise ValueError("a running network-none Human is required")
            # Another slot may join only under the same live host group. Once all
            # routes are gone, the ledger prevents reusing the match ID.
            tombstone = self.state / "used" / match_id
            same_group = group is not None and any(
                active.route.match_id == match_id and active.group is group for active in self.active.values())
            if not same_group:
                tombstone.mkdir(mode=0o700)
            fd = os.open(tombstone / str(slot), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            os.close(fd)
            for directory in (tombstone, tombstone.parent):
                fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
            route = Route(match_id, slot, uuid.uuid4().hex, f"{self.origin}/matches/{match_id}/slots/{slot}/")
            directory = self.state / "routes" / f"{match_id}-{slot}"
            directory.mkdir(mode=0o700)
            conf = self.state / "configs" / (route.generation + ".conf")
            conf.write_text(config.gate(f"/matches/{match_id}/slots/{slot}", self.host))
            name = self.edge + "-" + route.generation[:12]
            active = _Active(route, name, record["Id"], record["State"]["StartedAt"], web, inode,
                             monotonic() + lifetime, group)
            try:
                lease_flags = self._lease(name)
                container = self._create("container", name, [
                    *self._flags(name), "--network", "none", *self._mount(conf, "/etc/nginx/nginx.conf"),
                    *self._mount(web, "/human.sock"), *self._mount(directory, "/front", False),
                    *lease_flags, self.image, "/bin/sh", "/watch.sh"])
                docker("start", container, lock=self.file)
                deadline = monotonic() + 5
                while not (directory / "front.sock").exists():
                    if monotonic() > deadline or not inspect(name)["State"]["Running"]:
                        raise RuntimeError("route relay failed to start")
                    sleep(.02)
                (directory / "active").touch(mode=0o600)
                self.active[route.generation] = active
                return route
            except BaseException:
                check_creation(self.state, self.owner)
                self._remove_container(name)
                shutil.rmtree(directory)
                conf.unlink(missing_ok=True)
                shutil.rmtree(self.state / "leases" / name, ignore_errors=True)
                raise

    def unregister(self, route: Route):
        with self.lock:
            active = self.active.get(route.generation)
            if active is None:
                return  # Idempotent; a stale handle never touches a different route.
            if active.route != route:
                raise ValueError("route handle mismatch")
            (self.state / "routes" / f"{route.match_id}-{route.slot}" / "active").unlink(missing_ok=True)
            self._remove_container(active.container)  # Closes established WSS for this route only.
            shutil.rmtree(self.state / "routes" / f"{route.match_id}-{route.slot}")
            (self.state / "configs" / (route.generation + ".conf")).unlink(missing_ok=True)
            shutil.rmtree(self.state / "leases" / active.container)
            del self.active[route.generation]

    def routes(self):
        with self.lock:
            return tuple(active.route for active in self.active.values())

    def _watch(self):
        while not self.stopping.wait(.2):
            try:
                with self.lock:
                    self._heartbeat(self.edge)
                    for active in self.active.values():
                        self._heartbeat(active.container)
                    edge = inspect(self.edge)
                    if not edge["State"]["Running"] or edge["State"]["StartedAt"] != self.edge_started:
                        raise RuntimeError("ingress stopped or restarted")
                    for active in tuple(self.active.values()):
                        try:
                            human = inspect(active.human_id)
                            valid = (human["State"]["Running"] and human["State"]["StartedAt"] == active.human_started
                                     and identity(active.web) == active.inode and monotonic() < active.deadline
                                     and inspect(active.container)["State"]["Running"])
                        except (OSError, ValueError, RuntimeError):
                            valid = False
                        if not valid:
                            self.unregister(active.route)
            except Exception:
                # Docker/control failure: remove the edge before attempting any recovery.
                self.failed = True
                try:
                    self._remove_owned()
                except Exception:
                    pass  # Docker unavailable: report failed, never restore routes.
                return

    def close(self):
        self.stopping.set()
        if self.thread is not None:
            self.thread.join(timeout=65)
        if self.file is None:
            return
        try:
            with self.lock:
                self._remove_owned()
                self.active.clear()
                for part in ("routes", "configs", "leases"):
                    if (self.state / part).exists():
                        shutil.rmtree(self.state / part)
        finally:
            self.file.close()
            self.file = None

    def __exit__(self, *_):
        self.close()

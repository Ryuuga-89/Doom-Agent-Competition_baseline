"""Trusted launch settings and private endpoints for container Human slots."""

from dataclasses import dataclass, field
import json
from pathlib import Path
import socket
import stat

from pydantic import Field

from vizdoom_battle.lifecycle import check_ingress, ingress_phase, ingress_state
from vizdoom_battle.ownership import RecoveryUnverified, atomic_json, job_ownership
from vizdoom_battle.profiles import StrictModel
from vizdoom_battle.transport import host_socket_path


class HumanLaunch(StrictModel):
    image: str = Field(pattern=r'^[a-zA-Z0-9][a-zA-Z0-9._/:@-]*$')
    origin: str
    prepare_seconds: float = Field(gt=0, le=600, allow_inf_nan=False)
    session_seconds: float = Field(gt=0, le=3600, allow_inf_nan=False)


@dataclass(frozen=True)
class JoinInfo:
    match_id: str
    slot: int
    url: str
    invite: str = field(repr=False)
    expires_in_seconds: float


def human_directory(resources, slot):
    return Path(resources) / f'h{slot}'


def endpoints(directory, slot):
    root = human_directory(Path(directory) / 'resources', slot)
    return root / 'web/web.sock', root / 'join/join.sock'


def sockets_ready(directory, slots):
    try:
        return all(stat.S_ISSOCK(path.lstat().st_mode) for slot in slots for path in endpoints(directory, slot))
    except FileNotFoundError:
        return False


class HumanRoutes:
    """The Orchestrator calls these methods while it holds the job state lock."""

    def __init__(self, ingress, match_id, slots, lifetime):
        self.ingress, self.match_id, self.lifetime = ingress, match_id, lifetime
        self.slots = slots
        self.registration = object()
        self.routes = {}
        self.join_sockets = {}
        self.directory = None

    @property
    def binding(self):
        return {'state': str(self.ingress.state), 'match_id': self.match_id, 'slots': list(self.slots)}

    def open(self, directory, containers):
        if set(containers) != {str(slot) for slot in self.slots}:
            raise ValueError('prepared containers do not match Human slots')
        binding = self.binding
        if ingress_state(directory, job_ownership(directory)) != (binding, 'unregistered'):
            raise RecoveryUnverified(directory, 'ingress', [directory / 'ingress-lifecycle.json'])
        # Both bindings are durable before any relay can be registered.
        atomic_json(directory / 'ingress.json', binding)
        ingress_phase(directory, binding, 'registering')
        self.directory = directory
        for slot in self.slots:
            web, self.join_sockets[slot] = endpoints(directory, slot)
            self.routes[slot] = self.ingress.register(
                self.match_id, slot, web, containers[str(slot)], lifetime=self.lifetime, group=self.registration)

    def active(self):
        active = self.ingress.routes()
        return not self.ingress.failed and all(self.routes.get(slot) in active for slot in self.slots)

    def close(self):
        failures = []
        for route in self.routes.values():
            try:
                self.ingress.unregister(route)
            except Exception as exc:
                failures.append(exc)
        if failures:
            raise ExceptionGroup('could not revoke all Human routes', failures)
        if self.directory is not None:
            route, phase = ingress_state(self.directory, job_ownership(self.directory))
            check_ingress(self.directory, route, phase, after_revocation=True)
            ingress_phase(self.directory, route, 'revoked')

    def join_info(self, slot):
        route = self.routes.get(slot)
        if self.ingress.failed or route not in self.ingress.routes():
            raise RuntimeError('Human route is unavailable')
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as peer:
                peer.settimeout(2)
                with host_socket_path(self.join_sockets[slot]) as address:
                    peer.connect(address)
                peer.sendall(f'JOIN {slot}\n'.encode('ascii'))
                with peer.makefile('rb') as stream:
                    info = json.loads(stream.readline(1024))
            if (info.get('match_id') == self.match_id and info.get('slot') == slot
                    and info.get('url') == route.url and type(info.get('invite')) is str
                    and info['invite'] and info.get('expires_in_seconds', 0) > 0):
                return JoinInfo(**info)
        except (OSError, ValueError, TypeError, AttributeError):
            pass  # Parser and socket exceptions can contain private data.
        raise RuntimeError('Human invitation is unavailable')

"""Private, per-slot PREPARE control on Linux. Game I/O has its own connection."""

from contextlib import contextmanager
from enum import StrEnum
import os
from pathlib import Path
import socket
import struct
from typing import Annotated

from pydantic import Field, field_validator

from vizdoom_battle.profiles import StrictModel
from vizdoom_battle.transport import host_socket_path


CONTROL_SOCKET = '/run/vizdoom-prepare/control.sock'
CONTROL_ENV = 'VIZDOOM_PREPARE_SOCKET'
PREPARE, READY, FAILED, START = (b'PREPARE 1', b'READY 1', b'FAILED 1', b'START 1')


class PreparationPolicy(StrictModel):
    seconds: float = Field(default=120., gt=0, le=600, allow_inf_nan=False)
    legacy_slots: tuple[Annotated[int, Field(ge=0, le=1)], ...] = Field(default=(), max_length=2)

    @field_validator('legacy_slots')
    @classmethod
    def unique_slots(cls, slots):
        if len(set(slots)) != len(slots):
            raise ValueError('legacy slots must be unique')
        return slots


class ParticipantState(StrEnum):
    PREPARING = 'PREPARING'
    READY = 'READY'
    FAILED = 'FAILED'
    STOPPING = 'STOPPING'


class PreparationError(RuntimeError):
    def __init__(self, reason: str, slot: int | None = None):
        super().__init__(reason)
        self.reason, self.slot = reason, slot


class ParticipantControl:
    def __init__(self, slot: int, directory: Path):
        self.slot = slot
        self.directory = directory
        self.state = ParticipantState.PREPARING
        self.listener = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.peer = None

    def __enter__(self):
        try:
            self.directory.mkdir(mode=0o711)
            self.directory.chmod(0o711)
            path = self.directory / 'control.sock'
            with host_socket_path(path) as address:
                self.listener.bind(address)
            # The directory is private on the host. Only this slot receives its mount.
            path.chmod(0o666)
            self.listener.listen(1)
            self.listener.setblocking(False)
        except BaseException:
            self.close()
            raise
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        self.listener.close()
        if self.peer is not None:
            self.peer.close()
            self.peer = None

    def _fail(self, reason):
        self.state = ParticipantState.FAILED
        raise PreparationError(reason, self.slot)

    def _owns_slot(self, peer):
        pid, uid, gid = struct.unpack('3i', peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        return pid > 0 and (uid, gid) == (21001 + self.slot, 22001 + self.slot)

    def poll(self):
        try:
            candidate, _ = self.listener.accept()
        except BlockingIOError:
            pass
        else:
            if self.peer is None and self._owns_slot(candidate):
                self.peer = candidate
                candidate.setblocking(False)
                try:
                    candidate.sendall(PREPARE)
                except OSError:
                    candidate.close()
                    self.peer = None
            else:
                candidate.close()
        if self.peer is None:
            return
        # Check again after READY so a READY followed by an already queued EOF cannot open the gate.
        for _ in range(2):
            try:
                packet = self.peer.recv(32)
            except BlockingIOError:
                return
            except (ConnectionResetError, BrokenPipeError):
                packet = b''
            if packet == READY:
                self.state = ParticipantState.READY
            elif packet == b'' and self.state == ParticipantState.PREPARING:
                self.peer.close()
                self.peer = None
                return
            elif packet == FAILED and self.state == ParticipantState.PREPARING:
                self._fail('participant_prepare_failed')
            else:
                self._fail('participant_disconnected' if packet == b'' else 'participant_protocol_error')

    def start(self):
        try:
            self.peer.sendall(START)
        except OSError:
            self._fail('participant_disconnected')


@contextmanager
def agent_preparation():
    """Agent entrypoints call ready after their own initialization and retain the connection."""
    path = os.environ.get(CONTROL_ENV)
    if path is None:
        yield lambda: None
        return
    with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as peer:
        peer.connect(path)
        if peer.recv(32) != PREPARE:
            raise RuntimeError('invalid PREPARE message')
        announced = False

        def ready():
            nonlocal announced
            peer.sendall(READY)
            announced = True
            if peer.recv(32) != START:
                raise RuntimeError('invalid START message')

        try:
            yield ready
        except Exception:
            if not announced:
                try:
                    peer.sendall(FAILED)
                except OSError:
                    pass
            raise

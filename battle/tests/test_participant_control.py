"""The private control connection owns READY for its entire lifetime."""

from pathlib import Path
import socket
from tempfile import TemporaryDirectory

import pytest
from pydantic import ValidationError

from vizdoom_battle.participant_control import (
    FAILED, PREPARE, READY, START, ParticipantControl, ParticipantState, PreparationError, PreparationPolicy,
)


@pytest.fixture
def control():
    with TemporaryDirectory(prefix='vz62u-') as root:
        with ParticipantControl(0, Path(root) / 'slot') as listener:
            yield listener


def connect(control):
    peer = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    peer.settimeout(1.)
    peer.connect(str(control.directory / 'control.sock'))
    control.poll()
    return peer


def test_wrong_linux_identity_is_rejected(control):
    with connect(control) as peer:
        assert peer.recv(32) == b''
    assert control.state == ParticipantState.PREPARING


def test_reconnect_before_ready_and_duplicate_ready_on_same_connection(control, monkeypatch):
    monkeypatch.setattr(control, '_owns_slot', lambda candidate: True)
    with connect(control) as first:
        assert first.recv(32) == PREPARE
    control.poll()
    assert control.state == ParticipantState.PREPARING
    with connect(control) as active:
        assert active.recv(32) == PREPARE
        active.sendall(READY)
        active.sendall(READY)
        control.poll()
        assert control.state == ParticipantState.READY
        with connect(control) as obsolete:
            assert obsolete.recv(32) == b''
        control.start()
        assert active.recv(32) == START
    with pytest.raises(PreparationError, match='participant_disconnected'):
        control.poll()
    assert control.state == ParticipantState.FAILED


@pytest.mark.parametrize(('message', 'reason'), [
    (FAILED, 'participant_prepare_failed'), (b'READY 0', 'participant_protocol_error'),
    (READY, 'participant_disconnected'),
])
def test_failure_and_ready_immediately_followed_by_disconnect(control, monkeypatch, message, reason):
    monkeypatch.setattr(control, '_owns_slot', lambda candidate: True)
    with connect(control) as peer:
        assert peer.recv(32) == PREPARE
        peer.sendall(message)
    with pytest.raises(PreparationError, match=reason) as exc:
        control.poll()
    assert exc.value.slot == 0
    assert control.state == ParticipantState.FAILED


@pytest.mark.parametrize('values', [
    {'seconds': 0}, {'seconds': 601}, {'seconds': float('inf')},
    {'legacy_slots': (0, 0)}, {'legacy_slots': (2,)}, {'legacy_slots': (True,)},
])
def test_preparation_options_are_bounded(values):
    with pytest.raises(ValidationError):
        PreparationPolicy(**values)

"""Policy rejection and cleanup behavior without a Docker daemon."""

from collections import deque
import json
from pathlib import Path
import signal
import subprocess
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from pydantic import ValidationError

from vizdoom_battle import sandbox
from vizdoom_battle.match_config import MatchConfig
from vizdoom_battle.participant_control import (
    FAILED,
    ParticipantControl,
    ParticipantState,
    PreparationError,
    PreparationPolicy,
    READY,
)
from vizdoom_battle.sandbox import SandboxPolicy, verify


def record():
    return {'Config': {'User': '21001:22001'}, 'HostConfig': {
        'NetworkMode': 'none', 'IpcMode': 'private', 'ReadonlyRootfs': True,
        'Privileged': False, 'PidMode': '', 'PidsLimit': 32, 'Memory': 268435456,
        'MemorySwap': 268435456, 'NanoCpus': 10**9, 'ShmSize': 8 * 1024**2,
        'Init': True, 'CapDrop': ['ALL'], 'CapAdd': None, 'Devices': [],
        'DeviceRequests': None, 'PortBindings': {}, 'SecurityOpt': ['no-new-privileges'],
        'RestartPolicy': {'Name': 'no'}, 'Tmpfs': {'/tmp': 'rw,noexec,nosuid,nodev,size=134217728,mode=1777'}},
        'Mounts': [{'Type': 'bind', 'Source': '/owned/a', 'Destination': '/run/vizdoom', 'RW': False}]}


@pytest.mark.parametrize('field,value', [('NetworkMode', 'host'), ('PidsLimit', 0), ('Memory', 0),
                                        ('NanoCpus', 0), ('Privileged', True), ('CapAdd', ['SYS_ADMIN']),
                                        ('SecurityOpt', ['seccomp=unconfined']), ('ReadonlyRootfs', False),
                                        ('DeviceRequests', [{'Capabilities': ['gpu']}])])
def test_reject_unapplied_constraints(field, value):
    info = record()
    info['HostConfig'][field] = value
    with pytest.raises(RuntimeError):
        verify(info, SandboxPolicy(), 21001, 22001, [('/owned/a', '/run/vizdoom', False)])


def test_reject_extra_mount_and_writable_channel():
    for extra in ({'Type': 'bind', 'Source': '/var/run/docker.sock', 'Destination': '/docker', 'RW': True},
                  {'Type': 'volume'}):
        info = record()
        info['Mounts'].append(extra)
        with pytest.raises(RuntimeError):
            verify(info, SandboxPolicy(), 21001, 22001, [('/owned/a', '/run/vizdoom', False)])
    info = record()
    info['Mounts'][0]['RW'] = True
    with pytest.raises(RuntimeError):
        verify(info, SandboxPolicy(), 21001, 22001, [('/owned/a', '/run/vizdoom', False)])


@pytest.mark.parametrize('kwargs', [{'cpus': float('nan')}, {'wall_seconds': float('inf')},
                                   {'pids': -1}, {'memory': 1}, {'wall_seconds': 0},
                                   {'startup_seconds': 0}, {'startup_seconds': float('inf')},
                                   {'startup_seconds': float('nan')}, {'startup_seconds': 301}])
def test_policy_limits(kwargs):
    with pytest.raises(ValidationError):
        SandboxPolicy(**kwargs)


def example_match():
    example = MatchConfig.model_validate_json(
        (Path(__file__).parents[2] / 'docs/examples/match-duel-ai-vs-ai.json').read_text())
    data = example.model_dump(mode='json')
    data['sandbox_policy']['id'] = 'default-cpu'
    return MatchConfig.model_validate(data)


@pytest.mark.parametrize(('ready', 'connected', 'run_requested', 'failed'), [
    ((1,), (0, 1), True, [0]),
    ((), (0, 1), True, [0, 1]),
    ((1,), (1,), True, []),
    ((1,), (0, 1), False, []),
])
def test_competition_prepare_deadline_requires_a_working_channel(
        monkeypatch, tmp_path, ready, connected, run_requested, failed):
    start = sandbox._SynchronizedStart(tmp_path, PreparationPolicy(), ['server', 'a', 'b'], tmp_path,
                                       competition=True)
    start.controls = {slot: SimpleNamespace(state=ParticipantState.READY if slot in ready
                      else ParticipantState.PREPARING, peer=object() if slot in connected else None, poll=Mock())
                      for slot in (0, 1)}
    start.started_slots = [0, 1]
    if run_requested:
        (tmp_path / 'run.requested').touch()
    start.deadline = 0
    daemon_reply = [{'State': {'Running': True, 'OOMKilled': False}}] * 2
    monkeypatch.setattr(sandbox, 'docker', Mock(return_value=json.dumps(daemon_reply)))
    with pytest.raises(PreparationError, match='prepare_timeout'):
        start.wait(lambda: False)
    assert list(start.failures.values()) == [
        {'slot': slot, 'phase': 'prepare', 'reason': 'prepare_timeout'} for slot in failed]


def test_competition_docker_setup_timeout_assigns_no_slot(tmp_path):
    start = sandbox._SynchronizedStart(tmp_path, PreparationPolicy(), ['server', 'a', 'b'], tmp_path,
                                       competition=True)
    start.deadline = 0
    with pytest.raises(PreparationError, match='prepare_timeout'):
        start.remaining()
    assert start.failures == {}


def test_competition_pre_server_oom_ignores_the_other_nonzero_exit(monkeypatch, tmp_path):
    start = sandbox._SynchronizedStart(tmp_path, PreparationPolicy(), ['server', 'a', 'b'], tmp_path,
                                       competition=True)
    start.started_slots = [0, 1]
    daemon_reply = [{'State': {'Running': False, 'OOMKilled': oom, 'ExitCode': code}}
                    for oom, code in [(True, 137), (False, 1)]]
    inspect = Mock(return_value=json.dumps(daemon_reply))
    monkeypatch.setattr(sandbox, 'docker', inspect)
    with pytest.raises(PreparationError, match='participant_exited'):
        start.check()
    assert inspect.call_args.args == ('inspect', 'a', 'b')
    assert start.failures == {0: {'slot': 0, 'phase': 'prepare', 'reason': 'oom'}}


def test_competition_prepare_deadline_when_docker_inspect_fails(monkeypatch, tmp_path):
    start = sandbox._SynchronizedStart(tmp_path, PreparationPolicy(), ['server', 'a', 'b'], tmp_path,
                                       competition=True)
    start.started_slots = [0, 1]
    start.controls = {slot: SimpleNamespace(state=ParticipantState.PREPARING, peer=object(), poll=Mock())
                      for slot in (0, 1)}
    start.controls[1].peer = None
    (tmp_path / 'run.requested').touch()
    start.deadline = 0.
    monkeypatch.setattr(sandbox, 'docker', Mock(side_effect=subprocess.TimeoutExpired('inspect', 2.)))
    with pytest.raises(PreparationError, match='prepare_timeout'):
        start.wait(lambda: False)
    assert start.container_state_error == 'TimeoutExpired'
    assert start.failures == {}


@pytest.mark.parametrize('oom_at_teardown', [False, True])
def test_competition_prepare_rechecks_ready_after_slow_inspect(monkeypatch, tmp_path, oom_at_teardown):
    clock = [99.9]
    monkeypatch.setattr(sandbox.time, 'monotonic', lambda: clock[0])
    start = sandbox._SynchronizedStart(tmp_path, PreparationPolicy(), ['server', 'a', 'b'], tmp_path,
                                       competition=True)
    start.deadline = 100.
    start.controls = {slot: SimpleNamespace(state=ParticipantState.PREPARING, peer=object(), poll=Mock())
                      for slot in (0, 1)}
    start.started_slots = [0, 1]
    (tmp_path / 'run.requested').touch()

    def inspect(*args, **kwargs):
        # Slot 0 sends READY before the deadline while Docker inspection blocks.
        start.controls[0].poll.side_effect = lambda: setattr(start.controls[0], 'state', ParticipantState.READY)
        clock[0] = 100.1
        return json.dumps([{'State': {'Running': True, 'OOMKilled': False}}] * 2)

    monkeypatch.setattr(sandbox, 'docker', inspect)
    with pytest.raises(PreparationError, match='prepare_timeout') as exc:
        start.wait(lambda: False)
    assert exc.value.slot is None
    assert start.states[0] == ParticipantState.READY
    assert start.failures == {}

    states = [{'State': {'Running': True, 'OOMKilled': False}},
              {'State': {'Running': not oom_at_teardown, 'OOMKilled': oom_at_teardown}}]
    monkeypatch.setattr(sandbox, 'docker', Mock(return_value=json.dumps(states)))
    with pytest.raises(PreparationError) as stopped:
        start.check_competition(inspect_now=True, stopping=True)
    if oom_at_teardown:
        assert stopped.value.reason == 'participant_exited'
        assert start.failures == {1: {'slot': 1, 'phase': 'prepare', 'reason': 'oom'}}
    else:
        assert stopped.value.slot is None
        assert start.failures == {}


def _fake_control(slot, packets=()):
    queue = deque(packets)

    class Peer:
        closed = False

        def recv(self, _size):
            if not queue:
                raise BlockingIOError
            return queue.popleft()

        def close(self):
            self.closed = True

    class Listener:
        def accept(self):
            raise BlockingIOError

    control = object.__new__(ParticipantControl)
    control.slot = slot
    control.state = ParticipantState.PREPARING
    control.listener = Listener()
    control.peer = Peer()
    control.packets = queue
    return control


def test_competition_prepare_drains_explicit_failure_arriving_during_inspect(monkeypatch, tmp_path):
    start = sandbox._SynchronizedStart(tmp_path, PreparationPolicy(), ['server', 'a', 'b'], tmp_path,
                                       competition=True)
    start.started_slots = [0, 1]
    start.controls = {0: _fake_control(0), 1: _fake_control(1)}

    def inspect(*args, **kwargs):
        start.controls[0].packets.append(FAILED)
        return json.dumps([
            {'State': {'Running': False, 'OOMKilled': False}},
            {'State': {'Running': True, 'OOMKilled': False}},
        ])

    monkeypatch.setattr(sandbox, 'docker', inspect)
    with pytest.raises(PreparationError) as exc:
        start.check_competition(inspect_now=True)
    assert exc.value.reason == 'participant_prepare_failed'
    assert exc.value.slot == 0
    assert start.failures == {0: {'slot': 0, 'phase': 'prepare', 'reason': 'participant_prepare_failed'}}


@pytest.mark.parametrize('stopping', [False, True])
@pytest.mark.parametrize('inspect_times_out', [False, True])
def test_competition_prepare_preserves_double_explicit_failures_during_inspect(
        monkeypatch, tmp_path, stopping, inspect_times_out):
    start = sandbox._SynchronizedStart(tmp_path, PreparationPolicy(), ['server', 'a', 'b'], tmp_path,
                                       competition=True)
    start.started_slots = [0, 1]
    start.controls = {0: _fake_control(0, (FAILED,)), 1: _fake_control(1)}

    def inspect(*args, **kwargs):
        start.controls[1].packets.append(FAILED)
        if inspect_times_out:
            raise subprocess.TimeoutExpired('docker inspect', kwargs['timeout'])
        return json.dumps([{'State': {'Running': False, 'OOMKilled': False}}] * 2)

    monkeypatch.setattr(sandbox, 'docker', inspect)
    with pytest.raises(PreparationError) as exc:
        start.check_competition(inspect_now=True, stopping=stopping)
    assert exc.value.reason == 'participant_prepare_failed'
    assert start.failures == {
        0: {'slot': 0, 'phase': 'prepare', 'reason': 'participant_prepare_failed'},
        1: {'slot': 1, 'phase': 'prepare', 'reason': 'participant_prepare_failed'},
    }
    assert start.container_state_error == ('TimeoutExpired' if inspect_times_out else None)


@pytest.mark.parametrize('packets', [(READY,), (READY, b'')])
def test_competition_prepare_stopping_ignores_late_ready_and_disconnect(monkeypatch, tmp_path, packets):
    start = sandbox._SynchronizedStart(tmp_path, PreparationPolicy(), ['server', 'a', 'b'], tmp_path,
                                       competition=True)
    start.started_slots = [0, 1]
    start.controls = {0: _fake_control(0, packets), 1: _fake_control(1)}
    monkeypatch.setattr(sandbox, 'docker', Mock(return_value=json.dumps(
        [{'State': {'Running': True, 'OOMKilled': False}}] * 2)))
    start.check_competition(inspect_now=True, stopping=True)
    assert start.states == [ParticipantState.PREPARING, ParticipantState.PREPARING]
    assert start.failures == {}


def test_competition_oom_after_release_before_start(monkeypatch, tmp_path):
    start = sandbox._SynchronizedStart(tmp_path, PreparationPolicy(), ['server', 'a', 'b'], tmp_path,
                                       competition=True)
    start.started_slots = [0, 1]
    start.released = True
    start.timeout_reason = 'startup_timeout'
    (tmp_path / 'result.json').write_text('{"completed":false}')
    states = [{'State': {'Running': False, 'OOMKilled': oom}} for oom in (False, True)]
    monkeypatch.setattr(sandbox, 'docker', Mock(return_value=json.dumps(states)))
    with pytest.raises(PreparationError, match='participant_exited'):
        start.wait(lambda: False, server=True)
    assert start.failures == {1: {'slot': 1, 'phase': 'startup', 'reason': 'oom'}}


def test_competition_later_shutdown_errors_keep_primary_failure(tmp_path):
    failure = {'phase': 'agents', 'slot': 1, 'type': 'ProtocolError'}
    execution = {'match_started': True, 'game_completed': False, 'participant_failures': [
        {'slot': 1, 'phase': 'running', 'reason': 'participant_reported_error'}]}
    sandbox.atomic_json(tmp_path / 'result.json', {
        'completed': False, 'reason': 'agent_error', 'failure': failure, 'execution': execution,
    })
    sandbox.atomic_json(tmp_path / 'finish.json', {
        'failure': {'phase': 'finish', 'type': 'RuntimeError'}, 'error': 'OSError',
    })
    result = sandbox.read_server_result(tmp_path, competition=True)
    result['failure_class'] = 'agent_error'
    sandbox.fail_cleanup(result, 'cleanup_error')
    assert result['reason'] == 'agent_error' and result['failure_class'] == 'agent_error'
    assert result['failure'] == failure and result['execution'] == execution
    assert result['cleanup']['errors'] == {'finish': 'OSError', 'runtime': 'cleanup_error'}


@pytest.mark.parametrize('fault', ['timeout', 'signal'])
def test_cleanup_after_ambiguous_create(monkeypatch, tmp_path, fault):
    calls = []
    ownership = {}
    removed = False
    name = None
    def fake(*args, **kwargs):
        nonlocal removed, name
        calls.append(args)
        if args[0] == 'info':
            return json.dumps({'MemoryLimit': True, 'PidsLimit': True, 'CpuCfsQuota': True,
                               'SecurityOptions': ['name=seccomp,profile=builtin']})
        if args[:2] == ('image', 'inspect'):
            return '[{"Id": "sha256:fixture"}]'
        if args[0] == 'create':
            name = args[args.index('--name') + 1]
            assert kwargs['pass_fds']
            ownership.update(dict(args[i + 1].split('=', 1) for i, a in enumerate(args) if a == '--label'))
            if fault == 'signal':
                try:
                    signal.raise_signal(signal.SIGTERM)
                except InterruptedError:
                    pytest.fail('I/O retry handlers can swallow InterruptedError')
            raise TimeoutError('ambiguous create')
        if args[0] == 'inspect':
            if removed:
                raise RuntimeError('not found')
            return json.dumps([{'Id': 'a' * 64, 'Name': '/' + name, 'Config': {'Labels': ownership},
                                'State': {'Running': False}}])
        if args[0] == 'events':
            return json.dumps({'Type': 'container', 'Action': 'create', 'Actor': {'ID': 'a' * 64}})
        if args[0] == 'ps':
            return '' if removed else 'a' * 64
        if args[0] == 'rm':
            removed = True
        return ''
    monkeypatch.setattr(sandbox, 'docker', fake)
    monkeypatch.setattr(sandbox.subprocess, 'run', lambda *a, **k: type('Proc', (), {'stdout': '', 'stderr': ''})())
    result = sandbox.run_match(example_match(), tmp_path, 'fixture')
    removed = [c for c in calls if c[0] == 'rm']
    assert len(removed) == 1
    assert removed[0][3] == 'a' * 64
    assert not any(c[0] == 'start' for c in calls)
    assert result['runtime']['containers_remaining'] == []
    assert not result['completed']
    assert result['failure_class'] == ('interrupted' if fault == 'signal' else 'wall_timeout')


def test_missing_host_limits_prevent_create(monkeypatch, tmp_path):
    calls = []
    def fake(*args):
        calls.append(args)
        return '{"MemoryLimit": false}'
    monkeypatch.setattr(sandbox, 'docker', fake)
    with pytest.raises(RuntimeError, match='unavailable'):
        sandbox.run_match(example_match(), tmp_path, 'fixture')
    assert [c[0] for c in calls] == ['info']

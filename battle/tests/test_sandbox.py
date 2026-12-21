"""Policy rejection and cleanup behavior without a Docker daemon."""

import json
from pathlib import Path
import signal

import pytest
from pydantic import ValidationError

from vizdoom_battle import sandbox
from vizdoom_battle.match_config import MatchConfig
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

"""Durable host ownership records; deletion always uses verified immutable Docker IDs."""

import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import time

OWNER, MATCH, RUNTIME = 'vizdoom.owner', 'vizdoom.match', 'vizdoom.runtime'
OWNER_TOKEN = re.compile(r'[0-9a-f]{32}\Z')


def sync_directory(path):
    fd = os.open(path, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic_json(path, value):
    path = Path(path)
    pending = path.with_suffix('.pending')
    with pending.open('w') as stream:
        json.dump(value, stream, indent=2)
        stream.flush()
        os.fsync(stream.fileno())
    pending.replace(path)
    sync_directory(path.parent)


def process_identity(pid):
    try:
        path = Path('/proc') / str(pid)
        return {'pid': pid, 'start': path.joinpath('stat').read_text().rsplit(')', 1)[1].split()[19],
                'uid': path.stat().st_uid,
                'boot': Path('/proc/sys/kernel/random/boot_id').read_text().strip()}
    except (OSError, IndexError):
        return None


def stop_process(identity):
    if not identity:
        return
    # A PID alone can refer to an unrelated process after restart/reboot.
    for sig, seconds in ((signal.SIGTERM, 4), (signal.SIGKILL, 2)):
        if process_identity(identity['pid']) != identity:
            return
        try:
            os.kill(identity['pid'], sig)
        except ProcessLookupError:
            return
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            current = process_identity(identity['pid'])
            if current != identity:
                return
            # Zombies own no resources; their parent will reap them.
            try:
                if Path(f"/proc/{identity['pid']}/stat").read_text().rsplit(')', 1)[1].split()[0] == 'Z':
                    return
            except FileNotFoundError:
                return
            time.sleep(.05)
    raise RuntimeError('owned process did not stop')


class StateLock:
    def __init__(self, root):
        self.root = Path(root).absolute()
        self.stream = None

    def __enter__(self):
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.root.is_symlink() or self.root.stat().st_uid != os.getuid() or self.root.stat().st_mode & 0o077:
            raise ValueError('state directory must be private and owned by the operator')
        self.stream = (self.root / 'lock').open('a')
        try:
            fcntl.flock(self.stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.stream.close()
            raise RuntimeError('another orchestrator owns this state directory') from None
        return self.root

    def __exit__(self, *args):
        self.stream.close()


class RecoveryUnverified(RuntimeError):
    def __init__(self, directory, step, targets):
        self.directory, self.step = Path(directory), step
        self.targets = [str(target) for target in targets]
        super().__init__(f'Battle {step} unverified for {self.directory.name}: {", ".join(self.targets)}')

    def report(self):
        resources = self.directory / 'resources'
        return {'containers_remaining': ['unverified'],
                'filesystem_remaining': [str(resources)] if os.path.lexists(resources) else [],
                'error': str(self), 'step': self.step, 'unverified': self.targets}


def recovery_jobs(root):
    jobs = root / 'jobs'
    try:
        mode = jobs.lstat().st_mode
    except FileNotFoundError:
        return  # A fresh state directory may have no jobs directory yet.
    except OSError as exc:
        raise RecoveryUnverified(jobs, 'ownership', [jobs]) from exc
    if not stat.S_ISDIR(mode):
        raise RecoveryUnverified(jobs, 'ownership', [jobs])
    try:
        directories = sorted(jobs.iterdir())
    except OSError as exc:
        raise RecoveryUnverified(jobs, 'ownership', [jobs]) from exc
    for directory in directories:
        try:
            if not stat.S_ISDIR(directory.lstat().st_mode):
                raise RecoveryUnverified(directory, 'ownership', [directory])
            # A legacy empty job or one still writing its first request cannot have started.
            published = any(path.name != 'request.pending' or not stat.S_ISREG(path.lstat().st_mode)
                            for path in directory.iterdir())
        except OSError as exc:
            raise RecoveryUnverified(directory, 'ownership', [directory]) from exc
        if published:
            yield directory


def job_ownership(directory):
    directory = Path(directory)
    root = directory.parent.parent
    if (directory.parent.name != 'jobs' or directory.parent.is_symlink()
            or not OWNER_TOKEN.fullmatch(directory.name) or directory.is_symlink()):
        raise RecoveryUnverified(directory, 'ownership', [directory])

    def read(path):
        try:
            if not path.is_file() or path.is_symlink():
                raise ValueError('expected a regular ownership record')
            return json.loads(path.read_text())
        except (OSError, ValueError) as exc:
            raise RecoveryUnverified(directory, 'ownership', [path]) from exc

    owner_path, request_path, manifest = root / 'owner.json', directory / 'request.json', directory / 'ownership.json'
    owner, request, recorded = read(owner_path), read(request_path), read(manifest)
    try:
        owner_id, match_id = owner['id'], request['job']['match']['match_id']
        if not OWNER_TOKEN.fullmatch(owner_id) or not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9._-]*', match_id):
            raise ValueError('invalid owner or match ID')
        expected = {OWNER: owner_id, MATCH: match_id, RUNTIME: f'vz-{directory.name}-server'}
        if recorded['labels'] != expected:
            raise ValueError('labels do not match the owner, request and job directory')
    except (KeyError, ValueError, TypeError) as exc:
        raise RecoveryUnverified(directory, 'ownership', [owner_path, request_path, manifest]) from exc
    return expected


def cleanup_containers(labels, *, before_remove=None):
    from vizdoom_battle.sandbox import docker, inspect
    if set(labels) != {OWNER, MATCH, RUNTIME} or any(not isinstance(v, str) or not v for v in labels.values()):
        raise RuntimeError('container ownership mismatch: owner, match and runtime labels are required')
    states, logs, remaining = {}, {}, []
    filters = [part for key, value in labels.items() for part in ('--filter', f'label={key}={value}')]
    # A daemon error must propagate, never masquerade as absence.
    ids = docker('ps', '-aq', '--no-trunc', *filters).splitlines()
    records = [inspect(container_id) for container_id in ids]
    runtime = '/' + labels[RUNTIME]
    names = {runtime, runtime + '-a', runtime + '-b'}
    for container_id, info in zip(ids, records, strict=True):
        actual = info['Config'].get('Labels') or {}
        if (any(actual.get(k) != v for k, v in labels.items()) or info['Id'] != container_id
                or not re.fullmatch(r'[0-9a-f]{64}', container_id) or info.get('Name') not in names):
            raise RuntimeError('container ownership mismatch')
    states = {info['Name'].lstrip('/'): info['State'] for info in records}
    if before_remove is not None:
        before_remove(states)
    owned = sorted(zip(ids, records, strict=True), key=lambda item: (item[1]['Name'] != runtime, item[1]['Name']))
    for container_id, info in owned:
        try:
            logs[info['Name'].lstrip('/')] = docker('logs', '--tail', '15', container_id, timeout=5)[-3000:]
        except Exception:
            pass
    servers = [container_id for container_id, info in owned if info['Name'] == runtime]
    agents = [container_id for container_id, info in owned if info['Name'] != runtime]
    server_stopped = True
    for container_id in servers:
        try:
            docker('rm', '--force', '--volumes', container_id, timeout=10)
        except Exception:
            remaining.append(container_id)
            server_stopped = False
    if server_stopped and servers and agents:
        present = set(docker('ps', '-aq', '--no-trunc', *filters).splitlines())
        still_present = [container_id for container_id in servers if container_id in present]
        if still_present:
            remaining.extend(still_present)
            server_stopped = False
    if server_stopped:
        for container_id in agents:
            try:
                docker('rm', '--force', '--volumes', container_id, timeout=10)
            except Exception:
                remaining.append(container_id)
    else:
        remaining.extend(agents)
    # Confirm against the daemon even when every rm appeared successful.
    remaining = sorted(set(remaining + docker('ps', '-aq', '--no-trunc', *filters).splitlines()))
    return states, logs, remaining


def checkpoint_recording(directory, recording, *, states, logs):
    # Keep the verified metadata if interrupted after removing the source.
    atomic_json(directory / 'recovery.json', {'states': states, 'logs': logs,
                'containers_remaining': [], 'filesystem_remaining': [str(directory / 'resources')],
                'recording': recording})


def recover_job(directory):
    from vizdoom_battle.docker_creation import creation_lock, confirm_creation
    from vizdoom_battle.lifecycle import check_ingress, fence_worker, ingress_state, worker_state

    directory = Path(directory)
    labels = job_ownership(directory)
    resources = directory / 'resources'
    if resources.is_symlink():
        raise RecoveryUnverified(directory, 'ownership', [resources])
    worker, identity = worker_state(directory, labels)
    check_ingress(directory, *ingress_state(directory, labels))
    with fence_worker(directory, labels, worker, identity), creation_lock(directory):
        request = json.loads((directory / 'request.json').read_text())['job']
        competition = request['match'].get('game_profile', {}).get('id') == 'competition-ai-vs-ai'
        if competition:
            from vizdoom_battle.match_config import MatchConfig
            from vizdoom_battle.sandbox import (SandboxPolicy, checkpoint_competition_result,
                                                checkpoint_competition_start, checkpoint_prestart_oom)
            match = MatchConfig.model_validate(request['match'])
            policy = SandboxPolicy.model_validate(request['policy'])
            try:
                checkpoint_competition_result(directory, match, policy)
            except RecoveryUnverified:
                # Stop the writers even if the first read fails. The last read
                # must succeed before any result files can be removed.
                pass
        human = directory / 'human-process.json'
        if human.exists():
            stop_process(json.loads(human.read_text()))
        confirm_creation(directory, labels)
        if competition:
            states, logs, remaining = cleanup_containers(
                labels, before_remove=lambda states: checkpoint_prestart_oom(directory, labels, states))
            if not remaining:
                checkpoint_competition_result(directory, match, policy)
                checkpoint_competition_start(directory)
        else:
            states, logs, remaining = cleanup_containers(labels)
    filesystem_remaining = []
    prior = directory / 'recovery.json'
    recording = json.loads(prior.read_text()).get('recording') if prior.exists() else None
    error = None
    if not remaining:
        try:
            if resources.is_symlink():
                raise ValueError('resource directory is a symlink')
            history = resources / 'results/recordings/history.jsonl'
            if history.exists():
                from vizdoom_battle.match_config import MatchConfig
                from vizdoom_battle.recording import recover_history
                match = MatchConfig.model_validate(json.loads((directory / 'request.json').read_text())['job']['match'])
                recording = recover_history(history, directory / 'recordings' / match.recording.directory /
                                            match.match_id / 'history.jsonl', match.recording.max_bytes)
                if recording:
                    checkpoint_recording(directory, recording, states=states, logs=logs)
            if resources.exists():
                shutil.rmtree(resources)
        except (OSError, ValueError) as exc:
            filesystem_remaining.append(str(resources))
            error = f'{type(exc).__name__}: {exc}'[:1000]
    else:
        filesystem_remaining.append(str(resources))
    result = {'states': states, 'logs': logs, 'containers_remaining': remaining,
              'filesystem_remaining': filesystem_remaining, 'recording': recording}
    if error is not None:
        result['error'] = error
    atomic_json(prior, result)
    return result

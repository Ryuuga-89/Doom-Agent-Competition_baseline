"""Host-only proofs that a worker or Human relay cannot outlive recovery."""

from contextlib import contextmanager, nullcontext
import fcntl
import json
import os
from pathlib import Path
import stat

from vizdoom_battle.ownership import MATCH, RUNTIME, RecoveryUnverified, atomic_json, process_identity, stop_process

PROTOCOL = 'worker_lifecycle'
WORKER = 'worker-lifecycle.json'
WORKER_LOCK = 'worker.lock'
INGRESS = 'ingress-lifecycle.json'


def _read(directory, filename, step):
    path = directory / filename
    try:
        if not path.is_file() or path.is_symlink():
            raise ValueError('expected a regular lifecycle record')
        return json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        raise RecoveryUnverified(directory, step, [path]) from exc


def _request(directory):
    return _read(directory, 'request.json', 'ownership')


def admit_worker(directory, runtime):
    path = directory / WORKER_LOCK
    path.touch(mode=0o600, exist_ok=False)
    atomic_json(directory / WORKER, {'runtime': runtime, 'state': 'admitted', 'lock_ino': path.stat().st_ino})


def permit_worker(directory, identity):
    record = _read(directory, WORKER, 'worker')
    atomic_json(directory / WORKER, {**record, 'state': 'permitted', 'identity': identity})


def _identity(directory, record, path):
    if (not isinstance(record, dict) or type(record.get('pid')) is not int or record['pid'] <= 0
            or record.get('uid') != os.getuid() or not isinstance(record.get('start'), str)
            or not record['start'].isdigit() or not isinstance(record.get('boot'), str) or not record['boot']):
        raise RecoveryUnverified(directory, 'worker', [path])
    return record


def worker_state(directory, labels):
    """Read the admission proof before either recovery path changes the job."""
    request = _request(directory)
    path = directory / WORKER
    pid_file = directory / 'worker.json'
    current = request.get(PROTOCOL)
    if current is not None and (type(current) is not int or current != 1):
        raise RecoveryUnverified(directory, 'worker', [directory / 'request.json'])
    if current == 1 or os.path.lexists(path):
        record = _read(directory, WORKER, 'worker')
        if (not isinstance(record, dict) or record.get('runtime') != labels[RUNTIME]
                or record.get('state') not in ('admitted', 'permitted', 'closed')
                or (current != 1 and record.get('state') != 'closed')):
            raise RecoveryUnverified(directory, 'worker', [path])
        if current == 1:
            lock = directory / WORKER_LOCK
            try:
                info = lock.lstat()
                if not stat.S_ISREG(info.st_mode) or info.st_ino != record.get('lock_ino'):
                    raise ValueError('worker lock does not match admission')
            except (OSError, ValueError) as exc:
                raise RecoveryUnverified(directory, 'worker', [lock, path]) from exc
        identity = None
        if record['state'] == 'permitted':
            identity = _identity(directory, record.get('identity'), path)
            if os.path.lexists(pid_file) and _read(directory, pid_file.name, 'worker') != identity:
                raise RecoveryUnverified(directory, 'worker', [pid_file, path])
        return record, identity

    before_worker = {'request.json', 'ownership.json', 'worker.log', 'worker.json'}
    entries = {entry.name for entry in directory.iterdir()}
    if os.path.lexists(pid_file):
        identity = _read(directory, pid_file.name, 'worker')
        if identity is not None:
            return {}, _identity(directory, identity, pid_file)
        if entries <= before_worker:
            return {}, None  # The old parent withheld the handshake on a null PID record.
    elif entries <= before_worker - {'worker.log', 'worker.json'}:
        return {}, None
    raise RecoveryUnverified(directory, 'worker', [pid_file])


@contextmanager
def worker_lock(directory, inode):
    path = directory / WORKER_LOCK
    try:
        fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW)
    except OSError as exc:
        raise RecoveryUnverified(directory, 'worker', [path]) from exc
    try:
        if os.fstat(fd).st_ino != inode:
            raise RecoveryUnverified(directory, 'worker', [path])
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RecoveryUnverified(directory, 'worker', [path]) from exc
        yield
    finally:
        os.close(fd)


def close_worker(directory, runtime, record):
    atomic_json(directory / WORKER, {**record, 'runtime': runtime, 'state': 'closed'})


@contextmanager
def fence_worker(directory, labels, record, identity):
    if identity is not None:
        try:
            stop_process(identity)
        except (OSError, RuntimeError) as exc:
            raise RecoveryUnverified(directory, 'worker', [directory / 'worker.json', directory / WORKER]) from exc
    lock = worker_lock(directory, record['lock_ino']) if 'lock_ino' in record else nullcontext()
    with lock:
        if record.get('state') != 'closed':
            close_worker(directory, labels[RUNTIME], record)
        yield


def ingress_phase(directory, route, phase):
    atomic_json(directory / INGRESS, {**route, 'phase': phase})


def ingress_state(directory, labels):
    request = _request(directory)
    original = directory / 'ingress.json'
    ledger = directory / INGRESS
    human = request['job'].get('human_launch') is not None
    phase = None
    route = None
    if os.path.lexists(ledger):
        entry = _read(directory, INGRESS, 'ingress')
        if not isinstance(entry, dict) or entry.get('phase') not in ('unregistered', 'registering', 'revoked'):
            raise RecoveryUnverified(directory, 'ingress', [ledger])
        phase = entry['phase']
        route = {key: value for key, value in entry.items() if key != 'phase'}
        if ((phase != 'unregistered' or os.path.lexists(original))
                and _read(directory, original.name, 'ingress') != route):
            raise RecoveryUnverified(directory, 'ingress', [ledger, original])
    elif human and request.get(PROTOCOL) == 1:
        raise RecoveryUnverified(directory, 'ingress', [ledger])
    elif human or os.path.lexists(original):
        route = _read(directory, original.name, 'ingress')

    if route is not None:
        try:
            state = Path(route['state'])
            slots = route.get('slots', [1])
            if not state.is_absolute() or route['match_id'] != labels[MATCH] or not slots or any(
                    type(slot) is not int or slot not in (0, 1) for slot in slots):
                raise ValueError('invalid ingress relationship')
            if human:
                expected = [p['slot'] for p in request['job']['match']['participants'] if p['kind'] == 'human']
                if sorted(slots) != sorted(expected):
                    raise ValueError('recorded ingress slots differ from original job')
        except (KeyError, TypeError, ValueError) as exc:
            raise RecoveryUnverified(directory, 'ingress', [ledger if phase else original]) from exc
    return route, phase


def check_ingress(directory, route, phase, *, after_revocation=False):
    if route is None:
        return
    if phase == 'registering' and not after_revocation:
        raise RecoveryUnverified(directory, 'ingress', [directory / INGRESS])
    state = Path(route['state'])
    markers = [state / 'routes' / f"{route['match_id']}-{slot}" for slot in route.get('slots', [1])]
    pending = [path for path in [state / 'docker-creation.json', *markers] if os.path.lexists(path)]
    marker = state / 'ingress-v1'
    if not marker.is_file() or marker.is_symlink():
        pending.append(marker)
    if pending:
        raise RecoveryUnverified(directory, 'ingress', pending)

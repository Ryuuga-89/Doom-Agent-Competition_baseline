"""Serialize Docker creation with recovery of the same owned Battle job."""

from contextlib import contextmanager
import fcntl
import json
import os
import re
from time import time
import uuid

from vizdoom_battle.ownership import RUNTIME, RecoveryUnverified, atomic_json, sync_directory

JOURNAL = 'docker-create.json'
OPERATION = 'vizdoom.creation'
CONTAINER_ID = re.compile(r'[0-9a-f]{64}\Z')


@contextmanager
def creation_lock(directory):
    path = directory / 'docker-create.lock'
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RecoveryUnverified(directory, 'creation', [path]) from exc
        yield fd
    finally:
        os.close(fd)


def _finish(directory):
    (directory / JOURNAL).unlink()
    sync_directory(directory)


def create_container(directory, name, args, *, timeout):
    from vizdoom_battle.sandbox import docker

    with creation_lock(directory) as fd:
        journal = directory / JOURNAL
        if os.path.lexists(journal):
            raise RecoveryUnverified(directory, 'creation', [journal])
        token = uuid.uuid4().hex
        atomic_json(journal, {'name': name, 'token': token})
        # The Docker CLI retains the same flock if the worker dies. A CLI error
        # cannot establish that the daemon stopped processing its request.
        container_id = docker('create', '--label', f'{OPERATION}={token}', *args,
                              timeout=timeout, pass_fds=(fd,))
        if not CONTAINER_ID.fullmatch(container_id):
            raise RecoveryUnverified(directory, 'creation', [name])
        _finish(directory)
        return container_id


def confirm_creation(directory, labels):
    """Require the original operation's object and daemon create event after an ambiguous exit."""
    from vizdoom_battle.sandbox import docker, inspect

    journal = directory / JOURNAL
    if not os.path.lexists(journal):
        return
    target = journal
    try:
        if not journal.is_file() or journal.is_symlink():
            raise ValueError('invalid creation journal')
        operation = json.loads(journal.read_text())
        name, token = operation['name'], operation['token']
        runtime = labels[RUNTIME]
        if name not in (runtime, runtime + '-a', runtime + '-b') or not re.fullmatch(r'[0-9a-f]{32}', token):
            raise ValueError('creation operation does not belong to this job')
        target = name
        ids = docker('ps', '-aq', '--no-trunc', '--filter', f'label={OPERATION}={token}').splitlines()
        if len(ids) != 1 or not CONTAINER_ID.fullmatch(ids[0]):
            raise ValueError('daemon has no unique created container for the operation')
        container_id = ids[0]
        record = inspect(container_id)
        actual = record['Config'].get('Labels') or {}
        if record['Id'] != container_id or record['Name'] != '/' + name or any(
                actual.get(key) != value for key, value in (labels | {OPERATION: token}).items()):
            raise ValueError('container ownership does not match the creation operation')
        events = docker('events', '--since', '1', '--until', f'{time():.9f}', '--format', '{{json .}}',
                        '--filter', 'type=container', '--filter', 'event=create',
                        '--filter', f'container={container_id}')
        if not any(event['Type'] == 'container' and event['Action'] == 'create'
                   and event['Actor']['ID'] == container_id for event in map(json.loads, events.splitlines())):
            raise ValueError('no daemon creation event for the owned container')
    except Exception as exc:
        raise RecoveryUnverified(directory, 'creation', [target]) from exc
    _finish(directory)

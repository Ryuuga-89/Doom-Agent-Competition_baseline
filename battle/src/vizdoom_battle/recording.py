"""Bounded trusted-server JSONL recording of public I/O only."""

import base64
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
from tempfile import NamedTemporaryFile


class Recorder:
    def __init__(self, config, root):
        self.config = config
        self.path = Path(root) / 'history.jsonl'
        self.bytes = self.records = 0
        self.truncated = False
        self.error = None
        self.stream = None
        if config.events or config.actions or config.observations:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.stream = self.path.open('xb', buffering=0)

    def write(self, kind, **data):
        if self.stream is None or self.truncated or self.error:
            return
        if not getattr(self.config, kind):
            return
        payload = (json.dumps({'schema_version': 1, 'kind': kind, **data},
                              separators=(',', ':'), allow_nan=False) + '\n').encode()
        if self.bytes + len(payload) > self.config.max_bytes:
            self.truncated = True
            return
        try:
            written = self.stream.write(payload)
            if written != len(payload):
                self.bytes += written
                self.error = 'ShortWrite'
                return
            self.stream.flush()  # Complete lines survive an abnormal match termination.
            self.bytes += len(payload)
            self.records += 1
        except OSError as exc:
            self.error = type(exc).__name__

    def observations(self, frames, initial=False):
        if not self.config.observations or self.truncated or self.error:
            return
        for slot, frame in enumerate(frames):
            obs = frame.observation
            if obs is not None:
                self.write('observations', slot=slot, tic=obs.tic, initial=initial,
                           measurements=dict(obs.measurements), image_base64=base64.b64encode(obs.image).decode())

    def close(self):
        if self.stream:
            try:
                self.stream.close()
            except OSError as exc:
                self.error = type(exc).__name__
        return {'format': 'jsonl-v1', 'bytes': self.bytes, 'records': self.records,
                'max_bytes': self.config.max_bytes, 'truncated': self.truncated, 'error': self.error,
                'sha256': hashlib.sha256(self.path.read_bytes()).hexdigest() if self.stream else None,
                'measured_at': 'controller_exit', 'partial': True}


def _file_sha256(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def recover_history(source, destination, max_bytes):
    """Recover bounded history idempotently without replacing unrelated data."""
    source, destination = Path(source), Path(destination)
    if not source.exists():
        return None
    if source.is_symlink() or not source.is_file():
        raise ValueError('invalid recording file')
    size = source.stat().st_size
    if size > max_bytes:
        raise ValueError('invalid recording file')
    digest = _file_sha256(source)
    recovered = {'path': str(destination), 'recovered_bytes': size, 'recovered_sha256': digest}
    destination.parent.mkdir(parents=True, exist_ok=True)
    if not os.path.lexists(destination):
        with NamedTemporaryFile(dir=destination.parent, prefix='.recording-', suffix='.tmp',
                                delete_on_close=False) as target:
            with source.open('rb') as stream:
                shutil.copyfileobj(stream, target)
            target.close()
            pending = Path(target.name)
            if pending.stat().st_size != size or _file_sha256(pending) != digest:
                raise OSError('recording recovery hash mismatch')
            try:
                os.link(pending, destination)
            except FileExistsError:
                # Another recovery may have published the same recording.
                pass
            else:
                return recovered
    existing = destination.lstat()
    if (not stat.S_ISREG(existing.st_mode) or existing.st_size != size
            or _file_sha256(destination) != digest):
        raise ValueError(f'recording destination collision: {destination}')
    return recovered

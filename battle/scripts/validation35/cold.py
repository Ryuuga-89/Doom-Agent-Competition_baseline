"""Targeted advisory eviction only; never drop host-wide caches or stop workloads."""
import json
import os
from pathlib import Path

files = count = size = 0
errors = []
for root in (Path('/app/.venv/lib/python3.12/site-packages'), Path('/model')):
    for path in root.rglob('*'):
        if path.is_file():
            files += 1
            try:
                with path.open('rb') as stream:
                    os.posix_fadvise(stream.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
                count += 1
                size += path.stat().st_size
            except OSError as exc:
                errors.append({'path': str(path), 'error': type(exc).__name__})
print(json.dumps({'requested_files': files, 'advised_files': count, 'bytes': size,
                  'errors': errors, 'scope': 'SF image site-packages and model only; advisory, not proof of eviction'}))

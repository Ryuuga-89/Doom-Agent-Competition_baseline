"""Measure INIT and first Action deadlines inside the Server worker threads."""
import json
from pathlib import Path
import subprocess
import sys

children = []
for fault in ('silent_init', 'timeout'):
    label = 'threaded-' + fault.replace('_', '-')
    log = (Path('artifacts/issue35')/(label+'.log')).open('w')
    process = subprocess.Popen([sys.executable, 'scripts/validation35/run.py', '--output',
        'artifacts/issue35/'+label, '--server', 'vizdoom-startup-after:issue35',
        '--label', label, '--fault', fault], stdout=log, stderr=log)
    children.append((process, log, label))
for process, log, label in children:
    process.wait(timeout=120)
    log.close()
    assert process.returncode == 0, label
    path = Path('artifacts/issue35')/label
    raw = json.loads((path/'raw.json').read_text())
    assert not raw['completed'] and raw['failure_class'] == 'agent_timeout', label
    assert not any(json.loads((path/'audit.json').read_text()).values()), label

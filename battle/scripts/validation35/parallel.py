"""Two independent measured matches; CPU reservation 8, RAM limit total 4 GiB."""
import argparse
from pathlib import Path
import subprocess
import sys

p = argparse.ArgumentParser()
p.add_argument('--phase', required=True)
p.add_argument('--server', required=True)
a = p.parse_args()
children = []
for i in range(2):
    label = f'{a.phase}-parallel-{i}'
    log = (Path('artifacts')/f'issue35-{label}.log').open('w')
    child = subprocess.Popen([sys.executable, 'scripts/validation35/run.py',
        '--output', f'artifacts/issue35/{label}', '--server', a.server, '--label', label,
        '--slot', str(i)], stdout=log, stderr=log)
    children.append((child, log))
for child, log in children:
    child.wait(timeout=420)
    log.close()
if any(c.returncode for c, _ in children):
    raise SystemExit(1)

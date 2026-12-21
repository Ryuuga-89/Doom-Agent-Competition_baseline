"""Finite local acceptance campaign, no automatic retries and no paid resources."""
import hashlib
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

from vizdoom_battle.sandbox import SandboxPolicy, docker

HERE = Path(__file__).resolve().parent
ROOT = Path('artifacts/issue35')


def save(name, data):
    target = ROOT/(name+'.json')
    temporary = target.with_suffix('.tmp')
    temporary.write_text(json.dumps(data, indent=2)+'\n')
    temporary.replace(target)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--run-id', required=True)
    args = parser.parse_args()
    ROOT.mkdir(parents=True, exist_ok=True)
    baseline = docker('ps', '-aq').splitlines()
    before_ipc = sorted(p.name for p in Path('/dev/shm').glob('*vizdoom*'))
    sources = [p for directory in (Path('src'), HERE, Path('../training/src')) for p in directory.rglob('*.py')]
    save('environment-'+args.run_id, dict(started_unix=time.time(), git=subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip(),
        sources={str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in sources},
        assets={str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in Path('artifacts/scenario').iterdir() if p.is_file()},
        images={tag: json.loads(docker('image', 'inspect', tag))[0]['Id'] for tag in (
            'vizdoom-battle:issue26', 'vizdoom-startup-before:issue35', 'vizdoom-startup-after:issue35',
            'vizdoom-random-agent:issue26', 'vizdoom-sf-checkpoint:issue8')},
        baseline_containers=baseline, baseline_ipc=before_ipc, cpu_count=os.cpu_count(),
        policy=SandboxPolicy(memory=512*1024**2).model_dump(),
        budget=dict(max_matches=2, cpus=8, memory=4*1024**3, campaign_seconds=1500, retries=0)))
    # Every normal match uses standard MAP01, K=1, 8,400 tic.
    phases = [
        [('before-cold', True, None, 0, 0)],
        [('after-cold', True, None, 0, 0)],
        [('after-warm-final', False, None, 0, 0)],
        [('after-parallel-0', False, None, 0, 0), ('after-parallel-1', False, None, 0, 1)],
        [('before-delayed', False, None, 12, 0)],
        [('after-delayed', False, None, 45, 1)],
        [('after-never', False, 'never', 0, 0), ('after-silent-init', False, 'silent_init', 0, 0)],
        [('after-timeout', False, 'timeout', 0, 0), ('after-exit', False, 'exit', 0, 0)],
        [('after-server-kill', False, 'server_kill', 0, 0), ('after-wall', False, 'wall', 0, 0)],
    ]
    rows = []
    start = time.monotonic()
    for phase in phases:
        memory = dict((line.split(':')[0], int(line.split()[1])*1024) for line in Path('/proc/meminfo').read_text().splitlines())
        if memory['MemAvailable'] < 6*1024**3 or shutil.disk_usage(ROOT).free < 10*1024**3 or time.monotonic()-start > 1500:
            raise RuntimeError('campaign safety limit')
        children = []
        for label, cold, fault, delay, slot in phase:
            label += '-' + args.run_id
            save('status', dict(state='running', phase=label, completed=len(rows),
                                total=sum(len(p) for p in phases), heartbeat=time.time()))
            if cold:
                # Advisory on these image files only. No root/global cache operations.
                cache = docker('run', '--rm', '--label', 'vizdoom.validation=issue35-cold',
                    *SandboxPolicy(memory=512*1024**2).flags(21001, 22001),
                    '--entrypoint', 'python', 'vizdoom-sf-checkpoint:issue8', '-c',
                    (HERE/'cold.py').read_text(), timeout=120)
                save(label+'-cache', json.loads(cache))
            command = [sys.executable, str(HERE/'run.py'), '--output', str(ROOT/label),
                '--server', 'vizdoom-startup-'+('before' if label.startswith('before') else 'after')+':issue35',
                '--label', label, '--slot', str(slot), '--delay', str(delay)]
            if fault:
                command += ['--fault', fault]
            log = (ROOT/(label+'.log')).open('w')
            child = subprocess.Popen(command, stdout=log, stderr=log)
            children.append((child, log, label, fault))
        for child, log, label, fault in children:
            try:
                child.wait(timeout=420)
            except subprocess.TimeoutExpired:
                child.terminate()
                child.wait(timeout=120)
                raise
            finally:
                log.close()
            if child.returncode:
                raise RuntimeError('validation child failed: '+label)
            raw = json.loads((ROOT/label/'raw.json').read_text())
            audit = json.loads((ROOT/label/'audit.json').read_text())
            cleanup = not any(audit.values())
            if raw.get('cleanup'):
                c = raw['cleanup']
                cleanup = cleanup and c.get('workers_alive') == [] and c.get('engines_alive') == {} and c.get('owned_ipc_remaining') == []
            expected = {'never': 'startup_timeout', 'silent_init': 'agent_timeout', 'timeout': 'agent_timeout',
                        'exit': 'agent_crash', 'server_kill': 'server_crash', 'wall': 'wall_timeout'}.get(fault)
            if label.startswith('before-delayed-'):
                expected = 'startup_timeout'
            passed = cleanup and (raw['failure_class'] == expected and not raw['completed'] if expected else
                raw['completed'] and raw.get('game_tics') == 8400 and raw.get('invalid_actions') == [0, 0])
            row = dict(label=label, pass_gate=passed, cleanup=cleanup, expected_failure=expected,
                actual_failure=raw['failure_class'], completed=raw['completed'], tics=raw.get('game_tics'),
                runtime_seconds=raw['runtime']['elapsed_seconds'], host_load=os.getloadavg())
            rows.append(row)
            save('campaign-'+args.run_id, rows)
            if not passed:
                save('status', dict(state='failed', phase=label, completed=len(rows), detail=row))
                raise RuntimeError('acceptance gate failed: '+label)
    after = docker('ps', '-aq').splitlines()
    save('final-audit-'+args.run_id, dict(new_containers=sorted(set(after)-set(baseline)),
        new_host_ipc=sorted(set(p.name for p in Path('/dev/shm').glob('*vizdoom*'))-set(before_ipc)),
        uds_remaining=[str(p) for p in ROOT.glob('*/state/resources/*/uds/agent.sock')],
        resources_remaining=[str(p) for p in ROOT.glob('*/state/resources')],
        elapsed_seconds=time.monotonic()-start))
    save('status', dict(state='finished', completed=len(rows), pass_gate=all(r['pass_gate'] for r in rows)))


if __name__ == '__main__':
    main()

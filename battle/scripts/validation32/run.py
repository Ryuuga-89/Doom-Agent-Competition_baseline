"""Bounded CPU-only campaign; public evaluation in a supervised child, no retries."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import time

from jsonschema import Draft202012Validator
from vizdoom_battle.evaluation import MatchConfig, Limits, SandboxPolicy
from vizdoom_battle.ownership import atomic_json, process_identity
from vizdoom_battle.profiles import AI_VS_AI, verify_scenario_assets
from vizdoom_battle.sandbox import docker

GIB = 1024**3
IMAGES = dict(server='vizdoom-battle:issue26', random='vizdoom-random-agent:issue26',
              visual='vizdoom-visual:issue29', sf='vizdoom-sf-checkpoint:issue8')


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def snapshot():
    return {'containers': docker('ps', '-aq', '--no-trunc').splitlines(),
            'ipc': sorted(p.name for p in Path('/dev/shm').glob('*vizdoom*'))}


def cleanup_ok(r):
    c = r['cleanup']
    e, rt = c.get('engine') or {}, c['runtime']
    return (all(rt.get(k) == [] for k in ('containers_remaining', 'filesystem_remaining'))
            and e.get('workers_alive') == [] and e.get('engines_alive') == {}
            and e.get('owned_ipc_remaining') == [])


def config(index, mode, seed, repeat=0):
    # A/B are named roles of the SAME immutable VisualAgent policy. Alternating
    # role labels permits descriptive slot checks, not a distinct-policy A/B test.
    names = ['A', 'B'] if repeat % 2 == 0 else ['B', 'A']
    return MatchConfig.model_validate({'match_id': f'v32-{mode}-{index:03d}', 'seed': seed,
        'game_profile': {'id': 'duel-ai-vs-ai', 'version': '1.0.0'},
        'participants': [{'slot': i, 'id': names[i] if mode == 'visual' else f'{mode}-{i}',
                          'kind': 'ai', 'image': IMAGES['sf' if mode == 'sf' and i == 0 else
                                                       ('random' if mode == 'sf' else mode)]} for i in (0, 1)],
        'sandbox_policy': {'id': 'default-cpu', 'version': '1.0.0'}})


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--state', type=Path, required=True)
    p.add_argument('--phase', choices=['full', 'visual'], default='full')
    a = p.parse_args()
    a.output = a.output.resolve()
    a.output.mkdir(parents=True, exist_ok=False)
    a.state.mkdir(mode=0o700, parents=True, exist_ok=False)
    assets = Path('artifacts/scenario').resolve()
    verify_scenario_assets(AI_VS_AI, assets)
    limits = Limits(max_concurrent=2, cpus=8, memory=4*GIB)
    policy = SandboxPolicy(memory=512*1024**2)
    atomic_json(a.output/'limits.json', limits.model_dump())
    atomic_json(a.output/'policy.json', policy.model_dump())
    validator = Draft202012Validator(json.loads(Path('../docs/schemas/match-result.schema.json').read_text()))
    baseline = snapshot()
    environment = {'git_sha': subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip(),
        'platform': platform.platform(), 'python': platform.python_version(), 'logical_cpus': os.cpu_count(),
        'docker_version': docker('version', '--format', '{{.Server.Version}}'),
        'profile': AI_VS_AI.model_dump(mode='json'), 'baseline': baseline,
        'images': {k: json.loads(docker('image', 'inspect', v))[0]['Id'] for k, v in IMAGES.items()},
        'assets': {p.name: {'bytes': p.stat().st_size, 'sha256': sha(p)} for p in assets.iterdir() if p.is_file()},
        'source_sha256': {str(p): sha(p) for root in ['src', 'scripts/validation32', 'scripts/validation29']
                          for p in sorted(Path(root).rglob('*.py'))},
        'contract': {'phase': a.phase, 'random_stages_cumulative': [10, 30, 100] if a.phase=='full' else [], 'statistics': '3 seeds x 10 repeats; identical visual policy, role swap every repeat',
            'seeds': [42, 123, 2026], 'sf_matches': 2 if a.phase=='full' else 0, 'tics': 8400, 'limits': limits.model_dump(),
            'policy': policy.model_dump(), 'retries': 0, 'recording': 'OFF',
            'stop': {'available_ram_below_bytes': 6*GIB, 'free_disk_below_bytes': 10*GIB,
                     'output_and_state_above_bytes': 2*GIB, 'campaign_wall_seconds': 7200,
                     'any_failed_match_or_cleanup': True}, 'paid_resources': False}}
    atomic_json(a.output/'environment.json', environment)
    stages = []
    for label, start, end in [('smoke10', 0, 10), ('to30', 10, 30), ('to100', 30, 100)]:
        # Finite ten-job batches; phase expansion requires all previous gates.
        for first in range(start, end, 10):
            stages.append((f'{label}-{first:03}', [(config(i, 'random', [42, 123, 2026][i%3]), 0)
                                                 for i in range(first, min(first+10, end))]))
    stages.append(('sf', [(config(i, 'sf', 42+i), i) for i in range(2)]))
    for repeat in range(10):
        stages.append((f'visual-{repeat:02}', [(config(repeat*3+j, 'visual', seed, repeat), repeat)
                                             for j, seed in enumerate([42, 123, 2026])]))
    if a.phase == 'visual':
        stages = [(label, cases) for label, cases in stages if label.startswith('visual')]
    planned = sum(len(cases) for _, cases in stages)
    report = {'started_unix': time.time(), 'planned': planned, 'matches': [], 'batches': [], 'failures': []}
    containers, identities = {}, {}
    stop = None
    with (a.output/'timeseries.jsonl').open('w', buffering=1) as series:
        for label, cases in stages:
            if stop:
                break
            state = a.state/label
            cfg = a.output/(label+'-config.json')
            atomic_json(cfg, [m.model_dump(mode='json') for m, _ in cases])
            command = [sys.executable, '-m', 'vizdoom_battle.evaluation', '--config', str(cfg),
                       '--assets', str(assets), '--server-image', IMAGES['server'], '--state-dir', str(state),
                       '--limits', str(a.output/'limits.json'), '--policy', str(a.output/'policy.json')]
            with (a.output/(label+'.log')).open('w') as log:
                process = subprocess.Popen(command, stdout=log, stderr=log)
                started = time.time()
                try:
                    while process.poll() is None:
                        now = time.time()
                        mem = dict((x.split(':')[0], int(x.split()[1])*1024) for x in Path('/proc/meminfo').read_text().splitlines())
                        size = sum(p.stat().st_size for root in (a.output, a.state) for p in root.rglob('*') if p.is_file())
                        row = {'at': now, 'batch': label, 'host_available_ram_bytes': mem['MemAvailable'],
                               'host_load': os.getloadavg(), 'free_disk_bytes': shutil.disk_usage(a.output).free,
                               'state_free_bytes': shutil.disk_usage(a.state).free, 'output_state_bytes': size, 'containers': {}}
                        owner_path = state/'owner.json'
                        if owner_path.exists():
                            owner = json.loads(owner_path.read_text())['id']
                            ids = docker('ps', '-aq', '--no-trunc', '--filter', 'label=vizdoom.owner='+owner).splitlines()
                            for cid in ids:
                                if cid not in containers:
                                    info = json.loads(docker('inspect', cid))[0]
                                    containers[cid] = {k: info[k] for k in ('Name', 'Image', 'HostConfig', 'Mounts')}
                                    containers[cid]['labels'] = info['Config'].get('Labels', {})
                                cg = Path('/sys/fs/cgroup/system.slice')/f'docker-{cid}.scope'
                                try:
                                    cpu = dict(x.split() for x in (cg/'cpu.stat').read_text().splitlines())
                                    row['containers'][cid] = {'cpu_seconds': int(cpu['usage_usec'])/1e6,
                                        'memory_bytes': int((cg/'memory.current').read_text()),
                                        'memory_peak_bytes': int((cg/'memory.peak').read_text())}
                                except FileNotFoundError:
                                    pass  # Removed between discovery and cgroup read.
                        for path in (state/'jobs').glob('*/worker.json'):
                            identity = json.loads(path.read_text())
                            if identity:
                                identities[str(identity['pid'])] = identity
                        # Fail closed immediately after an observed failed result.
                        for path in (state/'jobs').glob('*/result.json'):
                            raw = json.loads(path.read_text())
                            if not raw.get('completed'):
                                stop = 'observed_failed_match'
                        if mem['MemAvailable'] < 6*GIB or row['free_disk_bytes'] < 10*GIB or row['state_free_bytes'] < GIB or size > 2*GIB:
                            stop = 'resource_safety_limit'
                        if now-report['started_unix'] > 7200:
                            stop = 'campaign_wall_limit'
                        if sum(c['memory_bytes'] for c in row['containers'].values()) > 4*GIB:
                            stop = 'measured_container_memory_budget'
                        series.write(json.dumps(row)+'\n')
                        status = json.loads((state/'status.json').read_text()) if (state/'status.json').exists() else {}
                        atomic_json(a.output/'status.json', {'phase': label, 'completed': len(report['matches']),
                            'current_batch': status, 'heartbeat': now, 'stop': stop})
                        if stop:
                            process.terminate()  # Orchestrator handles SIGTERM and owns cleanup.
                            break
                        time.sleep(2)
                    code = process.wait(timeout=180)
                except BaseException:
                    process.terminate()
                    process.wait(timeout=180)
                    raise
            events = [json.loads(x) for x in (state/'events.jsonl').read_text().splitlines()]
            atomic_json(a.output/(label+'-events.json'), events)
            result_path = state/'evaluation.json'
            results = json.loads(result_path.read_text())['results'] if result_path.exists() else {}
            for match, repeat in cases:
                r = results.get(match.match_id)
                entry = {'batch': label, 'repeat': repeat, 'mode': 'visual' if label.startswith('visual') else ('sf' if label=='sf' else 'random'),
                         'match_id': match.match_id, 'seed': match.seed, 'result': r}
                report['matches'].append(entry)
                if r:
                    validator.validate(r)
                if not r or not r['completed'] or r['game_tics'] != 8400 or not cleanup_ok(r) or r['invalid_actions'] != [0, 0]:
                    stop = stop or 'result_gate_failed'
                    report['failures'].append(entry)
            final = snapshot()
            owned = [cid for cid in final['containers'] if cid in containers]
            residual_paths = [str(p) for p in (state/'jobs').glob('*/resources')]
            worker_remaining = [i for i in identities.values() if process_identity(i['pid']) == i]
            batch = {'label': label, 'exit_code': code, 'started_unix': started, 'ended_unix': time.time(),
                     'state': str(state), 'containers_remaining': owned, 'resources_remaining': residual_paths,
                     'workers_remaining': worker_remaining, 'new_host_ipc': sorted(set(final['ipc'])-set(baseline['ipc']))}
            report['batches'].append(batch)
            if code or owned or residual_paths or worker_remaining or batch['new_host_ipc']:
                stop = stop or 'batch_or_cleanup_gate_failed'
            atomic_json(a.output/'results.json', report)
    report.update(ended_unix=time.time(), stop=stop, verdict='PASS' if not stop and len(report['matches'])==planned else 'PARTIAL',
                  final_snapshot=snapshot(), unexecuted=planned-sum(m['result'] is not None for m in report['matches']))
    atomic_json(a.output/'results.json', report)
    atomic_json(a.output/'isolation.json', containers)
    atomic_json(a.output/'status.json', {'state': 'finished', 'verdict': report['verdict'], 'completed': len(report['matches']), 'stop': stop})
    print(json.dumps({'verdict': report['verdict'], 'matches': len(report['matches']), 'stop': stop}))
    raise SystemExit(bool(stop))


if __name__ == '__main__':
    main()

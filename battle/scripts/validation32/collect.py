"""Publish small evidence only; keep full Docker logs and state under artifacts/."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import shutil
import subprocess

from analyze import analyze, write_csv
from verify import verify
from vizdoom_battle.ownership import atomic_json, process_identity
from vizdoom_battle.sandbox import docker


def collect(source, output, attempts, faults_path=None, budgets_path=None):
    output.mkdir(parents=True, exist_ok=True)
    verification = verify(source)
    analyze(source, output)
    for name in ['environment.json', 'results.json', 'timeseries.jsonl', 'verification.json', 'limits.json', 'policy.json']:
        shutil.copyfile(source/name, output/name)
    all_events = {}
    for path in sorted(source.glob('*-events.json')):
        all_events[path.stem] = json.loads(path.read_text())
    atomic_json(output/'events.json', all_events)
    diagnostics = []
    for batch in json.loads((source/'results.json').read_text())['batches']:
        for path in (Path(batch['state'])/'jobs').glob('*/result.json'):
            raw = json.loads(path.read_text())
            if not raw.get('completed'):
                diagnostics.append({'path': str(path), 'match_id': raw.get('match_id'), 'error': raw.get('error'),
                    'failure_class': raw.get('failure_class'), 'runtime_logs': raw.get('runtime', {}).get('logs'),
                    'runtime_states': raw.get('runtime', {}).get('states')})
    atomic_json(output/'failure-diagnostics.json', diagnostics)
    isolation = json.loads((source/'isolation.json').read_text())
    selected = ['NetworkMode', 'IpcMode', 'ReadonlyRootfs', 'Memory', 'MemorySwap', 'NanoCpus', 'PidsLimit',
                'CapDrop', 'SecurityOpt', 'DeviceRequests', 'LogConfig', 'Tmpfs', 'Ulimits']
    compact = {cid: {'name': i['Name'], 'image': i['Image'], 'labels': i['labels'], 'mounts': i['Mounts'],
                     'limits': {k: i['HostConfig'][k] for k in selected}} for cid, i in isolation.items()}
    atomic_json(output/'isolation.json', compact)
    attempts_data, all_rows, attempt_cleanup = {}, [], []
    for label, path in [('main', source), *[(p.name, p) for p in attempts]]:
        r = json.loads((path/'results.json').read_text())
        events = [e for b in r['batches'] for e in json.loads((path/(b['label']+'-events.json')).read_text())]
        starting = {e['match_id'] for e in events if e['state']=='starting'}
        for m in r['matches']:
            result = m['result']
            all_rows.append({'campaign': label, 'match_id': m['match_id'], 'seed': m['seed'],
                'execution_status': ('completed' if result['completed'] else 'aborted') if result else ('startup_failed_no_public_result' if m['match_id'] in starting else 'not_started'),
                'outcome': result['outcome'] if result else None, 'reason': result['reason'] if result else None,
                'winner_slot': result['winner_slot'] if result else None,
                'stats_json': json.dumps(result['stats']) if result else None})
        if label != 'main':
            for batch in r['batches']:
                state = Path(batch['state'])
                owner = json.loads((state/'owner.json').read_text())['id']
                remaining = docker('ps', '-aq', '--no-trunc', '--filter', 'label=vizdoom.owner='+owner).splitlines()
                files = [str(p) for p in (state/'jobs').glob('*/resources')]
                workers = []
                for p in (state/'jobs').glob('*/worker.json'):
                    identity = json.loads(p.read_text())
                    if identity and identity == process_identity(identity['pid']):
                        workers.append(identity)
                attempt_cleanup.append({'campaign': label, 'state': str(state), 'containers': remaining, 'resources': files, 'workers': workers})
                assert not remaining and not files and not workers
            counts = Counter(row['execution_status'] for row in all_rows if row['campaign']==label)
            attempts_data[label] = {'report': r, 'environment': json.loads((path/'environment.json').read_text()),
                'execution_counts': dict(counts), 'public_results_not_obtained': r['planned']-sum(m['result'] is not None for m in r['matches']),
                'note': 'Raw unexecuted counts unprocessed configurations, not engine starts; use execution_counts and public_results_not_obtained for coverage.',
                'events': events, 'logs': {p.name: p.read_text()[-12000:] for p in path.glob('*.log') if 'Traceback' in p.read_text()}}
    atomic_json(output/'attempts.json', attempts_data)
    atomic_json(output/'attempt-cleanup.json', attempt_cleanup)
    if faults_path and budgets_path:
        faults = json.loads(faults_path.read_text())
        budgets = json.loads(budgets_path.read_text())
        assert faults['ok'] and budgets['ok']
        atomic_json(output/'regressions.json', {'faults': faults, 'budgets': budgets})
        for mode, value in faults.items():
            if not isinstance(value, dict):
                continue
            r = value['result']
            all_rows.append({'campaign': 'regression-'+mode, 'match_id': r['match_id'], 'seed': r['seed'],
                'execution_status': 'expected_aborted', 'outcome': r['outcome'], 'reason': r['reason'],
                'winner_slot': r['winner_slot'], 'stats_json': json.dumps(r['stats'])})
        for mode, value in budgets['cases'].items():
            for r in value['results'].values():
                all_rows.append({'campaign': 'regression-'+mode, 'match_id': r['match_id'], 'seed': r['seed'],
                    'execution_status': 'completed' if r['completed'] else 'aborted',
                    'outcome': ('draw' if r['winner_slot'] is None else 'win') if r['completed'] else 'aborted',
                    'reason': r['reason'], 'winner_slot': r['winner_slot'], 'stats_json': json.dumps(r['stats'])})
    write_csv(output/'all-attempts.csv', all_rows)
    code = 'import pathlib,hashlib,json; print(json.dumps({p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in pathlib.Path("/app/.venv/lib/python3.12/site-packages/vizdoom_battle").glob("*.py")}))'
    package_hashes = json.loads(docker('run', '--rm', '--network', 'none', '--read-only', '--cap-drop', 'ALL',
        '--security-opt', 'no-new-privileges', '--cpus', '.25', '--memory', '128m', '--memory-swap', '128m',
        '--entrypoint', 'python', 'vizdoom-battle:issue26', '-c', code))
    local_hashes = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in Path('src/vizdoom_battle').glob('*.py')}
    assert local_hashes == package_hashes
    sfcode = 'import pathlib,hashlib,json; print(json.dumps({str(p):{"bytes":p.stat().st_size,"sha256":hashlib.sha256(p.read_bytes()).hexdigest()} for p in pathlib.Path("/model").glob("*") if p.is_file()}))'
    sf = json.loads(docker('run', '--rm', '--network', 'none', '--read-only', '--cap-drop', 'ALL',
        '--security-opt', 'no-new-privileges', '--cpus', '.25', '--memory', '128m', '--memory-swap', '128m',
        '--entrypoint', 'python', 'vizdoom-sf-checkpoint:issue8', '-c', sfcode))
    provenance = {'production_source_matches_prepared_server_image': True, 'server_package_hashes': package_hashes,
                  'sf_model_files': sf, 'verifier_source_hashes': {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in Path('scripts/validation32').glob('*.py')},
                  'uv_version': subprocess.check_output(['uv', '--version'], text=True).strip(),
                  'cpu_model': sorted({line.split(':', 1)[1].strip() for line in Path('/proc/cpuinfo').read_text().splitlines() if line.startswith('model name')}),
                  'host_memory': {line.split(':')[0]: line.split(':')[1].strip() for line in Path('/proc/meminfo').read_text().splitlines() if line.startswith(('MemTotal:', 'SwapTotal:'))},
                  'verified': verification['ok']}
    environment = json.loads((source/'environment.json').read_text())
    snapshots = {}
    for name, env in [('core', environment), ('visual', environment.get('supplementary_segment', {}))]:
        path = Path('artifacts/issue32-code-snapshots')/(name+'-run.py')
        if path.exists():
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            if digest == env.get('source_sha256', {}).get('scripts/validation32/run.py'):
                snapshots[name] = {'path': str(path.resolve()), 'sha256': digest, 'bytes': path.stat().st_size,
                                   'matches_execution_environment': True}
    provenance['executed_runner_snapshots'] = snapshots
    atomic_json(output/'collection.json', provenance)
    atomic_json(output/'manifest.json', {p.name: {'bytes': p.stat().st_size, 'sha256': hashlib.sha256(p.read_bytes()).hexdigest()}
                                       for p in sorted(output.iterdir()) if p.is_file() and p.name != 'manifest.json'})
    if not verification['ok']:
        raise RuntimeError('independent verification failed; published evidence retained')


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--source', type=Path, required=True)
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--attempt', type=Path, action='append', default=[])
    p.add_argument('--faults', type=Path)
    p.add_argument('--budgets', type=Path)
    args = p.parse_args()
    if bool(args.faults) != bool(args.budgets):
        p.error('--faults and --budgets must be supplied together')
    collect(args.source, args.output, args.attempt, args.faults, args.budgets)

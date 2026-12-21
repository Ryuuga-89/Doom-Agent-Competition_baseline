"""Archive all attempts, verify hashes and snapshot isolation/cleanup evidence."""
import argparse
import csv
import hashlib
import importlib.metadata
import json
from pathlib import Path
import platform
import shutil
import subprocess

from jsonschema import Draft202012Validator
from vizdoom_battle.ownership import atomic_json
from vizdoom_battle.sandbox import docker


def digest(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--output', type=Path, default=Path('../docs/validation/issue29'))
    a = p.parse_args()
    a.output.mkdir(parents=True, exist_ok=True)
    archive = Path('artifacts/issue29-archive').resolve()
    archive.mkdir(exist_ok=True)
    validator = Draft202012Validator(json.loads(Path('../docs/schemas/match-result.schema.json').read_text()))
    attempts, manifest, isolation = {}, [], {}
    for phase in ('smoke', 'smoke2', 'smoke3', 'main'):
        source = Path(f'artifacts/issue29-{phase}')
        report = json.loads((source/'results.json').read_text())
        attempts[phase] = report
        for name, item in report['cases'].items():
            r = item['result']
            validator.validate(r)
            path = Path(r['recording']['path'])
            sha = digest(path)
            assert sha == r['recording']['recovered_sha256']
            dest = archive/phase/name/'history.jsonl'
            dest.parent.mkdir(parents=True, exist_ok=True)
            if not dest.exists():
                shutil.copyfile(path, dest)
            assert digest(dest) == sha
            manifest.append({'phase': phase, 'case': name, 'original': str(path), 'archived': str(dest),
                'bytes': dest.stat().st_size, 'sha256': sha, 'truncated': r['recording']['truncated'],
                'format': r['recording']['format']})
            if phase != 'main':
                item['environment'] = json.loads((source/'environment.json').read_text())
                item['recording_gate'] = not r['recording']['truncated'] and not r['recording']['error']
            # Each evaluation directory has a distinct immutable job despite the
            # repeated smoke match ID. Locate it by recovered-recording path.
            job_dir = next(parent for parent in path.parents if (parent/'result.json').exists())
            raw = json.loads((job_dir/'result.json').read_text())
            configs = raw['runtime']['configuration']
            assert len(configs) == 3
            for i, c in enumerate(configs):
                limits = c['limits']
                assert limits['NetworkMode'] == 'none' and limits['IpcMode'] == 'private'
                assert limits['ReadonlyRootfs'] and limits['CapDrop'] == ['ALL']
                assert limits['SecurityOpt'] == ['no-new-privileges']
                if i:
                    assert c['user'] in ('21001:22001', '21002:22002')
                    assert c['mounts'] == [{'destination': '/run/vizdoom', 'writable': False}]
                    assert limits['PidsLimit'] == 32 and limits['Memory'] == 256*1024**2
            isolation[f'{phase}/{name}'] = {'verified_containers': raw['runtime']['verified_containers'],
                'configuration': configs, 'cleanup': r['cleanup']}
    csv_rows = []
    for phase, report in attempts.items():
        for name, item in report['cases'].items():
            r = item['result']
            for stat in r['stats']:
                csv_rows.append({'phase': phase, 'case': name, 'match_id': r['match_id'],
                    'seed': r['seed'], **stat, 'winner_slot': r['winner_slot'], 'outcome': r['outcome'],
                    'game_tics': r['game_tics'], 'tic_per_second': r['pacing']['game_tics_per_second'],
                    'controller_seconds': r['elapsed_seconds'], 'runtime_seconds': r['resources']['runtime_elapsed_seconds'],
                    'recording_truncated': r['recording']['truncated'], 'recording_sha256': r['recording']['recovered_sha256']})
    with (a.output/'all-matches.csv').open('w') as stream:
        writer = csv.DictWriter(stream, fieldnames=csv_rows[0], lineterminator='\n')
        writer.writeheader()
        writer.writerows(csv_rows)
    atomic_json(a.output/'attempts.json', {k:v for k,v in attempts.items() if k != 'main'})
    atomic_json(a.output/'recording-manifest.json', manifest)
    atomic_json(a.output/'isolation.json', isolation)
    usage = json.loads(Path('artifacts/issue29-usage.json').read_text())
    assert usage['exit_code'] == 0 and not usage['errors']
    assert len(usage['containers']) == 27 and all(x['samples'] > 0 for x in usage['containers'].values())
    atomic_json(a.output/'container-usage.json', usage)
    code = 'import pathlib,hashlib,json; print(json.dumps({p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in pathlib.Path("/app/.venv/lib/python3.12/site-packages/vizdoom_battle").glob("*.py")}))'
    base = json.loads(docker('run', '--rm', '--network', 'none', '--read-only', '--cap-drop', 'ALL',
        '--security-opt', 'no-new-privileges', '--entrypoint', 'python', 'vizdoom-battle:issue26', '-c', code))
    local = {p.name: digest(p) for p in Path('src/vizdoom_battle').glob('*.py')}
    assert base == local
    atomic_json(a.output/'collection.json', {'platform': platform.platform(),
        'cpu': next(line.split(':',1)[1].strip() for line in Path('/proc/cpuinfo').read_text().splitlines() if line.startswith('model name')),
        'memory': next(line for line in Path('/proc/meminfo').read_text().splitlines() if line.startswith('MemTotal:')),
        'uv': subprocess.check_output(['uv','--version'],text=True).strip(),
        'dependencies': {x.metadata['Name']: x.version for x in importlib.metadata.distributions()},
        'base_image_product_source_identical': True, 'product_source_sha256': base,
        'verifier_source_sha256': {str(p): digest(p) for p in Path('scripts/validation29').glob('*') if p.is_file()},
        'verified_formal_results': len(manifest), 'archived_bytes': sum(x['bytes'] for x in manifest)})
    containers = docker('ps', '-a', '--filter', 'label=vizdoom.match', '--format', '{{.Names}}').splitlines()
    owned_remaining = [x for x in containers if x.startswith('vz-')]
    # Global snapshot is stricter than the campaign's ownership-specific checks;
    # never remove containers belonging to a different task.
    sockets = [str(p) for root in Path('/tmp').glob('v29-*') if root.is_dir() for p in root.rglob('*.sock')]
    resources = [str(p) for root in Path('/tmp').glob('v29-*') if root.is_dir() for p in root.glob('jobs/*/resources') if p.exists()]
    ipc = [str(p) for p in Path('/dev/shm').glob('*') if 'vizdoom' in p.name.lower()]
    cleanup = {'docker_battle_containers_remaining': owned_remaining, 'uds_remaining': sockets,
        'resource_directories_remaining': resources, 'host_vizdoom_ipc_remaining': ipc,
        'sysvipc_shm': Path('/proc/sysvipc/shm').read_text(),
        'all_result_cleanup_empty': all(not x['cleanup']['runtime']['containers_remaining'] and not x['cleanup']['runtime']['filesystem_remaining'] for x in isolation.values()),
        'paid_resources_created': False}
    atomic_json(a.output/'final-cleanup.json', cleanup)
    assert not owned_remaining and not sockets and not resources and not ipc and cleanup['all_result_cleanup_empty']
    print(json.dumps({'formal_results': len(manifest), 'archived_bytes': sum(x['bytes'] for x in manifest), 'containers_sampled': len(usage['containers']), 'cleanup_empty': True}))


if __name__ == '__main__':
    main()

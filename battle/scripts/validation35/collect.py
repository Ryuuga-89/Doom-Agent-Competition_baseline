"""Collect every attempt, stage timings, test logs and preservation hashes."""
import hashlib
import json
from datetime import datetime
from pathlib import Path
import shutil
from vizdoom_battle.sandbox import docker

ROOT = Path('artifacts/issue35')
DEST = Path('../docs/validation/issue35')


def write(path, value):
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False)+'\n')


def elapsed(events, end, begin):
    return round(events[end]-events[begin], 6) if end in events and begin in events else None


def main():
    (DEST/'cases').mkdir(parents=True, exist_ok=True)
    rows = []
    for directory in sorted(ROOT.iterdir()):
        if not directory.is_dir() or not (directory/'raw.json').exists():
            continue
        raw = json.loads((directory/'raw.json').read_text())
        events = json.loads((directory/'events.json').read_text())
        # Early development runs retained only tail logs; explicitly saved full logs
        # can recover some missing events without inventing absent measurements.
        for name, logname in [('a', 'full-sf.log'), ('', 'full-server.log')]:
            log = directory/logname
            if log.exists():
                target = next((key for key in events if key.endswith('-server'+('-'+name if name else ''))), None)
                if target:
                    events[target] = [json.loads(line[4:]) for line in log.read_text().splitlines() if line.startswith('V35 ')]
        started_path = directory/'started.json'
        started = json.loads(started_path.read_text()) if started_path.exists() else {}
        audit = json.loads((directory/'audit.json').read_text())
        write(DEST/'cases'/(directory.name+'.json'), dict(raw=raw, events=events, started=started, audit=audit))
        sf = next(((name, ev) for name, ev in events.items() if any(e['event'] == 'checkpoint_policy:call' for e in ev)), None)
        metrics = {}
        if sf:
            name, ev = sf
            t = {e['event']: e['unix'] for e in ev}
            start_event = 'injected_delay' if 'injected_delay' in t else 'python_start'
            if name in started and start_event in t:
                at = datetime.fromisoformat(started[name]['StartedAt'].replace('Z', '+00:00')).timestamp()
                metrics['container_start_to_python_marker'] = round(t[start_event]-at, 6)
            for key, end, begin in [
                ('adapter_import', 'vizdoom_training/sf_adapter.py:return', 'vizdoom_training/sf_adapter.py:call'),
                ('policy_import_total', 'vizdoom_training/sf_policy.py:return', 'vizdoom_training/sf_policy.py:call'),
                ('torch_import', 'torch/__init__.py:return', 'torch/__init__.py:call'),
                ('sf_related_imports', 'vizdoom_training/sf_policy.py:return', 'sample_factory/__init__.py:call'),
                ('checkpoint_policy_total', 'checkpoint_policy:return', 'checkpoint_policy:call'),
                ('weight_load_subset', 'torch_load:return', 'torch_load:call'),
                ('uds_connect', 'uds_connect:c_return', 'uds_connect:c_call'),
                ('python_to_connect', 'uds_connect:c_return', start_event),
                ('connect_to_init_ack', 'client_send:1:return', 'uds_connect:c_return'),
                ('connect_to_reset_ack', 'client_send:2:return', 'uds_connect:c_return'),
                ('connect_to_first_action', 'client_send:4:return', 'uds_connect:c_return'),
            ]:
                metrics[key] = elapsed(t, end, begin)
        server = next((ev for name, ev in events.items() if name.endswith('-server')), [])
        accepts = [e for e in server if e['event'].startswith('server_accept:')]
        rows.append(dict(case=directory.name, completed=raw['completed'], reason=raw['reason'],
            failure_class=raw['failure_class'], tics=raw.get('game_tics'),
            runtime_seconds=raw['runtime']['elapsed_seconds'], metrics_seconds=metrics,
            server_accept_events=accepts, audit=audit))
    write(DEST/'measurements.json', rows)
    for name in ('campaign-final.json', 'environment-final.json', 'final-audit-final.json'):
        if (ROOT/name).exists():
            shutil.copyfile(ROOT/name, DEST/name)
    for path in ROOT.glob('*-cache.json'):
        shutil.copyfile(path, DEST/path.name)
    public = ROOT/'public'
    for name in ('results.json', 'audit.json', 'environment.json', 'sf-events.jsonl', 'other-events.jsonl'):
        if (public/name).exists():
            shutil.copyfile(public/name, DEST/('public-'+name))
    for name in ('targeted-tests', 'battle-tests', 'training-tests', 'battle-lock', 'training-lock'):
        source = Path('artifacts')/('issue35-'+name+'.log')
        if source.exists():
            shutil.copyfile(source, DEST/(name+'.txt'))
    preserved = Path('../docs/validation/issue32')
    write(DEST/'issue32-preservation.json', {str(p.relative_to(Path('..'))):
        {'bytes': p.stat().st_size, 'sha256': hashlib.sha256(p.read_bytes()).hexdigest()}
        for p in sorted(preserved.rglob('*')) if p.is_file()})
    containers = docker('ps', '-a', '--format',
        '{{.Names}}\t{{.Label "vizdoom.match"}}\t{{.Label "vizdoom.validation"}}').splitlines()
    owned = [line.split('\t')[0] for line in containers if any(
        value.startswith(('v35-', 'issue35-')) for value in line.split('\t')[1:])]
    write(DEST/'source-final.json', {str(p): hashlib.sha256(p.read_bytes()).hexdigest()
        for directory in (Path('src'), Path('scripts/validation35'), Path('../training/src'))
        for p in sorted(directory.rglob('*.py'))})
    write(DEST/'final-live-audit.json', dict(
        owned_containers=owned, unrelated_container_count=len(containers)-len(owned),
        host_vizdoom_ipc=sorted(p.name for p in Path('/dev/shm').glob('*vizdoom*')),
        measured_resources=[str(p) for p in ROOT.glob('*/state/resources')],
        public_resources=[str(p) for p in (ROOT/'public/state').glob('*/jobs/*/resources')],
        uds_links=[str(p) for p in Path('/tmp').glob('v35-*') if p.is_symlink()],
        public_link_exists=Path('/tmp/v35public').is_symlink()))
    write(DEST/'manifest.json', {str(p.relative_to(DEST)): {'bytes': p.stat().st_size,
        'sha256': hashlib.sha256(p.read_bytes()).hexdigest()} for p in sorted(DEST.rglob('*'))
        if p.is_file() and p.name not in ('manifest.json', 'verification.json')})
    print(json.dumps({'cases': len(rows), 'campaign_pass': sum(r['pass_gate'] for r in json.loads((ROOT/'campaign-final.json').read_text()))}))


if __name__ == '__main__':
    main()

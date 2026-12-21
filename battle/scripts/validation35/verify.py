"""Independently audit published results, deadlines, isolation and every manifest entry."""
import hashlib
import json
from pathlib import Path
import subprocess

from jsonschema import Draft202012Validator

ROOT = Path('../docs/validation/issue35')


def read(path):
    return json.loads(path.read_text())


def span(case, operation, slot):
    row = read(ROOT/'cases'/(case+'.json'))
    ev = next(events for name, events in row['events'].items() if name.endswith('-server'))
    events = {e['event']: e['monotonic'] for e in ev}
    return events[f'server_{operation}:return:{slot}']-events[f'server_{operation}:call:{slot}']


def main():
    campaign = read(ROOT/'campaign-final.json')
    assert len(campaign) == 13 and all(row['pass_gate'] for row in campaign)
    cases = list((ROOT/'cases').glob('*.json'))
    assert len(cases) == 22
    completed = faults = development = 0
    for path in cases:
        record = read(path)
        raw = record['raw']
        assert not any(record['audit'].values()), path
        configurations = raw['runtime']['configuration']
        assert len(configurations) == 3, path
        for slot, config in enumerate(configurations):
            h = config['limits']
            server = slot == 0
            assert h['NetworkMode'] == 'none' and h['IpcMode'] == 'private' and h['ReadonlyRootfs'], path
            assert h['Memory'] == h['MemorySwap'] == (1024**3 if server else 512*1024**2), path
            assert h['NanoCpus'] == (2 if server else 1)*10**9, path
            assert h['PidsLimit'] == (128 if server else 32), path
            assert h['CapDrop'] == ['ALL'] and h['SecurityOpt'] == ['no-new-privileges'], path
            if not server:
                assert config['mounts'] == [{'destination': '/run/vizdoom', 'writable': False}], path
        if raw.get('cleanup'):
            c = raw['cleanup']
            assert c['workers_alive'] == [] and c['engines_alive'] == {} and c['owned_ipc_remaining'] == [], path
        if raw['completed']:
            assert raw['game_tics'] == 8400 and raw['invalid_actions'] == [0, 0], path
            completed += 1
        elif path.stem in ('after-cold', 'after-warm'):
            development += 1  # Preserved development failures, never counted as PASS.
            assert raw['failure_class'] == 'server_crash', path
        else:
            assert raw['failure_class'] in ('startup_timeout', 'agent_timeout', 'agent_crash', 'server_crash', 'wall_timeout'), path
            faults += 1
    init_seconds = span('threaded-silent-init', 'initialize', 1)
    action_seconds = span('threaded-timeout', 'exchange', 1)
    assert 9.9 < init_seconds < 11 and 9.9 < action_seconds < 11
    results = read(ROOT/'public-results.json')
    schema = Draft202012Validator(read(Path('../docs/schemas/match-result.schema.json')))
    assert len(results) == 4
    for key, result in results.items():
        schema.validate(result)
        assert result['completed'] and result['game_tics'] == 8400 and result['reason'] == 'time_limit', key
        assert result['invalid_actions'] == [0, 0], key
    assert all(not any(audit.values()) for audit in read(ROOT/'public-audit.json').values())
    audit = read(ROOT/'final-audit-final.json')
    assert all(audit[k] == [] for k in ('new_containers', 'new_host_ipc', 'uds_remaining', 'resources_remaining'))
    live = read(ROOT/'final-live-audit.json')
    assert not any(value for key, value in live.items() if key != 'unrelated_container_count')
    subprocess.run(['git', 'diff', '--exit-code', 'origin/main', '--', '../docs/validation/issue32'], check=True)
    for name, expected in read(ROOT/'issue32-preservation.json').items():
        path = Path('..')/name
        assert path.stat().st_size == expected['bytes'] and hashlib.sha256(path.read_bytes()).hexdigest() == expected['sha256']
    for name, expected in read(ROOT/'manifest.json').items():
        path = ROOT/name
        assert path.stat().st_size == expected['bytes'] and hashlib.sha256(path.read_bytes()).hexdigest() == expected['sha256'], name
    report = dict(passed=True, measured_cases=len(cases), normal_completed=completed,
        intentional_faults=faults, preserved_development_failures=development, public_completed=len(results),
        verified_configurations=len(cases)*3, init_timeout_seconds=init_seconds,
        first_action_timeout_seconds=action_seconds, issue32_unchanged=True)
    (ROOT/'verification.json').write_text(json.dumps(report, indent=2)+'\n')
    print(json.dumps(report))


if __name__ == '__main__':
    main()

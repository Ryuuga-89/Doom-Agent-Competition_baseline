"""Verify every retained result/trace, compare repeats and export compact evidence."""
import argparse
from collections import Counter
import csv
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import platform
import shutil
import statistics
import subprocess

from jsonschema import Draft202012Validator
from vizdoom_battle.profiles import AI_VS_AI, HUMAN_VS_AI
from vizdoom_battle.results import MatchResult
from vizdoom_battle.sandbox import docker


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def read(path):
    return json.loads(Path(path).read_text())


def compact(value):
    if isinstance(value, list):
        return [compact(x) for x in value]
    if isinstance(value, dict):
        return {k: compact(v) for k, v in value.items() if k not in ('logs', 'log', 'NetworkSettings')}
    return value


def history(result):
    return [json.loads(line) for line in Path(result['recording']['path']).read_text().splitlines()]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', type=Path, default=Path('artifacts/issue26'))
    parser.add_argument('--output', type=Path, default=Path('../docs/validation/issue26'))
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    def save(name, value):
        (args.output / name).write_text(json.dumps(value, indent=2, ensure_ascii=False) + '\n')
    schema = read('../docs/schemas/match-result.schema.json')
    validator = Draft202012Validator(schema)
    results, metrics, checked = {}, [], []
    phases = {}
    for phase in ('baseline', 'trace', 'derived'):
        report = read(args.input / phase / 'results.json')
        phases[phase] = {'ok': report['ok'], 'errors': report['errors'],
                         'elapsed_seconds': report['elapsed_seconds']}
        save(f'{phase}.json', compact(report))
        for name, item in report['cases'].items():
            r = item['result']
            validator.validate(r)
            MatchResult.model_validate(r)
            assert not r['cleanup']['runtime']['containers_remaining']
            assert not r['cleanup']['runtime']['filesystem_remaining']
            if r['completed']:
                winner = max(r['stats'], key=lambda s: s['frags'])['slot'] if len({s['frags'] for s in r['stats']}) > 1 else None
                assert r['winner_slot'] == winner
                assert r['outcome'] == ('win' if winner is not None else 'draw')
            else:
                assert r['outcome'] == 'aborted' and r['winner_slot'] is None
            mid = r['match_id']
            results[mid] = r
            recording = r['recording']
            if recording.get('path'):
                path = Path(recording['path'])
                assert path.stat().st_size == recording['recovered_bytes']
                assert digest(path) == recording['recovered_sha256']
                archived = args.input / 'recordings' / mid / 'history.jsonl'
                archived.parent.mkdir(parents=True, exist_ok=True)
                if not archived.exists():
                    shutil.copyfile(path, archived)
                assert digest(archived) == digest(path)
                checked.append({'match_id': mid, 'original_path': str(path), 'archived_path': str(archived.resolve()),
                                'bytes': path.stat().st_size, 'sha256': digest(path)})
            cpu = r['resources'].get('controller') or {}
            metrics.append({'phase': phase, 'case': name, 'match_id': mid, 'game_tics': r['game_tics'],
                'decisions': r['decisions'], 'tic_per_second': r['pacing'].get('game_tics_per_second'),
                'controller_seconds': r['elapsed_seconds'],
                'runtime_seconds': r['resources']['runtime_elapsed_seconds'],
                'controller_children_cpu_seconds': cpu.get('controller_cpu_seconds', 0) + cpu.get('children_cpu_seconds', 0),
                'recording_bytes': recording.get('bytes', 0),
                'wire_bytes_instrumented': sum(recording.get('wire', {}).get(k, 0) for k in ('sent_bytes', 'received_bytes')) or None})
    comparisons = {}
    for seed in (42, 123, 2026):
        pair = [results[f'v26-trace-s{seed}-r{i}'] for i in (0, 1)]
        traces = [history(r) for r in pair]
        obs = [[r for r in trace if r['kind'] == 'observations'] for trace in traces]
        actions = [[r for r in trace if r['kind'] == 'actions'] for trace in traces]
        first = next(({'index': i, 'tic': a['tic'], 'slot': a['slot'], 'before': a, 'after': b}
                      for i, (a, b) in enumerate(zip(*obs)) if a != b), None)
        by_slot = []
        for slot in (0, 1):
            slot_rows = [[r for r in trace if r['slot'] == slot] for trace in obs]
            first_measurement = next(({'tic': a['tic'], 'differences': {
                k: [a['measurements'][k], b['measurements'][k]] for k in a['measurements']
                if a['measurements'][k] != b['measurements'][k]}}
                for a, b in zip(*slot_rows) if a['measurements'] != b['measurements']), None)
            by_slot.append({'slot': slot, 'first_measurement_divergence': first_measurement,
                'image_mismatch_count': sum(a['image_sha256'] != b['image_sha256'] for a, b in zip(*slot_rows))})
        comparisons[str(seed)] = {
            'initial_public_equal': pair[0]['reproducibility']['initial_public_sha256'] == pair[1]['reproducibility']['initial_public_sha256'],
            'action_digest_equal': pair[0]['reproducibility']['accepted_action_series_sha256'] == pair[1]['reproducibility']['accepted_action_series_sha256'],
            'all_action_records_equal': actions[0] == actions[1],
            'all_observation_records_equal': obs[0] == obs[1], 'observation_counts': list(map(len, obs)),
            'first_observation_divergence': first, 'by_slot': by_slot,
            'result_equal': all(pair[0][k] == pair[1][k] for k in ('stats', 'winner_slot', 'reason', 'start_tic', 'end_tic', 'game_tics')),
            'production_vs_instrumented_initial_equal': all(results[f'v26-baseline-s{seed}-r{i}']['reproducibility']['initial_public_sha256'] == pair[i]['reproducibility']['initial_public_sha256'] for i in (0, 1)),
            'production_vs_instrumented_actions_equal': all(results[f'v26-baseline-s{seed}-r{i}']['reproducibility']['accepted_action_series_sha256'] == pair[i]['reproducibility']['accepted_action_series_sha256'] for i in (0, 1))}
        # All production action records, not only the digest.
        for repeat in (0, 1):
            r = results[f'v26-baseline-s{seed}-r{repeat}']
            actual = [x for x in history(r) if x['kind'] == 'actions']
            expected = [(tic, slot) for tic in range(r['start_tic'], r['end_tic']) for slot in (0, 1)]
            assert [(x['tic'], x['slot']) for x in actual] == expected
    save('reproducibility.json', comparisons)
    save('recording-manifest.json', checked)
    regressions = {}
    for phase, source in [('orchestrator', 'orchestrator/results.json'), ('sandbox', 'sandbox.json')]:
        report = read(args.input / source)
        regressions[phase] = {'source': str(args.input / source), 'sha256': digest(args.input / source), 'ok': report['ok']}
        save(f'{phase}.json', compact(report))
    human = {}
    for path in (args.input / 'human').glob('*.json'):
        human[path.stem] = read(path)
    assert human['status']['state'] == 'succeeded'
    assert set(('normal', 'ai_baseline', 'escape', 'focus_timeout', 'disconnect', 'freeze')) <= human.keys()
    comparisons['mixed_resolution_seed42'] = {
        'ai_slot_initial_public_equal': human['normal']['reproducibility']['initial_public_sha256'][0] == results['v26-baseline-s42-r0']['reproducibility']['initial_public_sha256'][0],
        'ai_io_fingerprint': human['run']['ai_io_fingerprint'],
        'human_resolution': human['normal']['human']['resolution'],
        'note': 'same seed42, AI slot0 160x120 in both layouts; Human slot1 640x480, SF policy differs from Random but startup precedes any action'}
    save('reproducibility.json', comparisons)
    save('human.json', compact(human))
    save('pacing.json', compact(read(args.input / 'pacing/summary.json')))
    usage_rows = []
    for name in ('baseline-usage', 'human-usage', 'parallel-usage'):
        usage = read(args.input / (name + '.json'))
        assert usage['exit_code'] == 0 and not usage['errors']
        save(name + '.json', usage)
        for cid, value in usage['containers'].items():
            assert value['samples'] > 0
            usage_rows.append({'campaign': name, 'container_id': cid, **value})
    with (args.output / 'container-usage.csv').open('w') as stream:
        writer = csv.DictWriter(stream, fieldnames=usage_rows[0], lineterminator='\n')
        writer.writeheader()
        writer.writerows(usage_rows)
    parallel = read(args.input / 'parallel/results.json')
    save('parallel-measured.json', compact(parallel))
    with (args.output / 'performance.csv').open('w') as stream:
        writer = csv.DictWriter(stream, fieldnames=metrics[0], lineterminator='\n')
        writer.writeheader()
        writer.writerows(metrics)
    on = [r for r in metrics if r['phase'] == 'baseline' and r['case'] in ('s42-r0', 's42-r1')]
    off = [r for r in metrics if r['phase'] == 'baseline' and 'off' in r['case']]
    performance = {'production_recording_on_seed42': on, 'production_recording_off_seed42': off,
        'elapsed_mean_overhead_ratio': statistics.mean(r['controller_seconds'] for r in on) / statistics.mean(r['controller_seconds'] for r in off) - 1,
        'note': 'n=2 each, sequential ON then OFF; sampled cgroups add observer load; not interchangeable with issue12 6 paired trials per mode', 'rows': metrics}
    save('performance.json', performance)
    provenance = {'base_sha': subprocess.check_output(['git', 'rev-parse', 'origin/main'], text=True).strip(),
        'platform': platform.platform(), 'python': platform.python_version(), 'cpu_count': os.cpu_count(),
        'cpu_model': next(line.split(':', 1)[1].strip() for line in Path('/proc/cpuinfo').read_text().splitlines() if line.startswith('model name')),
        'memory_total': next(line for line in Path('/proc/meminfo').read_text().splitlines() if line.startswith('MemTotal:')),
        'uv': subprocess.check_output(['uv', '--version'], text=True).strip(), 'docker': docker('version', '--format', '{{.Server.Version}}'),
        'dependencies': {p.metadata['Name']: p.version for p in importlib.metadata.distributions()},
        'source_hashes': {str(p): digest(p) for p in sorted(Path('src').rglob('*.py'))},
        'verifier_hashes': {str(p): digest(p) for p in sorted(Path('scripts').rglob('*'))
                            if p.is_file() and (p.suffix in ('.py', '.sh') or p.name == 'Dockerfile')},
        'test_hashes': {str(p): digest(p) for p in sorted(Path('tests').glob('*.py'))},
        'assets': {str(p): {'sha256': digest(p), 'bytes': p.stat().st_size} for p in Path('artifacts/scenario').iterdir() if p.is_file()},
        'profiles': [p.model_dump(mode='json') for p in (AI_VS_AI, HUMAN_VS_AI)],
        'images': {tag: json.loads(docker('image', 'inspect', tag))[0]['Id'] for tag in ('vizdoom-battle:issue26', 'vizdoom-random-agent:issue26', 'vizdoom-trace-server:issue26', 'vizdoom-custom-agent:issue26', 'vizdoom-sf-checkpoint:issue8')}}
    save('environment.json', provenance)
    matrix = []
    for line in (args.output / 'matrix.md').read_text().splitlines():
        if line.startswith('|'):
            cells = [v.strip() for v in line.split('|')[1:-1]]
            if len(cells) == 6 and cells[4] in ('PASS', 'FAIL', 'PARTIAL', 'NOT_TESTED', 'OUT_OF_SCOPE'):
                matrix.append(dict(zip(('id', 'requirement', 'implementation', 'evidence', 'verdict', 'reason'), cells)))
    save('matrix.json', {'requirements': matrix, 'counts': dict(Counter(r['verdict'] for r in matrix))})
    cases = [{'group': phase, 'case': name, 'verdict': 'PASS' if item['gate'] else 'FAIL',
              'completed': item['result']['completed'], 'reason': item['result']['reason']}
             for phase in ('baseline', 'trace', 'derived')
             for name, item in read(args.input / phase / 'results.json')['cases'].items()]
    for phase, location in [('orchestrator', 'orchestrator/results.json'), ('parallel', 'parallel/results.json')]:
        for name, item in read(args.input / location)['cases'].items():
            cases.append({'group': phase, 'case': name, 'verdict': 'PASS' if item['passed'] else 'FAIL',
                          'matches': len(item['results'])})
    for name in ('ai_baseline', 'normal', 'escape', 'focus_timeout', 'disconnect', 'freeze'):
        cases.append({'group': 'human', 'case': name, 'verdict': 'PASS',
                      'completed': human[name]['completed'], 'reason': human[name]['reason']})
    save('test-cases.json', {'cases': cases, 'counts': dict(Counter(c['verdict'] for c in cases)),
          'note': 'cases and requirement-matrix counts are different units; sandbox/pacing/controller/unit are additionally recorded separately'})
    save('verification.json', {'formal_results_verified': len(results), 'recordings_verified': len(checked),
        'phases': phases, 'regressions': regressions, 'outcomes': dict(Counter(r['outcome'] for r in results.values()))})
    print(json.dumps({'formal_results_verified': len(results), 'recordings_verified': len(checked),
                      'reproducibility': {k: {p: v for p, v in r.items() if p != 'first_observation_divergence'} for k, r in comparisons.items()}}))


if __name__ == '__main__':
    main()

"""Docker evaluation benchmark: paired recording, repeated seeds and CLI consumer."""

import argparse
import csv
import hashlib
import json
from pathlib import Path
import platform
import os
import shutil
import statistics
import subprocess
import sys
import tempfile

from vizdoom_battle.evaluation import evaluate, MatchConfig, Limits
from vizdoom_battle.ownership import atomic_json
from vizdoom_battle.results import MatchResult
from vizdoom_battle.sandbox import docker


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--assets', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--server-image', default='vizdoom-battle:issue12')
    parser.add_argument('--agent-image', default='vizdoom-random-agent:issue12')
    parser.add_argument('--seeds', nargs='+', type=int, default=[42, 123, 2026])
    parser.add_argument('--repeats', type=int, default=2)
    args = parser.parse_args()
    if args.repeats < 2 or len(set(args.seeds)) < 2:
        parser.error('at least two repeats and two distinct seeds required')
    args.output.mkdir(parents=True, exist_ok=True)
    report = {'schema_version': 1, 'ok': False, 'command': sys.argv,
        'base_commit': subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip(),
        'platform': platform.platform(), 'python': platform.python_version(),
        'logical_cpus': os.cpu_count(),
        'cpu_model': next((line.split(':', 1)[1].strip() for line in Path('/proc/cpuinfo').read_text().splitlines() if line.startswith('model name')), None),
        'docker': docker('version', '--format', '{{.Server.Version}}'),
        'source_sha256': {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in
                          [*Path('src').rglob('*.py'), Path(__file__)]},
        'assets_sha256': {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in args.assets.iterdir() if p.is_file()},
        'images': {tag: json.loads(docker('image', 'inspect', tag))[0]['Id'] for tag in (args.server_image, args.agent_image)},
        'results': {}, 'rows': []}
    def match(mid, seed, mode):
        return MatchConfig.model_validate({'match_id': mid, 'seed': seed,
            'game_profile': {'id': 'duel-ai-vs-ai', 'version': '1.0.0'},
            'participants': [{'slot': i, 'id': f'random-{i}', 'kind': 'ai', 'image': args.agent_image} for i in (0, 1)],
            'sandbox_policy': {'id': 'default-cpu', 'version': '1.0.0'},
            'recording': {'actions': mode != 'off', 'events': mode != 'off',
                          'observations': mode == 'observations', 'max_bytes': 16 * 1024**2}})
    def persist(results):
        for mid, result in results.items():
            MatchResult.model_validate(result)
            assert result.completed and result.game_tics == 8400, result
            assert not result.cleanup['runtime']['containers_remaining']
            assert not result.cleanup['runtime']['filesystem_remaining']
            if result.recording.get('path'):
                src = Path(result.recording['path'])
                dst = args.output / 'recordings' / mid / 'history.jsonl'
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, dst)
                assert hashlib.sha256(dst.read_bytes()).hexdigest() == result.recording['recovered_sha256']
                result.recording['path'] = str(dst)
            report['results'][mid] = result.model_dump(mode='json')
        atomic_json(args.output / 'results.json', report)
    for repeat in range(args.repeats):
        for seed in args.seeds:
            for mode in (('off', 'on') if repeat % 2 == 0 else ('on', 'off')):
                mid = f'seed-{seed}-repeat-{repeat}-{mode}'
                atomic_json(args.output / 'status.json', {'phase': mid, 'completed': len(report['rows'])})
                with tempfile.TemporaryDirectory(prefix='v12-') as state:
                    results = evaluate(match(mid, seed, mode), assets=args.assets, server_image=args.server_image, state_dir=state)
                    persist(results)
                    result = results[mid]
                    cpu = result.resources['controller']
                    report['rows'].append({'match_id': mid, 'seed': seed, 'repeat': repeat, 'recording': mode,
                        'elapsed_seconds': result.elapsed_seconds,
                        'progress_seconds': result.pacing['elapsed_seconds'],
                        'game_tics_per_second': result.pacing['game_tics_per_second'],
                        'cpu_seconds': cpu['controller_cpu_seconds'] + cpu['children_cpu_seconds'],
                        'controller_max_rss_bytes': cpu['controller_max_rss_bytes'],
                        'largest_child_max_rss_bytes': cpu['largest_child_max_rss_bytes'],
                        'recording_bytes': result.recording.get('bytes', 0)})
                    atomic_json(args.output / 'results.json', report)
    report['reproducibility'] = {}
    for seed in args.seeds:
        series = [r['reproducibility'] for k, r in report['results'].items() if k.startswith(f'seed-{seed}-')]
        report['reproducibility'][str(seed)] = {
            'initial_public_equal': all(s['initial_public_sha256'] == series[0]['initial_public_sha256'] for s in series),
            'action_series_equal': len({s['accepted_action_series_sha256'] for s in series}) == 1}
    # Parallel public CLI invoked by a separate Training-side stdlib program.
    with tempfile.TemporaryDirectory(prefix='v12-') as state:
        configs = args.output / 'external-config.json'
        configs.write_text(json.dumps([match(f'external-{i}', i, 'off').model_dump(mode='json') for i in range(2)]))
        command = ['uv', 'run', '--project', '../training', '--locked', '--only-group', 'dev',
            'python', '../training/scripts/evaluate_battle.py', '--battle-project', str(Path.cwd()),
            '--config', str(configs.resolve()), '--assets', str(args.assets.resolve()),
            '--server-image', args.server_image, '--state-dir', state]
        done = subprocess.run(command, text=True, capture_output=True, timeout=300)
        assert done.returncode == 0, done.stderr
        external = json.loads(done.stdout)
        persist({k: MatchResult.model_validate(v) for k, v in external['results'].items()})
        events = json.loads((Path(state) / 'batch.json').read_text())['events']
        starts = [e['at'] for e in events if e['state'] == 'starting']
        ends = [e['at'] for e in events if e['state'] in ('succeeded', 'failed')]
        assert max(starts) < min(ends), 'parallel matches did not overlap'
        report['external_training_smoke'] = {'passed': True, 'parallel_overlap_seconds': min(ends) - max(starts)}
    with tempfile.TemporaryDirectory(prefix='v12-') as state:
        results = evaluate(match('observations-cap', args.seeds[0], 'observations'),
                           assets=args.assets, server_image=args.server_image, state_dir=state)
        persist(results)
        assert results['observations-cap'].recording['truncated']
    report['pairs'] = []
    for repeat in range(args.repeats):
        for seed in args.seeds:
            pair = {row['recording']: row for row in report['rows'] if row['seed'] == seed and row['repeat'] == repeat}
            report['pairs'].append({'seed': seed, 'repeat': repeat,
                'elapsed_overhead_ratio': pair['on']['elapsed_seconds'] / pair['off']['elapsed_seconds'] - 1,
                'cpu_overhead_ratio': pair['on']['cpu_seconds'] / pair['off']['cpu_seconds'] - 1})
    report['comparison'] = {mode: {key: statistics.mean(r[key] for r in report['rows'] if r['recording'] == mode)
        for key in ('elapsed_seconds', 'game_tics_per_second', 'cpu_seconds', 'recording_bytes')}
        for mode in ('off', 'on')}
    report['elapsed_overhead_ratio'] = report['comparison']['on']['elapsed_seconds'] / report['comparison']['off']['elapsed_seconds'] - 1
    with (args.output / 'measurements.csv').open('w') as stream:
        writer = csv.DictWriter(stream, fieldnames=report['rows'][0])
        writer.writeheader()
        writer.writerows(report['rows'])
    report['ok'] = True
    atomic_json(args.output / 'results.json', report)
    atomic_json(args.output / 'status.json', {'phase': 'finished', 'ok': True, 'completed': len(report['results'])})
    print(json.dumps({'ok': True, 'comparison': report['comparison'], 'reproducibility': report['reproducibility']}))


if __name__ == '__main__':
    main()

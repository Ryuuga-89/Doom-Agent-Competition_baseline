"""Finite sequential standard-MAP01 campaign. No retries or result selection."""
import argparse
import hashlib
import json
from pathlib import Path
import platform
import subprocess
import time

from vizdoom_battle.evaluation import evaluate, MatchConfig
from vizdoom_battle.ownership import atomic_json
from vizdoom_battle.profiles import AI_VS_AI, verify_scenario_assets
from vizdoom_battle.sandbox import docker


def digest(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--smoke', action='store_true')
    a = p.parse_args()
    a.output.mkdir(parents=True, exist_ok=False)
    assets = Path('artifacts/scenario').resolve()
    verify_scenario_assets(AI_VS_AI, assets)
    cases = [('visual', 42, 0)] if a.smoke else [
        (mode, seed, repeat) for mode, seeds, repeats in
        [('fire', [42], [0]), ('explore', [42], [0]), ('wall', [42], [0]),
         ('visual', [42, 123, 2026], [0, 1])]
        for seed in seeds for repeat in repeats]
    provenance = {'base_sha': subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip(),
        'platform': platform.platform(), 'python': platform.python_version(),
        'docker': docker('version', '--format', '{{.Server.Version}}'),
        'profile': AI_VS_AI.model_dump(mode='json'),
        'assets': {p.name: {'bytes': p.stat().st_size, 'sha256': digest(p)} for p in assets.iterdir()},
        'source': {str(p): digest(p) for root in ('src', 'scripts/validation29') for p in sorted(Path(root).rglob('*')) if p.is_file() and '__pycache__' not in str(p)},
        'images': {tag: json.loads(docker('image', 'inspect', tag))[0]['Id'] for tag in
                   ['vizdoom-evidence:issue29'] + ['vizdoom-'+m+':issue29' for m in {x[0] for x in cases}]},
        'contract': {'cases': cases, 'retries': 0, 'standard_tics': 8400, 'paid_resources': False,
                     'gates': ['completed', 'zero invalid actions', 'full RGB/action traces', 'cleanup', 'formal schema'],
                     'combat_gate': 'positive opposing frag/death transitions, HP/dead/respawn; never attack alone'}}
    atomic_json(a.output / 'environment.json', provenance)
    report = {'started_unix': time.time(), 'smoke': a.smoke, 'cases': {}, 'errors': []}
    for mode, seed, repeat in cases:
        name = f'{mode}-s{seed}-r{repeat}'
        mid = f'v29-{ "smoke-" if a.smoke else ""}{name}'
        state = Path('/tmp') / mid
        atomic_json(a.output / 'status.json', {'state': 'running', 'case': name, 'completed': len(report['cases']), 'total': len(cases), 'heartbeat': time.time()})
        match = MatchConfig.model_validate({'match_id': mid, 'seed': seed,
            'game_profile': {'id': 'duel-ai-vs-ai', 'version': '1.0.0'},
            'participants': [{'slot': i, 'id': f'{mode}-{i}', 'kind': 'ai', 'image': f'vizdoom-{mode}:issue29'} for i in (0, 1)],
            'sandbox_policy': {'id': 'default-cpu', 'version': '1.0.0'},
            'recording': {'actions': True, 'events': True, 'observations': True, 'max_bytes': 256*1024**2}})
        atomic_json(a.output / (name+'-config.json'), match.model_dump(mode='json'))
        try:
            result = evaluate(match, assets=assets, server_image='vizdoom-evidence:issue29', state_dir=state)[mid]
            payload = result.model_dump(mode='json')
            atomic_json(a.output / (name+'.json'), payload)
            report['cases'][name] = {'mode': mode, 'state_dir': str(state), 'config': match.model_dump(mode='json'), 'result': payload}
        except Exception as exc:
            report['errors'].append({'case': name, 'error': type(exc).__name__, 'message': str(exc)[:1000], 'state_dir': str(state)})
        atomic_json(a.output / 'results.json', report)
    report['elapsed_seconds'] = time.time()-report['started_unix']
    report['ok'] = not report['errors'] and len(report['cases']) == len(cases) and all(x['result']['completed'] for x in report['cases'].values())
    atomic_json(a.output / 'results.json', report)
    atomic_json(a.output / 'status.json', {'state': 'finished', 'ok': report['ok'], 'completed': len(report['cases'])})
    print(json.dumps({'ok': report['ok'], 'cases': len(report['cases']), 'errors': report['errors']}))
    raise SystemExit(0 if report['ok'] else 1)


if __name__ == '__main__':
    main()

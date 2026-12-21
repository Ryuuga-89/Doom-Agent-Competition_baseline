"""Bounded Issue #26 experiments. Run from battle/; no training dependencies.

baseline: public evaluate -> orchestrator -> unmodified production sibling images.
trace: same route, hash-only observer added to a separately named fixture server.
derived: run_match with explicit fixture registry and prepared custom agent images.
"""
import argparse
import hashlib
import json
from pathlib import Path
import sys
import time

from vizdoom_battle.evaluation import evaluate, MatchConfig
from vizdoom_battle.ownership import atomic_json
from vizdoom_battle.results import formal_result
from vizdoom_battle.sandbox import run_match


def config(mid, seed, profile='duel-ai-vs-ai', image='vizdoom-random-agent:issue26', recording=True):
    return MatchConfig.model_validate({'match_id': mid, 'seed': seed,
        'game_profile': {'id': profile, 'version': '1.0.0'},
        'participants': [{'slot': i, 'id': f'agent-{i}', 'kind': 'ai', 'image': image} for i in (0, 1)],
        'sandbox_policy': {'id': 'default-cpu', 'version': '1.0.0'},
        'recording': {'actions': recording, 'events': recording,
                      'observations': recording, 'max_bytes': 16 * 1024**2}})


def trace(path, result, interval):
    rows = [json.loads(line) for line in Path(path).read_text().splitlines()]
    actions = [[r for r in rows if r['kind'] == 'actions' and r['slot'] == i] for i in (0, 1)]
    observations = [[r for r in rows if r['kind'] == 'observations' and r['slot'] == i] for i in (0, 1)]
    start, end = result.start_tic, result.end_tic
    expected = list(range(start, end, interval))
    action_tics = [[r['tic'] for r in slot] for slot in actions]
    obs_tics = [[r['tic'] for r in slot] for slot in observations]
    # Engine omits terminal public frames at episode_timeout; inspect all available
    # decision observations, including a possible final frag-limit observation.
    aligned = action_tics == [expected, expected] and all(t[:len(expected)] == expected for t in obs_tics)
    public = []
    for slot in observations:
        public.append({'observations': len(slot), 'dead_samples': sum(r['measurements']['dead'] for r in slot),
            'respawns': sum(a['measurements']['dead'] and not b['measurements']['dead'] for a, b in zip(slot, slot[1:])),
            'damaged_live_samples': sum(0 < r['measurements']['health'] < 100 for r in slot),
            'min_ammo': min((r['measurements']['ammo'] for r in slot), default=None),
            'attack_actions': sum(r['action']['buttons'][4] for r in actions[len(public)])})
    return {'aligned': aligned, 'action_counts': list(map(len, actions)),
            'observation_counts': list(map(len, observations)), 'public_combat': public,
            'trace_sha256': hashlib.sha256(Path(path).read_bytes()).hexdigest()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('phase', choices=['baseline', 'trace', 'derived'])
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--assets', type=Path, default=Path('artifacts/scenario'))
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    report = {'phase': args.phase, 'started_unix': time.time(), 'cases': {}, 'errors': []}
    if args.phase == 'derived':
        from fixture import install
        install()
        sys.path.insert(0, str(Path('tests').resolve()))
        from test_match_integration import combat_assets
        combat = args.output / 'combat-assets'
        report['combat_wad_sha256'] = combat_assets(args.assets, combat)
        names = ['combat', 'frag', 'suicide', 'k2', 'k4', 'high', 'sweep', 'worker-kill']
    else:
        names = [f's{seed}-r{repeat}' for repeat in range(2) for seed in (42, 123, 2026)]
        if args.phase == 'baseline':
            names += ['s42-off0', 's42-off1']
    for name in names:
        mid = 'v26-' + args.phase + '-' + name
        atomic_json(args.output / 'status.json', {'phase': name, 'completed': len(report['cases'])})
        try:
            if args.phase == 'derived':
                profile = 'duel-ai-vs-ai' if name in ('sweep', 'worker-kill') else 'v26-' + name
                if name == 'worker-kill':
                    mid = 'v26-worker-kill'
                match = config(mid, 42, profile, 'vizdoom-custom-agent:issue26')
                behavior = 'sweep' if name == 'sweep' else ('suicide' if name == 'suicide' else 'fire')
                commands = {i: ['/app/fixture.py', '--socket', '/run/vizdoom/uds/agent.sock',
                    '--match-id', mid, '--profile', profile, '--slot', str(i), '--seed', str(42 + i),
                    '--behavior', behavior] for i in (0, 1)}
                raw = run_match(match, combat if name in ('combat', 'frag') else args.assets,
                    'vizdoom-trace-server:issue26', agent_commands=commands)
                result = formal_result(match, raw)
                atomic_json(args.output / f'{name}-raw.json', raw)
            else:
                seed = int(name.split('-')[0][1:])
                match = config(mid, seed, recording='off' not in name)
                # Main's raw observation recorder truncates at 16MiB; do not turn it
                # on for baseline. Fixture stores per-frame hashes for full traces.
                if args.phase == 'baseline':
                    match = match.model_copy(update={'recording': match.recording.model_copy(update={'observations': False})})
                state = Path('/tmp') / mid
                result = evaluate(match, assets=args.assets,
                    server_image='vizdoom-battle:issue26' if args.phase == 'baseline' else 'vizdoom-trace-server:issue26',
                    state_dir=state)[mid]
            atomic_json(args.output / f'{name}-config.json', match.model_dump(mode='json'))
            payload = result.model_dump(mode='json')
            atomic_json(args.output / f'{name}.json', payload)
            item = {'result': payload}
            if result.recording.get('path') and (args.phase != 'baseline'):
                interval = 2 if name == 'k2' else (4 if name == 'k4' else 1)
                item['trace'] = trace(result.recording['path'], result, interval)
            expected_failure = name == 'worker-kill'
            item['gate'] = (not result.completed if expected_failure else result.completed)
            if result.completed:
                expected_tics = 1050 if name in ('combat', 'suicide') else (350 if name in ('k2', 'k4', 'high') else 8400)
                if name != 'frag':
                    item['gate'] &= result.game_tics == expected_tics
                else:
                    item['gate'] &= result.reason == 'frag_limit' and max(s.frags for s in result.stats) >= 2
                item['gate'] &= not result.cleanup['engine']['workers_alive'] and not result.cleanup['engine']['engines_alive']
                item['gate'] &= not result.cleanup['engine']['owned_ipc_remaining']
                if 'trace' in item:
                    item['gate'] &= item['trace']['aligned']
            item['gate'] &= not result.cleanup['runtime']['containers_remaining'] and not result.cleanup['runtime']['filesystem_remaining']
            report['cases'][name] = item
        except Exception as exc:
            report['errors'].append({'case': name, 'type': type(exc).__name__, 'message': str(exc)[:1000]})
        atomic_json(args.output / 'results.json', report)
    report['elapsed_seconds'] = time.time() - report['started_unix']
    report['ok'] = not report['errors'] and len(report['cases']) == len(names) and all(r['gate'] for r in report['cases'].values())
    atomic_json(args.output / 'results.json', report)
    atomic_json(args.output / 'status.json', {'phase': 'finished', 'ok': report['ok'], 'completed': len(report['cases'])})
    print(json.dumps({'ok': report['ok'], 'cases': len(report['cases']), 'errors': report['errors']}))
    raise SystemExit(0 if report['ok'] else 1)


if __name__ == '__main__':
    main()

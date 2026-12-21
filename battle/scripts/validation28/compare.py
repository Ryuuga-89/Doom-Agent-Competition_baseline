"""Exhaustive keyed comparison, first differences and integrity gates."""
import argparse
import csv
import hashlib
import json
from pathlib import Path
import statistics
import math
from vizdoom_battle.engine_workers import engine_buttons
from vizdoom_battle.profiles import AI_VS_AI


def load(path):
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    keyed = {}
    for row in rows:
        if row['kind'] in ('actions', 'observations'):
            key = (row['kind'], row['tic'], row['slot'])
            if key in keyed:
                raise ValueError(f'duplicate {key}')
            keyed[key] = row
    return keyed


def diff(a, b):
    return {key: [a.get(key), b.get(key)] for key in sorted(a.keys() | b.keys()) if a.get(key) != b.get(key)}


def compare(first, second):
    assert first.keys() == second.keys(), 'missing or extra tic/slot'
    result = {'action_equal': True, 'initial_public_equal': True,
              'first': {}, 'mismatch_counts': {}, 'per_slot': {str(i): {} for i in (0, 1)}}
    for key in sorted(first, key=lambda k: (k[1], k[2], k[0])):
        a, b = first[key], second[key]
        kind, tic, slot = key
        if kind == 'actions':
            if a != b:
                result['action_equal'] = False
                result.setdefault('first_action_difference', {'tic': tic, 'slot': slot, 'a': a, 'b': b})
            continue
        channels = {'image': {'sha256': a['image_sha256']}, 'measurements': a['measurements'],
                    'diagnostic': {k: v for k, v in (a.get('diagnostic') or {}).items() if k not in ('command', 'submitted_buttons', 'players')},
                    'world': {'players': (a.get('diagnostic') or {}).get('players')}}
        other = {'image': {'sha256': b['image_sha256']}, 'measurements': b['measurements'],
                 'diagnostic': {k: v for k, v in (b.get('diagnostic') or {}).items() if k not in ('command', 'submitted_buttons', 'players')},
                 'world': {'players': (b.get('diagnostic') or {}).get('players')}}
        for channel in channels:
            differences = diff(channels[channel], other[channel])
            if differences:
                if tic == 1 and channel in ('image', 'measurements'):
                    result['initial_public_equal'] = False
                evidence = {'tic': tic, 'slot': slot, 'differences': differences}
                result['first'].setdefault(channel, evidence)
                result['per_slot'][str(slot)].setdefault(channel, evidence)
                result['mismatch_counts'][channel] = result['mismatch_counts'].get(channel, 0) + 1
    if result['first']:
        first_tic = min(d['tic'] for d in result['first'].values())
        first_slot = min(d['slot'] for d in result['first'].values() if d['tic'] == first_tic)
        result['context'] = []
        for tic in range(max(1, first_tic-2), min(8400, first_tic+2)+1):
            if ('observations', tic, first_slot) not in first:
                continue
            result['context'].append({'tic': tic, 'slot': first_slot,
                'input': first.get(('actions', tic-1, first_slot), {}).get('action'),
                'before': {k: v for k, v in first['observations', tic, first_slot].items() if k != 'probe_seconds'},
                'after': {k: v for k, v in second['observations', tic, first_slot].items() if k != 'probe_seconds'}})
    return result


def integrity(rows, mode, seed):
    actions = [r for k, r in rows.items() if k[0] == 'actions']
    obs = [r for k, r in rows.items() if k[0] == 'observations']
    slots = [r.get('diagnostic') for r in obs if r.get('diagnostic')]
    replay = json.loads(Path(__file__).with_name(f'actions-{seed}.json').read_text())
    input_mismatches = 0
    for r in actions:
        expected = replay[str(r['slot'])][str(r['tic'])].copy()
        if mode == 'random-no-select':
            expected['weapon'] = 0
        elif mode == 'select-only':
            expected.update(buttons=[0] * 7, turn_delta=0.)
        elif mode in ('noop', 'move', 'turn', 'fire'):
            expected = {'buttons': [int(mode == 'move'), 0, 0, 0, int(mode == 'fire'), 0, 0],
                        'turn_delta': 3. if mode == 'turn' else 0., 'weapon': 0}
        input_mismatches += r['action'] != expected
    last_action_errors = []
    native_input_errors = []
    native_input_exact_errors = 0
    max_native_input_delta = 0.
    input_indices = [b.value for b in engine_buttons(AI_VS_AI)]
    for r in obs:
        tic, slot = r['tic'], r['slot']
        if tic == 1 or not r.get('diagnostic'):
            continue
        a = rows['actions', tic-1, slot]['action']
        expected = [*a['buttons'], a['turn_delta'], *(int(a['weapon'] == i) for i in range(1, 8))]
        if 'submitted_buttons' in r['diagnostic']:
            actual = [r['diagnostic']['submitted_buttons'][i] for i in input_indices]
            native_input_exact_errors += actual != expected
            max_native_input_delta = max(max_native_input_delta, max(abs(a-b) for a,b in zip(actual, expected)))
            if not all(math.isclose(a, b, rel_tol=0, abs_tol=1e-12 if i == 7 else 0) for i, (a,b) in enumerate(zip(actual, expected))):
                native_input_errors.append({'tic': tic, 'slot': slot})
        if r['diagnostic']['last_action'] != expected:
            last_action_errors.append({'tic': tic, 'slot': slot})
    world = [rows['observations', t, 0]['diagnostic']['players'] == rows['observations', t, 1]['diagnostic']['players']
             for t in range(1, 8401) if (rows.get(('observations', t, 0), {}).get('diagnostic') or {}).get('players') is not None]
    return {'diagnostic_samples': len(slots),
            'native_probe_samples': sum('native_game_tic' in d for d in slots),
            'declared_input_mismatches': input_mismatches,
            'native_input_exact_mismatches': native_input_exact_errors,
            'native_input_max_absolute_delta': max_native_input_delta,
            'native_input_turn_tolerance': 1e-12,
            'native_input_mismatches': len(native_input_errors),
            'native_input_first_error': next(iter(native_input_errors), None),
            'world_snapshots': len(world), 'world_mismatches': sum(not v for v in world),
            'world_first_mismatch_tic': next((i+1 for i, equal in enumerate(world) if not equal), None),
            'actions': len(actions), 'observations': len(obs),
            'complete_tics_slots': all(sorted(k[1] for k in rows if k[0] == kind and k[2] == slot) == list(range(1, 8401))
                                       for kind in ('actions', 'observations') for slot in (0, 1)),
            'accepted_all': all(r['accepted'] for r in actions),
            'player_number_matches_slot': all(r['diagnostic']['PLAYER_NUMBER'] == (0 if mode == 'single' else r['slot']) for r in obs if r.get('diagnostic')),
            'state_tic_matches': all(r['diagnostic']['state_tic'] == r['tic'] for r in obs if r.get('diagnostic')),
            'repeat_read_equal': all(d['repeat_read_equal'] for d in slots),
            'last_action_cache_mismatches': len(last_action_errors),
            'last_action_cache_first_error': next(iter(last_action_errors), None),
            'native_static_seeds': sorted({d['static_seed'] for d in slots if 'static_seed' in d}),
            'player_snapshot_counts': sorted({len(d['players']) for d in slots if 'players' in d}),
            'native_game_tic_matches': all(r['diagnostic'].get('native_game_tic', r['tic']) == r['tic'] for r in obs if r.get('diagnostic')),
            'demo_command_buffer_all_zero': all(not any(d.get('command', [])) for d in slots),
            'probe_seconds_sum_both_workers': sum(r.get('probe_seconds') or 0 for r in obs),
            'probe_seconds_median': statistics.median([r['probe_seconds'] for r in obs if r.get('probe_seconds') is not None]) if slots else None}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('campaigns', nargs='+', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    report = {'attempts': [], 'comparisons': [], 'manifest': []}
    pairs = {}
    for directory in args.campaigns:
        campaign = json.loads((directory / 'results.json').read_text())
        for item in campaign['attempts']:
            result = item.get('result', {})
            path = result.get('recording', {}).get('path')
            entry = {k: item[k] for k in ('case', 'mode', 'seed', 'repeat', 'ok', 'elapsed_seconds')}
            entry['campaign'] = str(directory)
            entry['error'] = item.get('error')
            entry['cleanup'] = result.get('cleanup')
            entry['runtime_cleanup'] = {k: result.get('runtime', {}).get(k) for k in ('containers_remaining', 'filesystem_remaining')}
            entry['stats'] = result.get('stats')
            entry['winner_slot'] = result.get('winner_slot')
            entry['reason'] = result.get('reason')
            entry['image_ids'] = result.get('runtime', {}).get('resolved_images')
            entry['action_series_sha256'] = result.get('reproducibility', {}).get('accepted_action_series_sha256')
            entry['initial_public_sha256'] = result.get('reproducibility', {}).get('initial_public_sha256')
            entry['runtime_seconds'] = result.get('runtime', {}).get('elapsed_seconds')
            entry['controller_seconds'] = result.get('elapsed_seconds')
            if path:
                path = Path(path)
                rows = load(path)
                entry['integrity'] = integrity(rows, item['mode'], item['seed'])
                assert hashlib.sha256(path.read_bytes()).hexdigest() == result['recording']['sha256'] == result['recording']['recovered_sha256'], 'recovered trace hash differs'
                report['manifest'].append({'path': str(path.resolve()), 'bytes': path.stat().st_size,
                                           'sha256': hashlib.sha256(path.read_bytes()).hexdigest()})
                if item['ok']:
                    key = (str(directory), item['mode'], item['seed'])
                    if key not in pairs:
                        pairs[key] = (item['repeat'], rows)
                    else:
                        base_repeat, base = pairs.pop(key)
                        compared = compare(base, rows)
                        report['comparisons'].append({'campaign': str(directory), 'mode': item['mode'], 'seed': item['seed'],
                                                      'repeats': [base_repeat, item['repeat']], **compared})
            report['attempts'].append(entry)
    (args.output / 'results.json').write_text(json.dumps(report, indent=2) + '\n')
    with (args.output / 'divergence.csv').open('w') as stream:
        writer = csv.writer(stream, lineterminator='\n')
        writer.writerow(['mode', 'seed', 'channel', 'tic', 'slot', 'variables'])
        for r in report['comparisons']:
            for channel in ('image', 'measurements', 'diagnostic', 'world'):
                d = r['first'].get(channel, {})
                writer.writerow([r['mode'], r['seed'], channel, d.get('tic'), d.get('slot'), ','.join(d.get('differences', {}))])
    print(json.dumps({'attempts': len(report['attempts']), 'comparisons': [
        {k: r[k] for k in ('mode', 'seed', 'first')} for r in report['comparisons']]}))


if __name__ == '__main__':
    main()

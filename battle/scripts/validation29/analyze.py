"""Replay every saved public RGB input; validate coverage, actions and combat evidence."""
import argparse
import base64
from collections import Counter
import csv
import hashlib
import json
from pathlib import Path
import zlib
from codec import decode

from jsonschema import Draft202012Validator
from vizdoom_battle.game_io import PublicObservation, validate_action
from vizdoom_battle.ownership import atomic_json
from vizdoom_battle.profiles import AI_VS_AI
from vizdoom_battle.results import MatchResult
from agent import VisualAgent


def analyze(item):
    r = item['result']
    path = Path(r['recording']['path'])
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    assert digest == r['recording']['recovered_sha256'] == r['recording']['sha256']
    assert path.stat().st_size == r['recording']['bytes'] == r['recording']['recovered_bytes']
    assert not r['recording']['truncated'] and not r['recording']['error']
    rows = [json.loads(line) for line in path.open()]
    obs = [[x for x in rows if x['kind'] == 'observations' and x['slot'] == s] for s in (0, 1)]
    actions = [[x for x in rows if x['kind'] == 'actions' and x['slot'] == s] for s in (0, 1)]
    expected = list(range(r['start_tic'], r['end_tic']))
    stats, events, decisions = [], [], []
    for slot in (0, 1):
        assert [x['tic'] for x in actions[slot]] == expected
        assert [x['tic'] for x in obs[slot]][:len(expected)] == expected
        assert len(obs[slot]) in (len(expected), len(expected)+1)
        agent = VisualAgent(r['seed']+slot, item['mode'])
        agent.reset(AI_VS_AI.io_for(slot))
        previous_rgb = bytes(57600)
        modes, candidates, centered, attacks, health_drops, respawns, ammo_drops, unsafe, ready_attacks = Counter(), 0, 0, 0, 0, 0, 0, 0, 0
        previous = None
        slot_decisions = []
        for o, a in zip(obs[slot], actions[slot]):
            if 'rgb_palette_zlib_base64' in o:
                rgb = decode(base64.b64decode(o['rgb_palette_zlib_base64']))
            elif 'rgb_xor_zlib_base64' in o:
                delta = zlib.decompress(base64.b64decode(o['rgb_xor_zlib_base64']))
                rgb = bytes(a ^ b for a, b in zip(previous_rgb, delta))
            else:
                rgb = zlib.decompress(base64.b64decode(o['rgb_zlib_base64']))
            previous_rgb = rgb
            assert len(rgb) == 57600 and hashlib.sha256(rgb).hexdigest() == o['image_sha256']
            po = PublicObservation(o['tic'], rgb, tuple(o['measurements'].items()))
            actual = agent.act(po).to_payload()
            assert actual == a['action'] and a['accepted']
            assert validate_action(AI_VS_AI.action, actual).accepted
            m = o['measurements']
            attack = actual['buttons'][4]
            modes[agent.last['state']] += 1
            candidates += agent.last['candidate'] is not None
            centered += bool(agent.last['candidate'] and abs(agent.last['candidate']['x']-79.5) < 7)
            attacks += attack
            ready_attacks += int(bool(attack and m['attack_ready']))
            unsafe += int(bool(attack and m['selected_weapon'] in (5, 7)))
            slot_decisions.append({'tic': o['tic'], 'image_sha256': o['image_sha256'], 'state': agent.last['state'], 'candidate': agent.last['candidate']})
            if previous:
                pm = previous['measurements']
                drop = not pm['dead'] and m['health'] < pm['health']
                respawn = pm['dead'] and not m['dead']
                ammo_drop = m['selected_weapon'] == pm['selected_weapon'] and m['ammo'] < pm['ammo']
                health_drops += int(drop)
                respawns += int(respawn)
                ammo_drops += int(ammo_drop)
                frag_delta = o['referee']['frags'] - previous['referee']['frags']
                death_delta = o['referee']['deaths'] - previous['referee']['deaths']
                if drop or respawn or frag_delta or death_delta:
                    events.append({'slot': slot, 'tic': o['tic'], 'health_before': pm['health'], 'health_after': m['health'],
                        'dead_before': pm['dead'], 'dead_after': m['dead'], 'respawn': respawn,
                        'frag_delta': frag_delta, 'death_delta': death_delta,
                        'weapon': m['selected_weapon'], 'ammo': m['ammo']})
            previous = o
        stats.append({'slot': slot, 'states': dict(modes), 'candidate_samples': candidates,
            'centered_candidate_samples': centered, 'attack_actions': attacks, 'ready_attack_actions': ready_attacks,
            'health_drop_samples': health_drops, 'respawns': respawns, 'ammo_drop_samples': ammo_drops,
            'unsafe_weapon_attack_samples': unsafe,
            'selected_weapons': dict(Counter(x['measurements']['selected_weapon'] for x in obs[slot])),
            'dead_samples': sum(x['measurements']['dead'] for x in obs[slot]),
            'empty_ammo_samples': sum(x['measurements']['ammo'] == 0 for x in obs[slot]),
            'min_health': min(x['measurements']['health'] for x in obs[slot])})
        decisions.append(slot_decisions)
    # Correlate engine frag/death transitions between observers within 10 tics.
    # This is observer alignment, not an exact claim of network hit latency.
    paired = []
    for event in events:
        if event['frag_delta'] > 0:
            nearby = [x for x in events if x['slot'] != event['slot'] and x['death_delta'] > 0 and abs(x['tic']-event['tic']) <= 10]
            paired.append({'frag': event, 'opposing_deaths': nearby})
    for pair in paired:
        context = []
        for slot in (0, 1):
            by_tic = {o['tic']: (o, ac, d) for o, ac, d in zip(obs[slot], actions[slot], decisions[slot])}
            for offset in (-35, -15, -5, -1, 0, 1, 5):
                tic = pair['frag']['tic'] + offset
                if tic in by_tic:
                    o, ac, d = by_tic[tic]
                    context.append({'slot': slot, 'tic': tic, 'measurements': o['measurements'],
                        'referee': o['referee'], 'image_sha256': o['image_sha256'],
                        'action': ac['action'], 'decision': d})
        pair['context'] = context
        death_tics = [d['tic'] for d in pair['opposing_deaths']]
        t = min(death_tics, default=pair['frag']['tic'])
        shooter = pair['frag']['slot']
        victim = 1 - shooter
        pair['victim_health_drops'] = [e['tic'] for e in events if e['slot'] == victim and t-100 <= e['tic'] <= t+10 and e['health_after'] < e['health_before']]
        pair['victim_dead_transitions'] = [e['tic'] for e in events if e['slot'] == victim and t-10 <= e['tic'] <= t+10 and not e['dead_before'] and e['dead_after']]
        pair['shooter_ammo_drops'] = [b['tic'] for a, b in zip(obs[shooter], obs[shooter][1:]) if t-100 <= b['tic'] <= t and a['measurements']['selected_weapon'] == b['measurements']['selected_weapon'] and a['measurements']['ammo'] > b['measurements']['ammo']]
        pair['prior_shooter_attacks'] = [a['tic'] for a in actions[shooter] if t-100 <= a['tic'] <= t and a['action']['buttons'][4]]
    frags = [s['frags'] for s in r['stats']]
    expected_winner = None if frags[0] == frags[1] else int(frags[1] > frags[0])
    assert r['winner_slot'] == expected_winner
    assert r['outcome'] == ('draw' if expected_winner is None else 'win')
    assert all(s['kills'] is None for s in r['stats'])
    assert r['invalid_actions'] == [0, 0]
    assert r['completed'] and r['game_tics'] == 8400
    assert not r['cleanup']['runtime']['containers_remaining'] and not r['cleanup']['runtime']['filesystem_remaining']
    assert not any(r['cleanup']['engine'][k] for k in ('workers_alive', 'engines_alive', 'owned_ipc_remaining'))
    return {'match_id': r['match_id'], 'mode': item['mode'], 'seed': r['seed'],
        'stats': r['stats'], 'winner_slot': r['winner_slot'], 'outcome': r['outcome'], 'reason': r['reason'],
        'game_tics': r['game_tics'], 'tic_per_second': r['pacing']['game_tics_per_second'],
        'controller_seconds': r['elapsed_seconds'], 'runtime_seconds': r['resources']['runtime_elapsed_seconds'],
        'public': stats, 'events': sorted(events, key=lambda x:(x['tic'], x['slot'])), 'paired_frags': paired,
        'recording': {'path': str(path), 'bytes': path.stat().st_size, 'sha256': digest},
        'last_observed_referee': [slot[-1]['referee'] for slot in obs],
        'terminal_stat_delta': [{k: r['stats'][i][k] - obs[i][-1]['referee'][k] for k in ('frags', 'deaths')} for i in (0, 1)],
        'verified_actions': [len(x) for x in actions], 'verified_rgb_inputs': [len(x) for x in obs],
        'replay_decision_sha256': hashlib.sha256(json.dumps(decisions, sort_keys=True).encode()).hexdigest()}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--input', type=Path, required=True)
    p.add_argument('--output', type=Path, required=True)
    a = p.parse_args()
    a.output.mkdir(parents=True, exist_ok=True)
    report = json.loads((a.input/'results.json').read_text())
    validator = Draft202012Validator(json.loads(Path('../docs/schemas/match-result.schema.json').read_text()))
    results = {}
    for name, item in report['cases'].items():
        validator.validate(item['result'])
        MatchResult.model_validate(item['result'])
        results[name] = analyze(item)
        atomic_json(a.output/'analysis.json', results)
    repeats = {}
    for seed in (42, 123, 2026):
        pair = [report['cases'].get(f'visual-s{seed}-r{i}') for i in (0, 1)]
        if not all(pair):
            continue
        rs = [x['result'] for x in pair]
        def first_difference(kind):
            def records(result):
                with Path(result['recording']['path']).open() as stream:
                    for line in stream:
                        row = json.loads(line)
                        if row['kind'] == kind:
                            yield row
            for left, right in zip(records(rs[0]), records(rs[1])):
                if left != right:
                    return {'tic': left['tic'], 'slot': left['slot'],
                            'left_image_sha256': left.get('image_sha256'),
                            'right_image_sha256': right.get('image_sha256'),
                            'measurement_difference': {k: [left['measurements'][k], right['measurements'][k]]
                                for k in left.get('measurements', {}) if left['measurements'][k] != right['measurements'][k]},
                            'left_action': left.get('action'), 'right_action': right.get('action')}
            return None
        repeats[str(seed)] = {'first_observation_difference': first_difference('observations'),
            'first_action_difference': first_difference('actions'), 'initial_equal': rs[0]['reproducibility']['initial_public_sha256'] == rs[1]['reproducibility']['initial_public_sha256'],
            'action_series_equal': rs[0]['reproducibility']['accepted_action_series_sha256'] == rs[1]['reproducibility']['accepted_action_series_sha256'],
            'stats_equal': rs[0]['stats'] == rs[1]['stats'], 'winners': [r['winner_slot'] for r in rs],
            'observation_decision_equal': results[f'visual-s{seed}-r0']['replay_decision_sha256'] == results[f'visual-s{seed}-r1']['replay_decision_sha256']}
    # Always retain failures; analysis of failed/incomplete traces fails loudly.
    atomic_json(a.output/'results.json', report)
    atomic_json(a.output/'environment.json', json.loads((a.input/'environment.json').read_text()))
    atomic_json(a.output/'reproducibility.json', repeats)
    csv_rows = []
    for x in results.values():
        for s in (0, 1):
            csv_rows.append({'match_id': x['match_id'], 'mode': x['mode'], 'seed': x['seed'],
                'slot': s, **{k: x['stats'][s][k] for k in ('frags', 'deaths', 'kills')},
                **{k: v for k, v in x['public'][s].items() if k not in ('slot', 'states', 'selected_weapons')},
                'winner_slot': x['winner_slot'], 'outcome': x['outcome'], 'tic_per_second': x['tic_per_second'],
                'controller_seconds': x['controller_seconds'], 'runtime_seconds': x['runtime_seconds']})
    with (a.output/'matches.csv').open('w') as stream:
        w = csv.DictWriter(stream, fieldnames=csv_rows[0], lineterminator='\n')
        w.writeheader()
        w.writerows(csv_rows)
    confirmed = [x['match_id'] for x in results.values() if x['mode'] == 'visual' and
        any(p['opposing_deaths'] and p['prior_shooter_attacks'] and p['victim_health_drops'] and p['victim_dead_transitions'] and p['shooter_ammo_drops'] for p in x['paired_frags']) and
        sum(s['respawns'] for s in x['public']) > 0]
    summary = {'cases': len(results), 'errors': report['errors'], 'verified_actions': sum(sum(x['verified_actions']) for x in results.values()),
        'verified_rgb_inputs': sum(sum(x['verified_rgb_inputs']) for x in results.values()),
        'combat_confirmed_matches': confirmed,
        'analysis_source_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        'verdict': 'COMBAT_CONFIRMED' if len(confirmed) >= 2 else 'PARTIAL',
        'note': 'fixed seeds do not imply identical observation/action/outcome series; HP drops alone are not player damage proof'}
    atomic_json(a.output/'verification.json', summary)
    print(json.dumps(summary))


if __name__ == '__main__':
    main()

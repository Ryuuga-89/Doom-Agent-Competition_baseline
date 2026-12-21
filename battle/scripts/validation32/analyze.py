"""Recompute descriptive statistics and operational gates from every raw result."""
import argparse
from collections import Counter
import csv
import json
import math
from pathlib import Path
import random
import statistics as st

from vizdoom_battle.ownership import atomic_json


def wilson(wins, n, z=1.959963984540054):
    if not n:
        return None
    p = wins/n
    d = 1+z*z/n
    center = (p+z*z/(2*n))/d
    half = z*math.sqrt(p*(1-p)/n+z*z/(4*n*n))/d
    return [max(0., center-half), min(1., center+half)]


def quantile(values, p):
    if not values:
        return None
    x = sorted(values)
    pos = (len(x)-1)*p
    low = int(pos)
    return x[low]+(x[min(low+1, len(x)-1)]-x[low])*(pos-low)


def describe(values):
    return {'n': len(values), 'mean': st.mean(values) if values else None,
            'median': st.median(values) if values else None, 'p95': quantile(values, .95),
            'min': min(values) if values else None, 'max': max(values) if values else None,
            'sample_sd': st.stdev(values) if len(values)>1 else None}


def summary(rows):
    completed = [r for r in rows if r['completed']]
    n = len(completed)
    wins = sum(r['winner_role']=='A' for r in completed)
    losses = sum(r['winner_role']=='B' for r in completed)
    draws = n-wins-losses
    return {'attempts': len(rows), 'completed': n, 'wins_A': wins, 'wins_B': losses, 'draws': draws,
        'aborted': len(rows)-n, 'abnormal_rate': (len(rows)-n)/len(rows) if rows else None,
        'abnormal_wilson95': wilson(len(rows)-n, len(rows)),
        'win_rate_A_draws_count_as_nonwins': wins/n if n else None,
        'win_wilson95': wilson(wins, n), 'decisive_win_rate_A': wins/(wins+losses) if wins+losses else None,
        'decisive_wilson95': wilson(wins, wins+losses),
        'frag_difference_A_minus_B': describe([r['frag_diff_A'] for r in completed]),
        'deaths_A': describe([r['death_A'] for r in completed]), 'deaths_B': describe([r['death_B'] for r in completed]),
        'game_tics': describe([r['game_tics'] for r in completed])}


def bootstrap(rows, clustered=False, draws=10000):
    """Seed-cluster resampling is sensitivity analysis with ONLY three clusters."""
    rng = random.Random(32)
    groups = [[r for r in rows if r['seed']==s] for s in sorted({r['seed'] for r in rows})]
    wins, frags = [], []
    if not rows:
        return None
    for _ in range(draws):
        sample = ([r for g in rng.choices(groups, k=len(groups)) for r in g] if clustered
                  else rng.choices(rows, k=len(rows)))
        wins.append(sum(r['winner_role']=='A' for r in sample)/len(sample))
        frags.append(st.mean(r['frag_diff_A'] for r in sample))
    return {'draws': draws, 'rng_seed': 32, 'win_rate_percentile95': [quantile(wins, .025), quantile(wins, .975)],
            'mean_frag_difference_percentile95': [quantile(frags, .025), quantile(frags, .975)]}


def write_csv(path, rows):
    with path.open('w') as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]), lineterminator='\n')
        writer.writeheader()
        writer.writerows(rows)


def analyze(source, output):
    output.mkdir(exist_ok=True, parents=True)
    report = json.loads((source/'results.json').read_text())
    rows, performance, event_checks = [], [], []
    for batch in report['batches']:
        events = json.loads((source/(batch['label']+'-events.json')).read_text())
        queued = [e['match_id'] for e in events if e['state']=='queued']
        starting = [e['match_id'] for e in events if e['state']=='starting']
        active, max_active, peak_cpu, peak_memory = {}, 0, 0, 0
        timings = {}
        for e in events:
            timings.setdefault(e['match_id'], {})[e['state']] = e['at']
            if e['state']=='starting':
                active[e['match_id']] = e['reservation']
                max_active = max(max_active, len(active))
                peak_cpu = max(peak_cpu, sum(v[0] for v in active.values()))
                peak_memory = max(peak_memory, sum(v[1] for v in active.values()))
            elif e['state'] in ('succeeded', 'failed'):
                active.pop(e['match_id'], None)
        event_checks.append({'batch': batch['label'], 'fifo': starting==queued, 'max_active': max_active,
                             'peak_reserved_cpus': peak_cpu, 'peak_reserved_memory': peak_memory,
                             'queue_wait_seconds': describe([t['starting']-t['queued'] for t in timings.values() if 'starting' in t])})
        for item in [m for m in report['matches'] if m['batch']==batch['label']]:
            r = item['result']
            if r is None:
                continue
            stats = {s['slot']: s for s in r['stats']}
            a_slot = next((p['slot'] for p in r['participants'] if p['id']=='A'), 0)
            winner_role = ('A' if r['winner_slot']==a_slot else 'B') if r['winner_slot'] is not None else None
            row = {'match_id': r['match_id'], 'mode': item['mode'], 'batch': batch['label'], 'seed': r['seed'],
                   'repeat': item['repeat'], 'A_slot': a_slot, 'completed': r['completed'], 'outcome': r['outcome'],
                   'winner_slot': r['winner_slot'], 'winner_role': winner_role,
                   'frag0': stats.get(0, {}).get('frags'), 'frag1': stats.get(1, {}).get('frags'),
                   'death0': stats.get(0, {}).get('deaths'), 'death1': stats.get(1, {}).get('deaths'),
                   'frag_diff_A': stats[a_slot]['frags']-stats[1-a_slot]['frags'] if len(stats)==2 else None,
                   'death_A': stats.get(a_slot, {}).get('deaths'), 'death_B': stats.get(1-a_slot, {}).get('deaths'),
                   'game_tics': r['game_tics'], 'failure_class': r['failure_class'], 'reason': r['reason'],
                   'tic_s': r['pacing'].get('game_tics_per_second'), 'controller_seconds': r['elapsed_seconds'],
                   'runtime_seconds': r['resources']['runtime_elapsed_seconds'],
                   'controller_cpu_seconds': (r['resources']['controller'] or {}).get('controller_cpu_seconds'),
                   'children_cpu_seconds': (r['resources']['controller'] or {}).get('children_cpu_seconds'),
                   'queue_seconds': timings[r['match_id']]['starting']-timings[r['match_id']]['queued']}
            rows.append(row)
    write_csv(output/'matches.csv', rows)
    visual = [r for r in rows if r['mode']=='visual']
    complete = [r for r in visual if r['completed']]
    stats = {'overall': summary(visual), 'by_seed': {str(s): summary([r for r in visual if r['seed']==s]) for s in [42, 123, 2026]},
             'by_repeat': {str(i): summary([r for r in visual if r['repeat']==i]) for i in range(10)},
             'by_A_slot': {str(i): summary([r for r in visual if r['A_slot']==i]) for i in (0, 1)},
             'iid_bootstrap': bootstrap(complete), 'seed_cluster_bootstrap_sensitivity_only': bootstrap(complete, True),
             'slot0': {'wins': sum(r['winner_slot']==0 for r in complete), 'draws': sum(r['outcome']=='draw' for r in complete),
                       'wilson95': wilson(sum(r['winner_slot']==0 for r in complete), len(complete))},
             'same_seed_results': {str(s): {'unique_final_stats': len({(r['frag0'], r['frag1'], r['death0'], r['death1']) for r in visual if r['seed']==s}),
                'winner_slots': [r['winner_slot'] for r in visual if r['seed']==s],
                'unique_action_hashes': len({m['result']['reproducibility']['accepted_action_series_sha256'] for m in report['matches'] if m['mode']=='visual' and m['seed']==s}),
                'unique_initial_hashes': len({json.dumps(m['result']['reproducibility'].get('initial_public_sha256'), sort_keys=True) for m in report['matches'] if m['mode']=='visual' and m['seed']==s})} for s in [42, 123, 2026]}}
    atomic_json(output/'statistics.json', stats)
    convergence = []
    for n in [5, 10, 20, 30]:
        if len(visual) >= n:
            s = summary(visual[:n])
            convergence.append({'n': n, 'wins_A': s['wins_A'], 'draws': s['draws'],
                'win_rate_A': s['win_rate_A_draws_count_as_nonwins'], 'ci_low': s['win_wilson95'][0],
                'ci_high': s['win_wilson95'][1], 'ci_width': s['win_wilson95'][1]-s['win_wilson95'][0],
                'frag_diff_mean': s['frag_difference_A_minus_B']['mean'], 'frag_diff_sd': s['frag_difference_A_minus_B']['sample_sd']})
    write_csv(output/'convergence.csv', convergence)
    samples = [json.loads(line) for line in (source/'timeseries.jsonl').read_text().splitlines()]
    for previous, current in zip(samples, samples[1:]):
        # Disappeared/new cgroups cannot supply a full interval delta. Retain
        # only jointly sampled counters; this is an explicit CPU lower bound.
        dt = current['at']-previous['at']
        shared = current['containers'].keys() & previous['containers'].keys()
        current['cpu_cores_interval_lower_bound'] = sum(max(0., current['containers'][cid]['cpu_seconds']-previous['containers'][cid]['cpu_seconds']) for cid in shared)/dt
    container_totals = {}
    for sample in samples:
        for cid, c in sample['containers'].items():
            old = container_totals.setdefault(cid, {'cpu_seconds_lower_bound': 0, 'memory_sampled_max': 0, 'memory_peak_observed': 0, 'samples': 0})
            old['cpu_seconds_lower_bound'] = max(old['cpu_seconds_lower_bound'], c['cpu_seconds'])
            old['memory_sampled_max'] = max(old['memory_sampled_max'], c['memory_bytes'])
            old['memory_peak_observed'] = max(old['memory_peak_observed'], c['memory_peak_bytes'])
            old['samples'] += 1
    isolation = json.loads((source/'isolation.json').read_text())
    metadata = {cid: info.get('labels', info.get('Config', {}).get('Labels', {})) for cid, info in isolation.items()}
    random_rows = [r for r in rows if r['mode']=='random']
    for label, selected in [('early', random_rows[:30]), ('middle', random_rows[30:70]), ('late', random_rows[70:])]:
        labels = {r['batch'] for r in selected}
        selected_samples = [s for s in samples if s['batch'] in labels]
        match_ids = {r['match_id'] for r in selected}
        usage = [v for cid, v in container_totals.items() if metadata.get(cid, {}).get('vizdoom.match') in match_ids]
        performance.append({'phase': label, 'matches': len(selected),
            'tic_s': describe([r['tic_s'] for r in selected if r['tic_s'] is not None]),
            'controller_seconds': describe([r['controller_seconds'] for r in selected]),
            'runtime_seconds': describe([r['runtime_seconds'] for r in selected]),
            'controller_and_children_cpu_seconds': describe([r['controller_cpu_seconds']+r['children_cpu_seconds'] for r in selected if r['controller_cpu_seconds'] is not None]),
            'host_load_one_minute': describe([s['host_load'][0] for s in selected_samples]),
            'sampled_aggregate_container_memory': describe([sum(c['memory_bytes'] for c in s['containers'].values()) for s in selected_samples]),
            'sampled_cpu_cores_lower_bound': describe([s['cpu_cores_interval_lower_bound'] for s in selected_samples if 'cpu_cores_interval_lower_bound' in s]),
            'host_available_ram_bytes': describe([s['host_available_ram_bytes'] for s in selected_samples]),
            'per_container_cpu_seconds_lower_bound': describe([v['cpu_seconds_lower_bound'] for v in usage]),
            'per_container_memory_peak_observed': describe([v['memory_peak_observed'] for v in usage]),
            'output_state_bytes_first': selected_samples[0]['output_state_bytes'] if selected_samples else None,
            'output_state_bytes_last': selected_samples[-1]['output_state_bytes'] if selected_samples else None})
    atomic_json(output/'performance.json', {'phases': performance, 'by_mode': {mode: {'tic_s': describe([r['tic_s'] for r in rows if r['mode']==mode and r['tic_s'] is not None]),
        'runtime_seconds': describe([r['runtime_seconds'] for r in rows if r['mode']==mode])} for mode in ['random', 'sf', 'visual']},
        'outcomes': dict(Counter(r['outcome'] for r in rows)),
        'failure_classes': dict(Counter(r['failure_class'] for r in rows if r['failure_class'])),
        'abnormal_rate': sum(not r['completed'] for r in rows)/len(rows),
        'abnormal_wilson95': wilson(sum(not r['completed'] for r in rows), len(rows)),
        'active_segment_seconds': sum(s['ended_unix']-s['started_unix'] for s in report.get('segments', [report])),
        'elapsed_seconds': report['ended_unix']-report['started_unix'], 'event_checks': event_checks,
        'container_totals': container_totals, 'samples': len(samples)})
    atomic_json(output/'failures.json', {'stop': report['stop'], 'matches': report['failures'],
        'all_result_failure_fields': [{'match_id': m['match_id'], 'completed': m['result']['completed'],
            'failure': m['result']['failure'], 'failure_class': m['result']['failure_class']} for m in report['matches']
            if m['result'] and (m['result']['failure'] or m['result']['failure_class'])],
        'unexecuted': report['unexecuted']})
    return stats


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--source', type=Path, required=True)
    p.add_argument('--output', type=Path, required=True)
    args = p.parse_args()
    analyze(args.source, args.output)

"""Derive compact gates, outcome pairs and workload accounting from full evidence."""
import json
from pathlib import Path
import statistics

root = Path('../docs/validation/issue28')
report = json.loads((root / 'results.json').read_text())
previous = json.loads(Path('../docs/validation/issue26/trace.json').read_text())
main = [a for a in report['attempts'] if Path(a['campaign']).name in
        ('issue28-baseline', 'issue28-interventions', 'issue28-fixed', 'issue28-world')]
reference = {}
for seed in (42, 123, 2026):
    expected = previous['cases'][f's{seed}-r0']['result']['reproducibility']
    selected = [a for a in main if a['seed'] == seed and a['mode'] in
                ('baseline', 'hash-only', 'cmd', 'no-prediction', 'no-weapon-render', 'single', 'world', 'world-no-prediction')]
    initial = [a for a in selected if a['mode'] not in ('no-weapon-render', 'single')]
    reference[seed] = {'replay_runs': len(selected),
                       'all_action_digests_match_issue26': all(a['action_series_sha256'] == expected['accepted_action_series_sha256'] for a in selected),
                       'initial_comparable_runs': len(initial),
                       'all_comparable_initial_public_match_issue26': all(a['initial_public_sha256'] == expected['initial_public_sha256'] for a in initial)}
checks = {name: all(a['integrity'][name] for a in main) for name in
          ('complete_tics_slots', 'accepted_all', 'player_number_matches_slot', 'state_tic_matches', 'repeat_read_equal', 'native_game_tic_matches')}
checks.update({'no_' + name: all(a['integrity'][name] == 0 for a in main) for name in
               ('declared_input_mismatches', 'last_action_cache_mismatches', 'native_input_mismatches')})
checks['all_main_attempts_ok'] = len(main) == 64 and all(a['ok'] for a in main)
checks['all_repeated_actions_equal'] = len(report['comparisons']) == 32 and all(c['action_equal'] for c in report['comparisons'])
checks['all_repeated_initial_public_equal'] = all(c['initial_public_equal'] for c in report['comparisons'])
summary = {'verdict': 'NONDETERMINISTIC', 'root_cause_status': 'PARTIAL', 'checks': checks,
           'issue26_reference': reference, 'attempts_total': len(report['attempts']), 'main_attempts': len(main),
           'complete_game_attempts': sum(a.get('reason') == 'time_limit' for a in report['attempts']),
           'failed_attempts': [{k: a[k] for k in ('case', 'campaign', 'error')} for a in report['attempts'] if not a['ok']],
           'actions_main': sum(a['integrity']['actions'] for a in main),
           'observations_main': sum(a['integrity']['observations'] for a in main),
           'raw_history_files': len(report['manifest']), 'raw_history_bytes': sum(m['bytes'] for m in report['manifest']),
           'sum_attempt_elapsed_seconds': sum(a['elapsed_seconds'] for a in report['attempts']),
           'maximum_native_turn_roundoff': max(a['integrity']['native_input_max_absolute_delta'] for a in main),
           'modes': {}}
for mode in sorted({a['mode'] for a in main}):
    selected = [a for a in main if a['mode'] == mode]
    compared = [c for c in report['comparisons'] if c['mode'] == mode]
    outcome_pairs = []
    for seed in sorted({a['seed'] for a in selected}):
        pair = [a for a in selected if a['seed'] == seed]
        outcome_pairs.append({'seed': seed, 'winner_slots': [a['winner_slot'] for a in pair],
                              'stats_equal': pair[0]['stats'] == pair[1]['stats']})
    summary['modes'][mode] = {
        'runs': len(selected), 'image_divergent_pairs': sum('image' in c['first'] for c in compared),
        'measurement_divergent_pairs': sum('measurements' in c['first'] for c in compared),
        'diagnostic_divergent_pairs': sum('diagnostic' in c['first'] for c in compared),
        'world_snapshots_per_run': [a['integrity']['world_snapshots'] for a in selected],
        'world_mismatches_per_run': [a['integrity']['world_mismatches'] for a in selected],
        'controller_seconds_median': statistics.median(a['controller_seconds'] for a in selected),
        'worker_probe_seconds_median_per_frame': statistics.median(a['integrity']['probe_seconds_median'] or 0 for a in selected),
        'outcomes': outcome_pairs}
(root / 'summary.json').write_text(json.dumps(summary, indent=2) + '\n')
assert all(checks.values()), checks
assert all(v['all_action_digests_match_issue26'] and v['all_comparable_initial_public_match_issue26'] for v in reference.values())
print(json.dumps({k: summary[k] for k in ('verdict', 'root_cause_status', 'checks', 'attempts_total', 'main_attempts', 'raw_history_bytes')}))

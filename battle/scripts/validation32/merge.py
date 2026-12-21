"""Combine disjoint campaign segments without retrying or dropping failures."""
import argparse
import json
from pathlib import Path
import shutil

from vizdoom_battle.ownership import atomic_json


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--core', type=Path, required=True)
    p.add_argument('--visual', type=Path, required=True)
    p.add_argument('--output', type=Path, required=True)
    a = p.parse_args()
    sources = [a.core, a.visual]
    reports = [json.loads((s/'results.json').read_text()) for s in sources]
    if any('ended_unix' not in r for r in reports):
        raise ValueError('all segments must finish before merging')
    a.output.mkdir(parents=True, exist_ok=False)
    matches = [m for r in reports for m in r['matches']]
    assert len({m['match_id'] for m in matches})==len(matches)
    combined = {'started_unix': reports[0]['started_unix'], 'ended_unix': reports[-1]['ended_unix'],
        'planned': 132, 'matches': matches, 'batches': [b for r in reports for b in r['batches']],
        'failures': [m for r in reports for m in r['failures']],
        'stop': [r['stop'] for r in reports if r['stop']],
        'verdict': 'PARTIAL' if any(r['failures'] for r in reports) else 'PASS',
        'unexecuted': 132-sum(m['result'] is not None for m in matches),
        'segments': [{'path': str(s), 'started_unix': r['started_unix'], 'ended_unix': r['ended_unix'],
                      'stop': r['stop'], 'verdict': r['verdict']} for s, r in zip(sources, reports)],
        'final_snapshot': reports[-1]['final_snapshot']}
    atomic_json(a.output/'results.json', combined)
    environment = json.loads((a.core/'environment.json').read_text())
    environment['supplementary_segment'] = json.loads((a.visual/'environment.json').read_text())
    atomic_json(a.output/'environment.json', environment)
    for name in ['limits.json', 'policy.json']:
        shutil.copyfile(a.core/name, a.output/name)
    isolation = {}
    with (a.output/'timeseries.jsonl').open('w') as stream:
        for source in sources:
            stream.write((source/'timeseries.jsonl').read_text())
            isolation.update(json.loads((source/'isolation.json').read_text()))
            for path in source.glob('*-events.json'):
                shutil.copyfile(path, a.output/path.name)
    atomic_json(a.output/'isolation.json', isolation)


if __name__ == '__main__':
    main()

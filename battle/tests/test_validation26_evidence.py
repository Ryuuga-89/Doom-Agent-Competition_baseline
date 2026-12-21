"""Keep published validation data parseable in lightweight CI, without rerunning Docker."""
import csv
import json
from collections import Counter
from pathlib import Path

from jsonschema import Draft202012Validator


EVIDENCE = Path(__file__).resolve().parents[2] / 'docs/validation/issue26'


def test_published_validation_results_match_schema_and_csv():
    schema = json.loads((EVIDENCE.parent.parent / 'schemas/match-result.schema.json').read_text())
    validator = Draft202012Validator(schema)
    count = 0
    ids = set()
    for name in ('baseline', 'trace', 'derived'):
        report = json.loads((EVIDENCE / f'{name}.json').read_text())
        for item in report['cases'].values():
            result = item['result']
            validator.validate(result)
            assert result['match_id'] not in ids
            ids.add(result['match_id'])
            count += 1
    with (EVIDENCE / 'performance.csv').open() as stream:
        rows = list(csv.DictReader(stream))
    assert {row['match_id'] for row in rows} == ids
    summary = json.loads((EVIDENCE / 'verification.json').read_text())
    assert count == summary['formal_results_verified']


def test_published_matrix_counts_and_trace_coverage():
    matrix = json.loads((EVIDENCE / 'matrix.json').read_text())
    assert dict(Counter(row['verdict'] for row in matrix['requirements'])) == matrix['counts']
    assert len({row['id'] for row in matrix['requirements']}) == len(matrix['requirements'])
    traces = json.loads((EVIDENCE / 'trace.json').read_text())['cases']
    assert len(traces) == 6
    for item in traces.values():
        assert item['trace']['aligned']
        assert item['trace']['action_counts'] == [8400, 8400]
        assert item['trace']['observation_counts'] == [8400, 8400]

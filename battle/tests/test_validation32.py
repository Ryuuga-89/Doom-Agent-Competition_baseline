"""Numerical and failure gates for the optional Issue32 campaign tools."""
import importlib.util
import csv
import hashlib
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def load(name):
    spec = importlib.util.spec_from_file_location('v32_'+name, ROOT/'battle/scripts/validation32'/f'{name}.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_wilson_extremes_empty_and_known_interval():
    a = load('analyze')
    assert a.wilson(0, 0) is None
    assert a.wilson(5, 10) == pytest.approx([.2365930905, .7634069095])
    assert a.wilson(0, 30)[1] == pytest.approx(.1135133932)
    assert a.wilson(30, 30)[0] == pytest.approx(.8864866068)


def test_draws_and_aborts_use_separate_denominators():
    a = load('analyze')
    rows = [dict(completed=True, winner_role=w, frag_diff_A=f, death_A=0, death_B=1, game_tics=8400)
            for w, f in [('A', 2), ('B', -1), (None, 0)]]
    rows.append(dict(completed=False, winner_role=None))
    s = a.summary(rows)
    assert s['wins_A']==1 and s['draws']==1 and s['aborted']==1
    assert s['win_rate_A_draws_count_as_nonwins']==1/3
    assert s['decisive_win_rate_A']==.5
    assert s['abnormal_rate']==.25
    assert s['frag_difference_A_minus_B']['mean']==pytest.approx(1/3)


def test_cleanup_types_and_any_residue_fail_closed():
    run = load('run')
    r = {'cleanup': {'engine': {'workers_alive': [], 'engines_alive': {}, 'owned_ipc_remaining': []},
                     'runtime': {'containers_remaining': [], 'filesystem_remaining': []}}}
    assert run.cleanup_ok(r)
    r['cleanup']['engine']['engines_alive']={'0': 123}
    assert not run.cleanup_ok(r)
    r['cleanup']['engine'] = None
    assert not run.cleanup_ok(r)


def test_bootstrap_is_reproducible_and_cluster_sensitive():
    a = load('analyze')
    rows = [dict(seed=s, winner_role='A' if s==42 else 'B', frag_diff_A=1 if s==42 else -1)
            for s in [42, 123, 2026] for _ in range(10)]
    assert a.bootstrap(rows, draws=200)==a.bootstrap(rows, draws=200)
    assert a.bootstrap(rows, True, draws=200)['win_rate_percentile95'][1] > a.bootstrap(rows, draws=200)['win_rate_percentile95'][1]


def test_published_coverage_failures_statistics_and_artifact_hashes():
    from collections import Counter
    from jsonschema import Draft202012Validator
    evidence = ROOT/'docs/validation/issue32'
    report = json.loads((evidence/'results.json').read_text())
    verify = json.loads((evidence/'verification.json').read_text())
    statistics = json.loads((evidence/'statistics.json').read_text())
    assert len(report['matches'])==132 and report['verdict']=='PARTIAL'
    assert Counter(m['mode'] for m in report['matches'])=={'random': 100, 'sf': 2, 'visual': 30}
    validator = Draft202012Validator(json.loads((ROOT/'docs/schemas/match-result.schema.json').read_text()))
    for m in report['matches']:
        r = m['result']
        validator.validate(r)
        assert r['completed'] == (m['mode']!='sf')
        if m['mode']=='sf':
            assert r['failure_class']=='startup_timeout' and r['game_tics']==0
        assert not r['cleanup']['runtime']['containers_remaining']
        assert not r['cleanup']['runtime']['filesystem_remaining']
    assert verify['ok'] and verify['gates']['sf_2_completed'] is False
    assert len(verify['operational_failures'])==2
    assert verify['final_owned_containers']==verify['final_resources']==verify['final_workers']==[]
    with (evidence/'matches.csv').open() as f:
        rows = list(csv.DictReader(f))
    assert len(rows)==132
    visual = [r for r in rows if r['mode']=='visual']
    assert Counter(r['seed'] for r in visual)=={'42': 10, '123': 10, '2026': 10}
    assert statistics['overall']['wins_A']==sum(r['winner_role']=='A' for r in visual)
    assert statistics['overall']['draws']==sum(r['outcome']=='draw' for r in visual)
    published_files = {
        'convergence.svg', 'matches.csv', 'resources.svg', 'results.json',
        'statistics.json', 'verification.json',
    }
    public_manifest = json.loads((evidence/'public-manifest.json').read_text())
    assert public_manifest.keys() == published_files

    # git archive expands the marker. A checkout must verify the full manifest
    # even when that manifest is missing from the directory.
    scope = (evidence/'capture-scope.txt').read_text().strip()
    assert scope in {'$Format:public-snapshot$', 'public-snapshot'}
    manifests = [public_manifest]
    if scope == '$Format:public-snapshot$':
        complete_manifest = json.loads((evidence/'manifest.json').read_text())
        assert published_files <= complete_manifest.keys()
        manifests.append(complete_manifest)
    for manifest in manifests:
        for name, entry in manifest.items():
            data = (evidence/name).read_bytes()
            assert len(data)==entry['bytes']
            assert hashlib.sha256(data).hexdigest()==entry['sha256']

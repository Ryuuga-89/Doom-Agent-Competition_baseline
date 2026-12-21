"""Validation policy/codec checks, plus published evidence consistency."""
import csv
import importlib.util
import json
from pathlib import Path

import numpy as np
from jsonschema import Draft202012Validator

from vizdoom_battle.game_io import PublicObservation, validate_action
from vizdoom_battle.profiles import AI_VS_AI

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / 'battle/scripts/validation29'


def load(name):
    spec = importlib.util.spec_from_file_location('v29_' + name, SCRIPTS / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_lossless_rgb_codec_with_small_and_large_palettes():
    codec = load('codec')
    rng = np.random.default_rng(29)
    for rgb in (bytes(57600), rng.integers(0, 256, 57600, dtype=np.uint8).tobytes(),
                np.tile(np.arange(256, dtype=np.uint8), 225).tobytes()):
        assert codec.decode(codec.encode(rgb)) == rgb


def observation(image, dead=False):
    m = {field.name: False if field.dtype == 'bool' else 0 for field in AI_VS_AI.io_for(0).observation.measurements}
    m.update(health=100, ammo=50, ammo2=50, weapon2=1, selected_weapon=2, attack_ready=1, dead=dead, player_count=2)
    return PublicObservation(1, image.tobytes(), tuple(m.items()))


def test_visual_candidates_aim_and_hud_exclusion():
    agent = load('agent').VisualAgent()
    agent.reset(AI_VS_AI.io_for(0))
    rgb = np.zeros((3, 120, 160), np.uint8)
    rgb[1, 45:57, 110:117] = 100
    action = agent.act(observation(rgb))
    assert action.turn_delta > 0 and not action.buttons[4]
    rgb[:] = 0
    rgb[1, 45:57, 77:83] = 100
    action = agent.act(observation(rgb))
    assert abs(action.turn_delta) < 1 and action.buttons[4]
    rgb[:] = 0
    rgb[1, 90:110, 60:100] = 100
    assert agent.features(rgb)[0] is None


def test_stall_escape_and_dead_noop_and_legal_actions():
    agent = load('agent').VisualAgent()
    agent.reset(AI_VS_AI.io_for(0))
    rgb = np.zeros((3, 120, 160), np.uint8)
    for _ in range(12):
        action = agent.act(observation(rgb))
        assert validate_action(AI_VS_AI.action, action.to_payload()).accepted
    assert agent.last['state'] == 'escape' and action.buttons[1]
    action = agent.act(observation(rgb, dead=True))
    assert not any(action.buttons) and action.turn_delta == 0


def test_published_results_and_combat_verdict():
    evidence = ROOT / 'docs/validation/issue29'
    report = json.loads((evidence / 'results.json').read_text())
    analysis = json.loads((evidence / 'analysis.json').read_text())
    summary = json.loads((evidence / 'verification.json').read_text())
    validator = Draft202012Validator(json.loads((ROOT / 'docs/schemas/match-result.schema.json').read_text()))
    assert len(report['cases']) == 9 and not report['errors']
    assert set(analysis) == set(report['cases'])
    for name, item in report['cases'].items():
        r = item['result']
        validator.validate(r)
        assert r['invalid_actions'] == [0, 0]
        assert analysis[name]['verified_actions'] == [8400, 8400]
        assert analysis[name]['verified_rgb_inputs'] == [8400, 8400]
        assert not r['recording']['truncated']
        assert not r['cleanup']['runtime']['containers_remaining']
        assert not r['cleanup']['runtime']['filesystem_remaining']
    confirmed = [x for x in analysis.values() if x['mode'] == 'visual' and
                 any(p['opposing_deaths'] and p['prior_shooter_attacks'] and p['victim_health_drops'] and p['victim_dead_transitions'] and p['shooter_ammo_drops'] for p in x['paired_frags']) and
                 sum(s['respawns'] for s in x['public']) > 0]
    assert summary['combat_confirmed_matches'] == [x['match_id'] for x in confirmed]
    assert summary['verdict'] == ('COMBAT_CONFIRMED' if len(confirmed) >= 2 else 'PARTIAL')

    attempts = json.loads((evidence / 'attempts.json').read_text())
    manifest = json.loads((evidence / 'recording-manifest.json').read_text())
    assert len(manifest) == 12
    assert sum(x['truncated'] for x in manifest) == 1
    assert len({(x['phase'], x['case']) for x in manifest}) == 12
    for phase in attempts.values():
        for item in phase['cases'].values():
            validator.validate(item['result'])
    with (evidence / 'all-matches.csv').open() as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == 24
    assert {(x['phase'], x['case']) for x in rows} == {(x['phase'], x['case']) for x in manifest}
    assert json.loads((evidence / 'final-cleanup.json').read_text())['all_result_cleanup_empty']

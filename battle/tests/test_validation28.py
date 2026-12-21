"""Protect evidence comparisons from tic/slot mixups and missing records."""
import importlib.util
from pathlib import Path

import pytest


spec = importlib.util.spec_from_file_location('validation28_compare', Path(__file__).parents[1] / 'scripts/validation28/compare.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def observation(tic, slot, image='same', x=0):
    return {'kind': 'observations', 'tic': tic, 'slot': slot, 'image_sha256': image,
            'measurements': {'health': 100}, 'diagnostic': {'POSITION_X': x}}


def test_first_difference_uses_tic_then_slot_and_separates_channels():
    first = {('observations', t, s): observation(t, s) for t in (1, 2, 3) for s in (0, 1)}
    second = dict(reversed(list(first.items())))
    second['observations', 2, 1] = observation(2, 1, image='changed')
    second['observations', 3, 0] = observation(3, 0, x=1)
    result = module.compare(first, second)
    assert result['initial_public_equal']
    assert result['first']['image']['tic'] == 2
    assert result['first']['image']['slot'] == 1
    assert result['first']['diagnostic']['tic'] == 3
    assert 'measurements' not in result['first']


def test_missing_record_is_integrity_failure():
    with pytest.raises(AssertionError, match='missing or extra'):
        module.compare({('observations', 1, 0): observation(1, 0)}, {})


def test_duplicate_record_is_rejected(tmp_path):
    path = tmp_path / 'history.jsonl'
    path.write_text('{"kind":"actions","tic":1,"slot":0}\n' * 2)
    with pytest.raises(ValueError, match='duplicate'):
        module.load(path)


def test_referee_difference_does_not_change_initial_public_verdict():
    a = observation(1, 0)
    b = observation(1, 0)
    a['diagnostic']['players'] = [[0, 0]]
    b['diagnostic']['players'] = [[1, 0]]
    result = module.compare({('observations', 1, 0): a}, {('observations', 1, 0): b})
    assert result['initial_public_equal']
    assert result['first']['world']['tic'] == 1
    assert 'diagnostic' not in result['first']

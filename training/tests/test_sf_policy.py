"""SF model loading, normalization and recurrent inference equivalence."""

import json
from pathlib import Path
import sys
import pytest

np = pytest.importorskip('numpy')
torch = pytest.importorskip('torch')
pytest.importorskip('sample_factory')
from sample_factory.algo.utils.action_distributions import argmax_actions
from sample_factory.algo.utils.rl_utils import prepare_and_normalize_obs
from sample_factory.model.actor_critic import create_actor_critic
from sample_factory.model.model_utils import get_rnn_size
from sample_factory.utils.attr_dict import AttrDict

from vizdoom_training.sf_policy import CheckpointPolicy, policy_spaces

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from make_sf_fixture import make_fixture


def test_checkpoint_inference_matches_sf(tmp_path):
    make_fixture(tmp_path)
    policy = CheckpointPolicy(tmp_path / 'config.json', tmp_path / 'checkpoint.pth', deterministic=True)
    cfg = AttrDict(json.loads((tmp_path / 'config.json').read_text()))
    original = create_actor_critic(cfg, *policy_spaces())
    original.eval()
    original.model_to_device(torch.device('cpu'))
    original.load_state_dict(torch.load(tmp_path / 'checkpoint.pth', weights_only=False)['model'])
    rnn = torch.zeros((1, get_rnn_size(cfg)))
    for seed in range(5):
        rng = np.random.default_rng(seed)
        obs = {'obs': rng.integers(0, 256, (3, 72, 128), dtype=np.uint8),
               'measurements': rng.normal(size=23).astype(np.float32)}
        with torch.no_grad():
            normalized = prepare_and_normalize_obs(original, {k: torch.from_numpy(v).unsqueeze(0)
                                                               for k, v in obs.items()})
            result = original(normalized, rnn)
            expected = argmax_actions(original.action_distribution())[0].numpy().astype(np.int64)
        rnn = result['new_rnn_states']
        np.testing.assert_array_equal(policy(obs), expected)
        torch.testing.assert_close(policy.rnn, rnn, rtol=0, atol=0)
    policy.reset()
    assert torch.count_nonzero(policy.rnn) == 0
    config = json.loads((tmp_path / 'config.json').read_text())
    config['wide_aspect_ratio'] = True
    (tmp_path / 'config.json').write_text(json.dumps(config))
    with pytest.raises(ValueError, match='does not match'):
        CheckpointPolicy(tmp_path / 'config.json', tmp_path / 'checkpoint.pth')
    config['wide_aspect_ratio'] = False
    config['env_framestack'] = 4
    (tmp_path / 'config.json').write_text(json.dumps(config))
    with pytest.raises(ValueError, match='does not match'):
        CheckpointPolicy(tmp_path / 'config.json', tmp_path / 'checkpoint.pth')

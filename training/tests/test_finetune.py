"""Check the BC handoff at the boundary of the original SF learner."""

from functools import partial
import json

import pytest

torch = pytest.importorskip("torch")
pytest.importorskip("sample_factory")
from sample_factory.algo.learning.learner import Learner
from sample_factory.algo.utils.context import global_model_factory
from sample_factory.algo.utils.env_info import EnvInfo
from sample_factory.algo.utils.model_sharing import ParameterServer
from sample_factory.algo.utils.rl_utils import prepare_and_normalize_obs
from sample_factory.model.model_utils import get_rnn_size
from sf_examples.vizdoom.doom.doom_params import default_doom_cfg

from vizdoom_training.finetune import main, make_bc_initialized_model, read_bc_weights
from vizdoom_training.sf_policy import make_sf_model, policy_spaces


@pytest.fixture
def bc_source(tmp_path):
    torch.set_num_threads(1)
    torch.manual_seed(42)
    cfg = default_doom_cfg(env="doom_duel")
    cfg.device = "cpu"
    cfg.rnn_size = 32
    cfg.encoder_conv_mlp_layers = [32]
    model = make_sf_model(cfg)
    obs = {
        "obs": torch.full((2, 3, 72, 128), 64, dtype=torch.uint8),
        "measurements": torch.full((2, 23), 0.75),
    }
    prepare_and_normalize_obs(model, obs.copy())
    with torch.no_grad():
        model.critic_linear.weight.fill_(10)
        model.critic_linear.bias.fill_(10)
        model.returns_normalizer.running_mean.fill_(20)

    destination = tmp_path / "bc"
    destination.mkdir()
    (destination / "config.json").write_text(json.dumps(vars(cfg)))
    torch.save({
        "model": model.state_dict(),
        "optimizer": {"ignored": True},
        "train_step": 99,
        "env_steps": 12345,
        "best_performance": 222,
    }, destination / "checkpoint.pth")
    return destination, cfg, model.eval(), obs


def test_original_sf_learner_initializes_policy_and_fresh_rl_state(bc_source, tmp_path, monkeypatch):
    destination, cfg, bc_model, obs = bc_source
    cfg.seed = 7
    cfg.train_dir = str(tmp_path)
    cfg.experiment = "new-rl"
    cfg.serial_mode = True
    cfg.learning_rate = 2e-4
    torch.manual_seed(cfg.seed)
    fresh = make_sf_model(cfg)
    weights = read_bc_weights(destination, cfg)
    monkeypatch.setattr(
        global_model_factory(), "make_actor_critic_func",
        partial(make_bc_initialized_model, weights=weights),
    )
    obs_space, action_space = policy_spaces()
    env_info = EnvInfo(obs_space, action_space, 2, False, False, [1] * 7, True, 4)
    versions = torch.zeros(1, dtype=torch.int32)
    learner = Learner(cfg, env_info, versions, 0, ParameterServer(0, versions, serial_mode=True))
    learner.init()

    assert learner.train_step == learner.env_steps == 0
    assert learner.best_performance != 222
    assert not learner.optimizer.state_dict()["state"]
    assert learner.optimizer.param_groups[0]["lr"] == cfg.learning_rate
    assert versions[0] == 0
    initialized = learner.actor_critic.eval()
    for key, actual in initialized.state_dict().items():
        expected = fresh.state_dict()[key] if key.startswith(("critic_", "returns_normalizer.")) else weights[key]
        torch.testing.assert_close(actual, expected, rtol=0, atol=0)

    with torch.no_grad():
        rnn = torch.zeros(2, get_rnn_size(cfg))
        source_output = bc_model(prepare_and_normalize_obs(bc_model, obs.copy()), rnn)
        rl_output = initialized(prepare_and_normalize_obs(initialized, obs.copy()), rnn)
    for key in ("action_logits", "new_rnn_states"):
        torch.testing.assert_close(rl_output[key], source_output[key], rtol=0, atol=0)


@pytest.mark.parametrize("field,value", [
    ("normalize_input", False), ("use_rnn", False), ("nonlinearity", "relu"), ("env_frameskip", 1),
])
def test_read_rejects_incompatible_settings(bc_source, field, value):
    model_dir, cfg, _, _ = bc_source
    setattr(cfg, field, value)
    with pytest.raises(ValueError, match=field):
        read_bc_weights(model_dir, cfg)


def test_read_rejects_incompatible_state_dtype(bc_source):
    model_dir, cfg, model, _ = bc_source
    key = "action_parameterization.distribution_linear.weight"
    state = model.state_dict()
    state[key] = state[key].double()
    torch.save({"model": state}, model_dir / "checkpoint.pth")
    with pytest.raises(ValueError, match=key):
        read_bc_weights(model_dir, cfg)


def test_finetune_refuses_an_existing_experiment(tmp_path):
    experiment = tmp_path / "existing"
    experiment.mkdir()
    config = experiment / "config.json"
    config.write_text("existing experiment")
    with pytest.raises(SystemExit) as error:
        main([
            "--env=doom_duel", "--experiment=existing", f"--train_dir={tmp_path}",
            f"--bc-model-dir={tmp_path / 'unused'}",
        ])
    assert error.value.code == 2
    assert config.read_text() == "existing experiment"

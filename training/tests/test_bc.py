"""Behavior cloning on ordered episodes and SF checkpoint interchange."""

import pytest

np = pytest.importorskip("numpy")
torch = pytest.importorskip("torch")
pytest.importorskip("sample_factory")
from sample_factory.algo.utils.action_distributions import argmax_actions
from sample_factory.algo.utils.rl_utils import prepare_and_normalize_obs
from sample_factory.model.model_utils import get_rnn_size
from sf_examples.vizdoom.doom.doom_params import default_doom_cfg

from vizdoom_training.bc import fit_bc, save_bc_checkpoint, sf_sequence_loss, split_episodes
from vizdoom_training.duel_dataset import DuelDataset
from vizdoom_training.sf_policy import CheckpointPolicy, make_sf_model


def demonstrations(*lengths):
    dataset = DuelDataset.allocate(sum(lengths), {"environment": "doom_duel", "frame_skip": 4})
    start = 0
    for episode_id, length in enumerate(lengths):
        stop = start + length
        arrays = dataset.arrays
        arrays["episode_id"][start:stop] = episode_id
        arrays["step"][start:stop] = np.arange(length)
        arrays["episode_end"][stop - 1] = True
        arrays["measurements"][start:stop, 0] = episode_id
        arrays["obs"][start:stop] = (episode_id + 1) * 15
        arrays["actions"][start:stop] = (1, 0, 0, 0, 0, 0, 10)
        start = stop
    return dataset


def test_split_keeps_file_boundaries_and_rejects_out_of_order_rows():
    first = demonstrations(3)
    second = demonstrations(5, 2)
    train, validation = split_episodes([first, second])
    assert [len(actions) for _, actions in train] == [3, 5]
    assert [len(actions) for _, actions in validation] == [2]
    with pytest.raises(ValueError, match="at least two episodes"):
        split_episodes([first])
    second.arrays["step"][2] = 0
    with pytest.raises(ValueError, match="boundaries or step order"):
        split_episodes([first, second])


def test_fit_carries_detached_state_within_an_episode_and_resets_between_episodes():
    train, validation = split_episodes([demonstrations(3, 5, 2)])
    student = torch.nn.Linear(1, 1)
    optimizer = torch.optim.SGD(student.parameters(), lr=0.05)
    training_chunks = []

    def loss(observations, actions, state):
        assert set(observations) == {"obs", "measurements"}
        assert state is None or not state.requires_grad
        previous = None if state is None else int(state.item())
        if student.training:
            sample = int(observations["measurements"][0, 0])
            training_chunks.append((sample, len(actions), previous))
        prediction = student(observations["measurements"][:, :1])
        next_state = prediction.mean() * 0 + (previous or 0) + len(actions)
        return prediction.square().mean(), next_state

    fit_bc(student, optimizer, loss, train, validation, epochs=1, sequence_length=2)
    assert training_chunks == [(0, 2, None), (0, 1, 2), (1, 2, None), (1, 2, 2), (1, 1, 4)]


@pytest.mark.parametrize("use_rnn", (True, False))
def test_sf_bc_reduces_loss_and_saves_inference_checkpoint(tmp_path, use_rnn):
    torch.set_num_threads(1)
    torch.manual_seed(42)
    cfg = default_doom_cfg(env="doom_duel")
    cfg.device = "cpu"
    cfg.use_rnn = use_rnn
    cfg.rnn_size = 32
    cfg.encoder_conv_mlp_layers = [32]
    model = make_sf_model(cfg)
    initial_state = {key: value.clone() for key, value in model.state_dict().items()}
    train, validation = split_episodes([demonstrations(6, 5, 4)])
    optimizer = torch.optim.Adam(model.parameters(), lr=1e-3)
    history = fit_bc(
        model, optimizer, sf_sequence_loss(model), train, validation, epochs=4, sequence_length=3
    )
    assert history[-1]["train_loss"] < history[0]["train_loss"]
    state = model.state_dict()
    assert any(
        not torch.equal(value, initial_state[key])
        for key, value in state.items() if key.startswith("obs_normalizer.")
    )
    assert torch.equal(state["critic_linear.weight"], initial_state["critic_linear.weight"])

    output = tmp_path / "student"
    save_bc_checkpoint(output, cfg, model, {"loss": history})
    checkpoint = torch.load(output / "checkpoint.pth", map_location="cpu", weights_only=True)
    assert set(checkpoint) == {"model"}
    policy = CheckpointPolicy(output / "config.json", output / "checkpoint.pth", deterministic=True)
    for key, value in state.items():
        torch.testing.assert_close(policy.model.state_dict()[key], value, rtol=0, atol=0)
    observations, _ = validation[0]
    rnn = torch.zeros((1, get_rnn_size(cfg)))
    for index in range(len(observations["obs"])):
        with torch.no_grad():
            inputs = {key: tensor[index:index + 1] for key, tensor in observations.items()}
            normalized = prepare_and_normalize_obs(model, inputs)
            rnn = model(normalized, rnn)["new_rnn_states"]
            expected = argmax_actions(model.action_distribution())[0].numpy()
        np.testing.assert_array_equal(
            policy({key: tensor[index].numpy() for key, tensor in observations.items()}), expected
        )
        torch.testing.assert_close(policy.rnn, rnn, rtol=0, atol=0)
    policy.reset()
    assert torch.count_nonzero(policy.rnn) == 0

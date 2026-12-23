"""Verify same-decision labels, episode boundaries, and lossless NPZ storage."""

import os
from types import SimpleNamespace

import pytest

np = pytest.importorskip("numpy")
pytest.importorskip("sample_factory")

from vizdoom_training import collect_teacher
from vizdoom_training.duel_dataset import DuelDataset
from vizdoom_training.teacher import HeadingTeacher, NO_OP, make_teacher_duel
from sf_examples.vizdoom.doom.multiplayer.doom_multiagent import VizdoomEnvMultiplayer


ARRAY_NAMES = {
    "obs", "measurements", "actions", "slot", "episode_id", "step",
    "terminated", "truncated", "episode_end",
}


def test_archive_publish_is_exclusive(tmp_path, monkeypatch):
    dataset = DuelDataset.allocate(1, {})
    path = tmp_path / "result.npz"
    original = b"existing output"
    path.write_bytes(original)
    with pytest.raises(FileExistsError):
        dataset.save(path)
    assert path.read_bytes() == original
    assert list(tmp_path.iterdir()) == [path]

    def interrupted_write(staging, **_):
        staging.write(b"partial output")
        raise OSError("simulated write failure")

    monkeypatch.setattr(np, "savez_compressed", interrupted_write)
    with pytest.raises(OSError, match="simulated write failure"):
        dataset.save(tmp_path / "incomplete.npz")
    assert list(tmp_path.iterdir()) == [path]


def test_collection_copies_reused_buffers_and_tracks_joint_episode_end(monkeypatch):
    class ReusingDuel:
        skip_frames = 4
        env_config = SimpleNamespace(worker_index=0, vector_index=0)
        doom_duel_engine = {"path": "/engine/vizdoom-battle", "sha256": "a" * 64}

        def __init__(self):
            self.observations = [
                {"obs": np.zeros((3, 72, 128), np.uint8), "measurements": np.zeros(23, np.float32)}
                for _ in range(2)
            ]
            self.decisions = 0
            self.closed = False

        def reset(self):
            assert self.decisions == 0
            return self.observations, [{}, {}]

        def info(self):
            return [{"ANGLE": 90.0}, {"ANGLE": 270.0}]

        def step(self, actions):
            assert actions == [(*NO_OP[:-1], 0), NO_OP]
            self.decisions += 1
            for obs in self.observations:
                obs["obs"].fill(self.decisions)
                obs["measurements"].fill(self.decisions)
            flags = (
                ([True, False], [False, False]),
                ([False, True], [True, False]),
                ([False, False], [False, False]),
            )
            terminated, truncated = flags[self.decisions - 1]
            return self.observations, [0.0, 0.0], terminated, truncated, [{}, {}]

        def close(self):
            self.closed = True

    env = ReusingDuel()
    monkeypatch.setattr(collect_teacher, "make_teacher_duel", lambda **_: env)
    dataset = collect_teacher.collect_teacher_dataset(HeadingTeacher(), slot=0, steps=3)
    arrays = dataset.arrays
    assert env.closed
    assert dataset.metadata["player_seeds"] == [None, None]
    np.testing.assert_array_equal(arrays["obs"][:, 0, 0, 0], [0, 1, 2])
    np.testing.assert_array_equal(arrays["measurements"][:, 0], [0.0, 1.0, 2.0])
    np.testing.assert_array_equal(arrays["actions"], [(*NO_OP[:-1], 0)] * 3)
    np.testing.assert_array_equal(arrays["episode_id"], [0, 0, 1])
    np.testing.assert_array_equal(arrays["step"], [0, 1, 0])
    np.testing.assert_array_equal(arrays["terminated"], [True, False, False])
    np.testing.assert_array_equal(arrays["truncated"], [False, True, False])
    np.testing.assert_array_equal(arrays["episode_end"], [False, True, False])


@pytest.mark.skipif(
    os.environ.get("VIZDOOM_TEST_MULTIPLAYER") != "1",
    reason="requires loopback-only network namespace for the ViZDoom UDP host",
)
@pytest.mark.parametrize("slot", (0, 1))
def test_real_duel_dataset_round_trip(slot, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    executed = []
    engine_seeds = {}
    initialize = VizdoomEnvMultiplayer._game_init

    def record_engine_seed(player, **kwargs):
        initialize(player, **kwargs)
        engine_seeds[player.player_id] = player.game.get_seed()

    monkeypatch.setattr(VizdoomEnvMultiplayer, "_game_init", record_engine_seed)

    def observe_actions(**options):
        env = make_teacher_duel(**options)
        original_step = env.step

        def step(actions):
            executed.append(tuple(actions))
            return original_step(actions)

        monkeypatch.setattr(env, "step", step)
        return env

    monkeypatch.setattr(collect_teacher, "make_teacher_duel", observe_actions)
    teacher_inputs = []
    reset_steps = []
    opponent_reset_steps = []
    opponent_action = (1, *NO_OP[1:])

    class AuditedTeacher(HeadingTeacher):
        def reset(self):
            reset_steps.append(len(executed))

        def act(self, observation, player_info, teacher_slot):
            assert teacher_slot == slot
            assert [info["PLAYER_NUMBER"] for info in player_info] == [0, 1]
            assert all("POSITION_X" in info and "ANGLE" in info for info in player_info)
            assert observation.keys() == {"obs", "measurements"}
            teacher_inputs.append({key: array.copy() for key, array in observation.items()})
            return super().act(observation, player_info, teacher_slot)

    class MovingOpponent:
        def reset(self):
            opponent_reset_steps.append(len(executed))

        def __call__(self, observation):
            assert observation.keys() == {"obs", "measurements"}
            return opponent_action

    dataset = collect_teacher.collect_teacher_dataset(
        AuditedTeacher(), slot=slot, steps=16, opponent=MovingOpponent(), timelimit=0.02, game_seed=42
    )
    path = tmp_path / "demonstrations.npz"
    dataset.save(path)
    reloaded = DuelDataset.load(path)
    assert reloaded.metadata == dataset.metadata
    assert reloaded.metadata["player_seeds"] == [engine_seeds[0], engine_seeds[1]] == [42, 43]
    assert reloaded.metadata["frame_skip"] == 4
    with np.load(path, allow_pickle=False) as archive:
        assert set(archive.files) == ARRAY_NAMES | {"metadata"}

    arrays = reloaded.arrays
    for name, array in dataset.arrays.items():
        np.testing.assert_array_equal(arrays[name], array, strict=True)
    for key in ("obs", "measurements"):
        np.testing.assert_array_equal(arrays[key], [sample[key] for sample in teacher_inputs])
    assert all(actions[1 - slot] == opponent_action for actions in executed)
    np.testing.assert_array_equal(arrays["actions"], [actions[slot] for actions in executed])
    np.testing.assert_array_equal(arrays["slot"], [slot] * 16)
    np.testing.assert_array_equal(arrays["episode_id"], [0] * 11 + [1] * 5)
    np.testing.assert_array_equal(arrays["step"], [*range(11), *range(5)])
    np.testing.assert_array_equal(np.flatnonzero(arrays["episode_end"]), [10])
    np.testing.assert_array_equal(arrays["terminated"], arrays["episode_end"])
    assert not arrays["truncated"].any()
    assert reset_steps == opponent_reset_steps == [0, 11]
    print(f"slot {slot}: {len(teacher_inputs)} decisions, episode end at row 10, {path.stat().st_size} bytes")

"""Training-only Teacher contract and opt-in multiplayer smoke test."""

import os
from types import SimpleNamespace

import pytest

np = pytest.importorskip("numpy")
pytest.importorskip("sample_factory")
import vizdoom
from sample_factory.utils.attr_dict import AttrDict
from sf_examples.vizdoom.doom.doom_params import default_doom_cfg
from sf_examples.vizdoom.doom.doom_utils import make_doom_env

from vizdoom_training.sf_adapter import ACTION_SIZES, policy_observation, requirements
from vizdoom_training.teacher import HeadingTeacher, NO_OP, run_teacher_demo


def test_heading_uses_privileged_info_of_selected_slot():
    teacher = HeadingTeacher()
    info = [{"ANGLE": 90.0}, {"ANGLE": 270.0}]
    assert teacher.act({}, info, 0) == (*NO_OP[:-1], 0)
    assert teacher.act({}, info, 1) == (*NO_OP[:-1], 20)
    assert teacher.act({}, [{"ANGLE": 180.0}, {}], 0) == NO_OP


def test_invalid_teacher_action_is_rejected_before_engine_step():
    env = SimpleNamespace(reset=lambda: ([{}, {}], [{}, {}]), info=lambda: [{}, {}])
    teacher = SimpleNamespace(reset=lambda: None, act=lambda *_: (True, 0, 0, 0, 0, 0, 10))
    with pytest.raises(ValueError, match="seven integer SF actions"):
        run_teacher_demo(env, teacher, slot=0, steps=1)


@pytest.mark.skipif(
    os.environ.get("VIZDOOM_TEST_MULTIPLAYER") != "1",
    reason="requires loopback-only network namespace for the ViZDoom UDP host",
)
@pytest.mark.parametrize("slot", (0, 1))
def test_replacement_teacher_in_real_duel(slot, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    cfg = default_doom_cfg(env="doom_duel")
    cfg.timelimit = 0.02  # 42 tics, so this test crosses an automatic episode reset.
    env = make_doom_env("doom_duel", cfg, AttrDict(worker_index=0, vector_index=0))
    players = {}
    make_player = env.make_env_func

    def record_game(player_id):
        player = make_player(player_id)
        players[player_id] = player.unwrapped
        return player

    # Capture the engines from SF's unmodified per-player factory for independent assertions.
    monkeypatch.setattr(env, "make_env_func", record_game)
    measurement_keys = {
        field["name"]: "SELECTED_WEAPON_AMMO" if field["name"] == "ammo" else field["name"].upper()
        for field in requirements()["required_io"]["observation"]["measurements"]
    }

    class CheckingTeacher:
        def __init__(self):
            self.tics = []
            self.starts = []
            self.previous_angles = None
            self.heading_changed = False

        def reset(self):
            self.starts.append(len(self.tics))
            self.previous_angles = None

        def act(self, observation, player_info, teacher_slot):
            assert teacher_slot == slot
            assert [info["PLAYER_NUMBER"] for info in player_info] == [0, 1]
            games = [players[i].game for i in range(2)]
            states = [game.get_state() for game in games]
            assert states[0].tic == states[1].tic
            tic = states[slot].tic
            assert tic == (1 if self.previous_angles is None else self.tics[-1] + 4)
            self.tics.append(tic)

            angles = []
            for player, (state, info) in enumerate(zip(states, player_info, strict=True)):
                for name in ("PLAYER_NUMBER", "POSITION_X", "POSITION_Y", "ANGLE"):
                    assert info[name] == games[player].get_game_variable(getattr(vizdoom.GameVariable, name))
                assert state.depth_buffer is None and state.labels_buffer is None
                assert state.labels is None and state.objects is None and state.sectors is None
                angles.append(info["ANGLE"])

            if self.previous_angles is not None:
                # Match routing against each engine's action instead of the resulting heading.
                for player, game in enumerate(games):
                    turn_index = game.get_available_buttons().index(vizdoom.Button.TURN_LEFT_RIGHT_DELTA)
                    assert game.get_last_action()[turn_index] == (12.5 if player == slot else 0.0)
                self.heading_changed |= angles[slot] != self.previous_angles[slot]
            self.previous_angles = angles

            # Recreate the original Student observation from the same engine tic and slot.
            measurements = {key: player_info[slot][name] for key, name in measurement_keys.items()}
            expected = policy_observation(states[slot].screen_buffer.tobytes(), measurements)
            assert set(observation) == {"obs", "measurements"}
            assert env.observation_space.contains(observation)
            for key in expected:
                np.testing.assert_array_equal(observation[key], expected[key])

            return (*NO_OP[:-1], 20)

    teacher = CheckingTeacher()
    try:
        assert tuple(component.n for component in env.action_space.spaces) == ACTION_SIZES
        assert env.skip_frames == 4
        assert run_teacher_demo(env, teacher, slot=slot, steps=16) == 1
    finally:
        env.close()

    assert teacher.starts == [0, 11]
    assert len(teacher.tics) == 16
    assert teacher.heading_changed
    print(f"Teacher slot {slot}: tics={teacher.tics}, reset decisions={teacher.starts}")

"""Exercise fixed-condition evaluation, report inputs, and episode boundaries."""

import json
import os
from pathlib import Path
import sys

import pytest

np = pytest.importorskip("numpy")
pytest.importorskip("sample_factory")
from sf_examples.vizdoom.doom.multiplayer.doom_multiagent import VizdoomEnvMultiplayer

from vizdoom_training.evaluate_duel import _checkpoint_path, build_parser, main, play_episodes
from vizdoom_training.sf_adapter import ACTION_SIZES
from vizdoom_training.teacher import NO_OP


def test_checkpoint_selection_for_bc_and_sf(tmp_path):
    bc = tmp_path / "bc"
    bc.mkdir()
    bc_checkpoint = bc / "checkpoint.pth"
    bc_checkpoint.touch()
    assert _checkpoint_path(bc, None) == bc_checkpoint

    sf = tmp_path / "rl"
    policy = sf / "checkpoint_p0"
    policy.mkdir(parents=True)
    early = policy / "checkpoint_000000001_128.pth"
    latest = policy / "checkpoint_000000002_256.pth"
    for path in (early, latest, policy / "checkpoint_temp"):
        path.touch()
    assert _checkpoint_path(sf, None) == latest
    assert _checkpoint_path(sf, early) == early
    with pytest.raises(ValueError, match="no BC or Sample Factory"):
        _checkpoint_path(tmp_path, None)


def test_episode_accounting_and_seeded_opponent_use_the_requested_slot():
    class Duel:
        def __init__(self):
            self.reset_calls = 0
            self.actions = []

        def reset(self):
            self.reset_calls += 1
            return [{"slot": 0}, {"slot": 1}], [{}, {}]

        def step(self, actions):
            self.actions.append(actions)
            decision = len(self.actions)
            ended = decision in (2, 5)
            terminated = [ended, decision == 2]
            truncated = [False, decision == 5]
            info = [
                {"FRAGCOUNT": 2, "DEATHCOUNT": 1, "reset_info": {"FRAGCOUNT": 0}},
                {"FRAGCOUNT": 1},
            ]
            return [{"slot": 0}, {"slot": 1}], [0.5, -0.25], terminated, truncated, info

    class Policy:
        def __init__(self):
            self.reset_calls = 0

        def reset(self):
            self.reset_calls += 1

        def __call__(self, observation):
            assert observation["slot"] == 1
            return NO_OP

    env, policy = Duel(), Policy()
    results = play_episodes(
        env, policy, slot=1, opponent="random", opponent_seed=7, episodes=3, max_decisions=2
    )
    assert env.reset_calls == 2  # initial reset, then one reset after the decision cap
    assert policy.reset_calls == 3
    assert [result["end_reason"] for result in results] == ["episode_end", "decision_limit", "episode_end"]
    assert [result["decisions"] for result in results] == [2, 2, 1]
    assert [result["opponent_seed"] for result in results] == [7, 8, 9]
    assert all(actions[1] == NO_OP for actions in env.actions)
    expected = [
        action for seed, length in ((7, 2), (8, 2), (9, 1))
        for action in np.random.default_rng(seed).integers(0, ACTION_SIZES, size=(length, 7))
    ]
    np.testing.assert_array_equal([actions[0] for actions in env.actions], expected)
    assert results[0]["players"][0]["reward"] == 1.0
    assert results[0]["players"][0]["frags"] == 2
    assert results[0]["players"][0]["deaths"] == 1
    assert results[0]["players"][1]["reward"] == -0.5
    assert results[0]["players"][1]["deaths"] is None
    assert results[2]["players"][1]["truncated"]


def test_cli_default_max_decisions_covers_competition_and_standard_matches():
    args = build_parser().parse_args(["--model-dir", "model", "--output", "out.json"])
    assert args.max_decisions == 2100


def test_cli_refuses_to_replace_an_existing_report(tmp_path, monkeypatch):
    output = tmp_path / "report.json"
    output.write_text("existing")
    monkeypatch.setattr(sys, "argv", [
        "evaluate_duel", "--model-dir", str(tmp_path), "--output", str(output),
    ])
    with pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 2
    assert output.read_text() == "existing"


@pytest.mark.parametrize("game_seed", ("-1", "4294967295"))
def test_cli_rejects_game_seeds_that_cannot_fit_both_slots(game_seed, tmp_path, monkeypatch, capsys):
    output = tmp_path / "report.json"
    monkeypatch.setattr(sys, "argv", [
        "evaluate_duel", "--model-dir", str(tmp_path), "--output", str(output), "--game-seed", game_seed,
    ])
    with pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 2
    assert "--game-seed must be between 0 and 4294967294" in capsys.readouterr().err
    assert not output.exists()


@pytest.mark.skipif(
    os.environ.get("VIZDOOM_TEST_MULTIPLAYER") != "1",
    reason="requires loopback-only network namespace for the ViZDoom UDP host",
)
def test_evaluation_reports_initial_seeds_from_real_engines(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    from make_sf_fixture import make_fixture

    model = tmp_path / "model"
    make_fixture(model)
    seeds_before_init = {}
    seeds_after_init = {}
    initialize = VizdoomEnvMultiplayer._game_init

    def record_engine_seeds(player, **kwargs):
        seeds_before_init[player.player_id] = player.game.get_seed()
        initialize(player, **kwargs)
        seeds_after_init[player.player_id] = player.game.get_seed()

    monkeypatch.setattr(VizdoomEnvMultiplayer, "_game_init", record_engine_seeds)

    for game_seed, opponent_seed, expected in (
        (None, 42, [0, 1]),
        (100, 42, [100, 101]),
        (100, 7, [100, 101]),
        (4294967294, 7, [4294967294, 4294967295]),
    ):
        seeds_before_init.clear()
        seeds_after_init.clear()
        output = tmp_path / f"game-{game_seed}-opponent-{opponent_seed}.json"
        args = [
            "evaluate_duel", "--model-dir", str(model), "--output", str(output),
            "--opponent-seed", str(opponent_seed), "--episodes", "2", "--timelimit", "0.02",
            "--max-decisions", "2",
        ]
        if game_seed is not None:
            args += ["--game-seed", str(game_seed)]
        monkeypatch.setattr(sys, "argv", args)
        main()

        report = json.loads(output.read_text())
        before = [seeds_before_init[slot] for slot in (0, 1)]
        after = [seeds_after_init[slot] for slot in (0, 1)]
        episode_seeds = [episode["opponent_seed"] for episode in report["episodes"]]
        assert before == after == report["player_seeds"] == expected
        assert episode_seeds == [opponent_seed, opponent_seed + 1]
        print(f"game seed {game_seed}, before init {before}, after init {after}, "
              f"JSON {report['player_seeds']}, opponent seeds {episode_seeds}")

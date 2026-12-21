"""行動収集の順序・tic単位の継続制御・異常時の停止を検証する。"""

from dataclasses import replace
from pathlib import Path
import threading
import time

import pytest

from vizdoom_battle.engine_workers import EngineFrame, configure_game, engine_action, engine_buttons
from vizdoom_battle.game_io import ActionResult, SafeAction
from vizdoom_battle.match_controller import MatchController
from vizdoom_battle.profiles import AI_VS_AI, GameProfile
from test_match_integration import match_profile
from test_protocol import observation


class Session:
    def __init__(self, match, profile, slot, collected, barrier, delay=0., failure=None):
        self.match_id, self.profile, self.slot = match.match_id, profile, slot
        self.collected, self.barrier, self.delay, self.failure = collected, barrier, delay, failure
        self.closed, self.ended = False, None
        self.seen = []

    def initialize(self):
        pass

    def reset(self):
        pass

    def exchange(self, obs):
        self.seen.append(obs.tic)
        self.barrier.wait(timeout=1)
        time.sleep(self.delay)
        if self.failure:
            raise self.failure
        self.collected.append((obs.tic, self.slot))
        return ActionResult(SafeAction((0,) * 7, float(self.slot), self.slot + 1), True)

    def finish(self, reason):
        self.ended = reason

    def close(self):
        self.closed = True


class Engines:
    def __init__(self, profile, collected, fault=None):
        self.profile, self.collected, self.fault = profile, collected, fault
        self.seed = 42
        self.tic, self.calls, self.cleanup = 1, [], {}
        self.closed = False

    def frames(self, update=True):
        finished = self.tic >= 1 + self.profile.rules.episode_timeout
        return tuple(EngineFrame(self.tic, finished, finished, False, slot, 1 - slot,
                                 observation(self.profile.io_for(slot), self.tic) if update and not finished else None)
                     for slot in (0, 1))

    def start(self):
        return self.frames()

    def advance(self, actions, update_state):
        expected_decision = 1 + ((self.tic - 1) // self.profile.decision_interval) * self.profile.decision_interval
        assert {(tic, slot) for tic, slot in self.collected if tic == expected_decision} == {
            (expected_decision, 0), (expected_decision, 1)}
        if isinstance(self.fault, Exception):
            raise self.fault
        self.calls.append((actions, update_state))
        self.tic += 1
        frames = self.frames(update_state)
        if self.fault == "tic":
            return frames[0], replace(frames[1], tic=frames[1].tic + 1)
        if self.fault == "end":
            return frames[0], replace(frames[1], finished=not frames[1].finished)
        if self.fault == "stale":
            return tuple(replace(f, observation=None) for f in frames)
        return frames

    def close(self):
        self.closed = True
        self.cleanup = {"workers_alive": []}


def setup(*, interval=4, delays=(0., 0.), agent_failure=None, worker_fault=None):
    match, profile = match_profile(ticks=10, interval=interval)
    collected, barrier = [], threading.Barrier(2)
    sessions = tuple(Session(match, profile, slot, collected, barrier, delays[slot],
                             agent_failure if slot == 1 else None) for slot in (0, 1))
    engines = Engines(profile, collected, worker_fault)
    return MatchController(match, profile, sessions, engines), sessions, engines


@pytest.mark.parametrize("delays", [(0., .01), (.01, 0.)])
@pytest.mark.parametrize("interval", [1, 4])
def test_parallel_collection_and_hold(delays, interval):
    controller, sessions, engines = setup(interval=interval, delays=delays)
    result = controller.run()
    assert result.completed
    assert result.game_tics == 10
    assert result.decisions == (10 + interval - 1) // interval
    assert sessions[0].seen == sessions[1].seen == list(range(1, 11, interval))
    assert len(engines.calls) == 10
    assert all([a.weapon for a in actions] == [1, 2] for actions, _ in engines.calls)
    assert [update for _, update in engines.calls] == [
        (i % interval == 0 or i == 10) for i in range(1, 11)]
    assert all(s.closed and s.ended == "time_limit" for s in sessions)
    assert engines.closed
    assert result.winner_slot == 1
    assert result.stats[0]["deaths"] == 1
    assert result.to_payload()["seed"] == 42
    with pytest.raises(RuntimeError, match="single-use"):
        controller.run()


@pytest.mark.parametrize("error,reason", [(TimeoutError(), "agent_timeout"), (EOFError(), "agent_error")])
def test_no_advance_if_agent_failed(error, reason):
    controller, sessions, engines = setup(agent_failure=error)
    result = controller.run()
    assert not result.completed and result.reason == reason
    assert result.failure["slot"] == 1
    assert engines.calls == []
    assert all(s.closed for s in sessions) and engines.closed
    assert result.winner_slot is None


@pytest.mark.parametrize("fault", [TimeoutError(), RuntimeError(), "tic", "end", "stale"])
def test_worker_fault_stops_and_cleans(fault):
    controller, sessions, engines = setup(interval=1, worker_fault=fault)
    result = controller.run()
    assert not result.completed
    assert result.reason == ("worker_timeout" if isinstance(fault, TimeoutError) else "worker_error")
    assert all(s.closed for s in sessions) and engines.closed


def test_invalid_action_noop_is_held():
    controller, sessions, engines = setup()
    original = sessions[1].exchange
    def invalid(obs):
        original(obs)
        return ActionResult(SafeAction((0,) * 7, 0., 0), False, "invalid action schema")
    sessions[1].exchange = invalid
    result = controller.run()
    assert result.completed and result.invalid_actions == [0, 3]
    assert all(actions[1] == SafeAction((0,) * 7, 0., 0) for actions, _ in engines.calls)


class RecordingGame:
    def __init__(self):
        self.calls = {}
    def __getattr__(self, method):
        def record(*args):
            self.calls.setdefault(method, []).append(args)
        return record


def test_profile_applied_after_cfg():
    data = AI_VS_AI.model_dump(mode="json")
    data["rules"].update(frag_limit=5, episode_timeout=100, force_respawn=False, respawn_delay_tics=35,
                          spawn_farthest=False, respawn_protect=False, autoaim=True,
                          crouch=True, jump=True, freelook=True, level_exit=True)
    data["players"][1]["rendering"].update(hud=False, crosshair=False, weapon=False, decals=True, particles=True,
                                             image={"width": 640, "height": 480, "format": "RGB8_CHW"})
    profile = GameProfile.model_validate(data)
    game = RecordingGame()
    configure_game(game, profile, 0, Path("/assets"), 42, 12345)
    assert game.calls["set_episode_timeout"] == [(100,)]
    assert game.calls["set_ticrate"] == [(35,)]
    assert game.calls["set_seed"] == [(42,)]
    assert game.calls["set_episode_start_time"] == [(0,)]
    assert game.calls["set_doom_scenario_path"] == [("/assets/ssl2.wad",)]
    args = game.calls["add_game_args"][0][0]
    for option in ("-host 2", "-port 12345", "+fraglimit 5", "+viz_respawn_delay 1",
                   "+sv_forcerespawn 0", "+sv_spawnfarthest 0", "+sv_respawnprotect 0",
                   "+sv_noautoaim 0", "+sv_nocrouch 0", "+sv_nojump 0", "+sv_nofreelook 0", "+sv_noexit 0"):
        assert option in args
    game = RecordingGame()
    configure_game(game, profile, 1, Path("/assets"), 42, 12345)
    assert game.calls["add_game_args"][0] == ("-join 127.0.0.1:12345",)
    assert game.calls["set_render_hud"] == [(False,)]
    assert game.calls["set_render_decals"] == [(True,)]
    assert "RES_640X480" in str(game.calls["set_screen_resolution"][0][0])
    for name in ("depth_buffer", "labels_buffer", "automap_buffer", "objects_info", "sectors_info"):
        assert game.calls[f"set_{name}_enabled"] == [(False,)]


def test_action_mapping_uses_profile_order():
    profile_data = AI_VS_AI.model_dump(mode="json")
    profile_data["action"]["buttons"] = ["attack", "use"]
    profile_data["action"]["exclusive_groups"] = []
    profile = GameProfile.model_validate(profile_data)
    names = [b.name for b in engine_buttons(profile)]
    assert names == ["ATTACK", "USE", "TURN_LEFT_RIGHT_DELTA", *[f"SELECT_WEAPON{i}" for i in range(1, 8)]]
    assert engine_action(SafeAction((1, 0), -15., 3)) == [1, 0, -15., 0, 0, 1, 0, 0, 0, 0]


def test_reject_unrepresentable_respawn_delay():
    data = AI_VS_AI.model_dump(mode="json")
    data["rules"]["respawn_delay_tics"] = 1
    with pytest.raises(ValueError, match="whole seconds"):
        configure_game(RecordingGame(), GameProfile.model_validate(data), 0, Path("/assets"), 42, 12345)


def test_controller_rejects_seed_and_session_mismatch():
    controller, sessions, engines = setup()
    engines.seed = 99
    with pytest.raises(ValueError, match="Engine configuration"):
        MatchController(controller.match, controller.profile, sessions, engines)
    engines.seed = 42
    sessions[1].slot = 0
    with pytest.raises(ValueError, match="sessions"):
        MatchController(controller.match, controller.profile, sessions, engines)


def test_cleanup_failure_is_not_success():
    controller, sessions, engines = setup()
    def fail_cleanup():
        engines.closed = True
        raise OSError("test cleanup failure")
    engines.close = fail_cleanup
    result = controller.run()
    assert not result.completed
    assert result.reason == "cleanup_error"
    assert result.winner_slot is None
    assert all(session.closed for session in sessions)


def test_terminal_notice_does_not_add_game_tic():
    controller, sessions, engines = setup(interval=1)
    def finish_without_advance(actions, update_state):
        return tuple(replace(frame, finished=True, timeout=False, observation=None) for frame in engines.frames())
    engines.advance = finish_without_advance
    result = controller.run()
    assert result.completed and result.reason == "episode_end"
    assert result.game_tics == 0 and result.end_tic == result.start_tic



def test_failure_mid_interval_labels_last_fresh_stats():
    controller, sessions, engines = setup()
    advance = engines.advance
    def fail_after_two_tics(actions, update_state):
        if len(engines.calls) == 2:
            raise TimeoutError()
        return advance(actions, update_state)
    engines.advance = fail_after_two_tics
    result = controller.run()
    assert result.reason == "worker_timeout"
    assert result.game_tics == 2 and result.end_tic == 3
    assert result.stats_tic == 1


def test_invalid_initial_frames_do_not_become_stats():
    controller, sessions, engines = setup()
    initial = engines.frames()
    engines.start = lambda: (initial[0], replace(initial[1], tic=2))
    result = controller.run()
    assert not result.completed
    assert result.failure["code"] == "engine_tics_diverged"
    assert result.start_tic is None and result.stats_tic is None and result.stats == []

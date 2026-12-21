"""実ViZDoomと独立RandomAgentの統合。loopback専用containerで実行。"""

import json
import hashlib
import multiprocessing as mp
import os
from pathlib import Path
import shutil
import struct
import time
import pytest

from vizdoom_battle.local_match import run_local_match
from vizdoom_battle.match_config import MatchConfig
from vizdoom_battle.profiles import AI_VS_AI, GameProfile, ProfileRegistry
from vizdoom_battle.agent_runner import RandomAgent
from vizdoom_battle.game_io import SafeAction


def match_profile(*, ticks=70, interval=1):
    data = AI_VS_AI.model_dump(mode="json")
    data.update(id="test-duel", decision_interval=interval)
    data["rules"]["episode_timeout"] = ticks
    profile = GameProfile.model_validate(data)
    match = MatchConfig.model_validate({
        "match_id": "integration", "game_profile": {"id": profile.id, "version": profile.version},
        "seed": 42, "participants": [{"slot": i, "id": f"random-{i}", "kind": "ai", "image": "reference/random:1"}
                                     for i in (0, 1)],
        "sandbox_policy": {"id": "reference-only", "version": "1.0.0"}})
    return match, profile


@pytest.fixture
def assets():
    path = os.environ.get("VIZDOOM_SSL2_CONFIG")
    if not path:
        pytest.skip("set VIZDOOM_SSL2_CONFIG in loopback-only namespace")
    return Path(path).parent


@pytest.mark.parametrize("interval,mixed", [(1, False), (4, False), (1, True)])
def test_random_full_match(assets, interval, mixed):
    match, profile = match_profile(interval=interval)
    if mixed:
        data = profile.model_dump(mode="json")
        data["players"][1]["rendering"]["image"] = {"width": 640, "height": 480, "format": "RGB8_CHW"}
        profile = GameProfile.model_validate(data)
    result = run_local_match(match, assets, registry=ProfileRegistry((profile,)))
    print(json.dumps(result))
    assert result["completed"], result
    assert result["reason"] == "time_limit"
    assert result["game_tics"] == profile.rules.episode_timeout
    assert result["game_tics"] == result["end_tic"] - result["start_tic"]
    assert result["decisions"] == (result["game_tics"] + interval - 1) // interval
    assert result["invalid_actions"] == [0, 0]
    assert len(result["stats"]) == 2
    assert result["cleanup"]["workers_alive"] == []
    assert result["cleanup"]["engines_alive"] == {}
    assert result["cleanup"]["owned_ipc_remaining"] == []
    assert result["cleanup"]["agents_alive"] == []
    assert result["cleanup"]["agent_exitcodes"] == [0, 0]


class CombatAgent(RandomAgent):
    """公開I/Oだけで射撃する。座標・敵位置・照準補助は受け取らない。"""
    def __init__(self, seed, reports):
        super().__init__(seed)
        self.reports = reports
        self.samples = 0
        self.dead_seen = False
        self.respawns = 0
        self.last_dead = None
        self.min_ammo = 100000
        self.damaged = False

    def act(self, obs):
        values = dict(obs.measurements)
        dead = values["dead"]
        self.dead_seen |= dead
        if self.last_dead and not dead:
            self.respawns += 1
        self.last_dead = dead
        self.min_ammo = min(self.min_ammo, values["ammo"])
        self.damaged |= values["health"] < 100
        self.samples += 1
        return SafeAction((0, 0, 0, 0, 1, 0, 0), 0., 0)

    def close(self):
        self.reports.put({"samples": self.samples, "dead_seen": self.dead_seen, "damaged": self.damaged,
                          "respawns": self.respawns, "min_ammo": self.min_ammo})


class CombatFactory:
    def __init__(self, reports):
        self.reports = reports
    def __call__(self, seed):
        return CombatAgent(seed, self.reports)


def combat_assets(source, destination):
    """取得済みWADのspawnだけを向かい合う2地点へ変更。派生素材は一時領域のみ。"""
    destination.mkdir()
    shutil.copyfile(source / "ssl2.cfg", destination / "ssl2.cfg")
    original = (source / "ssl2.wad").read_bytes()
    magic, count, directory = struct.unpack_from('<4sII', original)
    lumps = []
    for index in range(count):
        offset, size, name = struct.unpack_from('<II8s', original, directory + 16 * index)
        data = original[offset:offset + size]
        if name.rstrip(b'\0') == b'THINGS':
            things = [struct.unpack_from('<hhhhh', data, i) for i in range(0, size, 10)]
            things = [t for t in things if t[3] not in (1, 11)]
            things += [(-1248, -608, 45, 1, 7), (-1248, -608, 45, 11, 7), (-1200, -560, 225, 11, 7)]
            data = b''.join(struct.pack('<hhhhh', *t) for t in things)
        lumps.append((name, data))
    payload, entries = bytearray(), []
    for name, data in lumps:
        entries.append(struct.pack('<II8s', 12 + len(payload), len(data), name))
        payload.extend(data)
    wad = struct.pack('<4sII', magic, count, 12 + len(payload)) + payload + b''.join(entries)
    (destination / "ssl2.wad").write_bytes(wad)
    return hashlib.sha256(wad).hexdigest()


@pytest.mark.parametrize("frag_limit", [0, 2])
def test_attack_death_respawn(assets, tmp_path, frag_limit):
    match, profile = match_profile(ticks=1050)
    directory = tmp_path / "combat"
    digest = combat_assets(assets, directory)
    data = profile.model_dump(mode="json")
    data.update(id="test-combat")
    data["scenario"]["wad_sha256"] = digest
    data["rules"]["respawn_protect"] = False
    data["rules"]["frag_limit"] = frag_limit
    profile = GameProfile.model_validate(data)
    match_data = match.model_dump(mode="json")
    match_data["game_profile"]["id"] = profile.id
    match = MatchConfig.model_validate(match_data)
    reports = mp.get_context("spawn").Queue()
    try:
        result = run_local_match(match, directory, registry=ProfileRegistry((profile,)),
                                 agent_factory=CombatFactory(reports))
        print("combat-engine", json.dumps(result))
        assert result["completed"], result
        assert result["reason"] == ("frag_limit" if frag_limit else "time_limit")
        samples = [reports.get(timeout=3) for _ in range(2)]
        print("combat-result", json.dumps({"result": result, "observations": samples}))
        assert sum(s["frags"] for s in result["stats"]) > 0
        assert sum(s["deaths"] for s in result["stats"]) > 0
        assert any(s["dead_seen"] and s["respawns"] > 0 for s in samples)
        assert any(s["damaged"] and s["min_ammo"] < 50 for s in samples)
        assert result["cleanup"]["agent_exitcodes"] == [0, 0]
    finally:
        reports.close()
        reports.join_thread()


class TimeoutAgent(RandomAgent):
    def act(self, obs):
        if self.random_seed == 43:
            import time
            time.sleep(60)
        return super().act(obs)

    def __init__(self, seed):
        super().__init__(seed)
        self.random_seed = seed


class ExitAgent(RandomAgent):
    def __init__(self, seed):
        super().__init__(seed)
        self.seed = seed

    def act(self, obs):
        if self.seed == 43:
            os._exit(23)
        return super().act(obs)


class InvalidAgent(RandomAgent):
    def act(self, obs):
        return SafeAction((1,) * 7, 999., 99)


@pytest.mark.parametrize("factory,reason", [(TimeoutAgent, "agent_timeout"), (ExitAgent, "agent_error"),
                                            (InvalidAgent, "time_limit")])
def test_agent_faults(assets, factory, reason):
    import time
    match, profile = match_profile(ticks=12)
    started = time.monotonic()
    result = run_local_match(match, assets, registry=ProfileRegistry((profile,)),
                             agent_factory=factory, agent_timeout=1.)
    print("agent-fault", factory.__name__, json.dumps(result))
    assert result["reason"] == reason, result
    assert result["completed"] == (factory is InvalidAgent)
    if factory is InvalidAgent:
        assert result["invalid_actions"] == [12, 12]
    else:
        assert result["game_tics"] == 0
    assert time.monotonic() - started < 10
    assert result["cleanup"]["workers_alive"] == []
    assert result["cleanup"]["engines_alive"] == {}
    assert result["cleanup"]["owned_ipc_remaining"] == []
    assert result["cleanup"]["agents_alive"] == []


def stalled_initialization(connection, profile, slot, *args):
    from vizdoom_battle.engine_workers import _worker
    import time
    if slot == 1:
        os.setsid()
        time.sleep(60)
    else:
        _worker(connection, profile, slot, *args)


@pytest.mark.parametrize("fault", ["stall", "exit", "init-stall"])
def test_worker_faults(assets, monkeypatch, fault):
    import signal
    import time
    from vizdoom_battle import engine_workers, local_match
    class BrokenWorkers(engine_workers.EngineWorkers):
        def advance(self, actions, update_state):
            if fault == "stall":
                os.kill(self.processes[1].pid, signal.SIGSTOP)
            else:
                self.processes[1].kill()
                self.processes[1].join(1)
            return super().advance(actions, update_state)
    if fault == "init-stall":
        monkeypatch.setattr(engine_workers, "_worker", stalled_initialization)
    else:
        monkeypatch.setattr(local_match, "EngineWorkers", BrokenWorkers)
    match, profile = match_profile(ticks=70)
    started = time.monotonic()
    result = run_local_match(match, assets, registry=ProfileRegistry((profile,)), worker_timeout=2.)
    print("worker-fault", fault, json.dumps(result))
    assert not result["completed"] and result["reason"] in ("worker_error", "worker_timeout")
    assert time.monotonic() - started < 12
    assert result["cleanup"]["workers_alive"] == []
    assert result["cleanup"]["engines_alive"] == {}
    assert result["cleanup"]["owned_ipc_remaining"] == []
    assert result["cleanup"]["agents_alive"] == []


def test_mouse_right_delta_matches_engine_turn_right(assets, monkeypatch, tmp_path):
    """Compare to the real binary turn button, not a guessed delta convention."""
    import vizdoom as vzd
    from vizdoom_battle.game_io import PublicObservation
    from vizdoom_battle.profiles import HUMAN_VS_AI
    from vizdoom_battle.web_human_agent import WebHumanAgent

    monkeypatch.chdir(tmp_path)
    game = vzd.DoomGame()
    try:
        game.load_config(str(Path(vzd.scenarios_path) / 'basic.cfg'))
        game.set_window_visible(False)
        game.set_available_buttons([vzd.Button.TURN_LEFT_RIGHT_DELTA, vzd.Button.TURN_RIGHT])
        game.set_available_game_variables([vzd.GameVariable.ANGLE])
        game.init()
        before = game.get_game_variable(vzd.GameVariable.ANGLE)
        state = WebHumanAgent(None, lambda: None)
        state.reset(HUMAN_VS_AI.io_for(1))
        state._apply_input(json.dumps({
            "seq": 1, "sent_ns": time.monotonic_ns(), "active": True,
            "keys": [], "attack": False, "dx": 100 / 3, "weapon": 0,
        }).encode())
        action = state.act(PublicObservation(0, b'', ()))
        game.make_action([action.turn_delta, 0], 10)
        delta_angle = game.get_game_variable(vzd.GameVariable.ANGLE)
        game.make_action([0, 1], 10)
        right_angle = game.get_game_variable(vzd.GameVariable.ANGLE)
        signed = lambda a, b: (b - a + 180) % 360 - 180
        assert -51 < signed(before, delta_angle) < -49
        assert signed(delta_angle, right_angle) < 0
    finally:
        game.close()

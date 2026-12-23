"""実ViZDoomと独立RandomAgentの統合。loopback専用containerで実行。"""

import json
import hashlib
import math
import multiprocessing as mp
import os
from pathlib import Path
import shutil
import struct
import time
import pytest

from vizdoom_battle.local_match import run_local_match
from vizdoom_battle.match_config import MatchConfig
from vizdoom_battle.profiles import AI_VS_AI, COMPETITION_AI_VS_AI, GameProfile, ProfileRegistry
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


def combat_assets(source, destination, starts=((-1248, -608, 45), (-1200, -560, 225))):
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
            things.append((*starts[0], 1, 7))
            things.extend((*start, 11, 7) for start in starts)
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


def test_missing_selected_engine_does_not_fall_back(tmp_path, monkeypatch):
    from vizdoom_battle.engine_workers import EngineWorkers

    monkeypatch.setenv("BATTLE_VIZDOOM_PATH", str(tmp_path / "missing-vizdoom"))
    with pytest.raises(ValueError, match="BATTLE_VIZDOOM_PATH"):
        EngineWorkers(COMPETITION_AI_VS_AI, tmp_path, 42)


@pytest.mark.parametrize("copy_stock", [False, True])
def test_explicit_stock_engine_is_rejected(tmp_path, monkeypatch, copy_stock):
    from vizdoom_battle.engine_workers import EngineWorkers, vzd

    engine = Path(vzd.exe_path)
    if copy_stock:
        engine = Path(shutil.copy2(engine, tmp_path / "renamed-vizdoom"))
    monkeypatch.setenv("BATTLE_VIZDOOM_PATH", str(engine))
    with pytest.raises(ValueError, match="matches the stock ViZDoom executable"):
        EngineWorkers(COMPETITION_AI_VS_AI, tmp_path, 43)


def test_pruned_wheel_checks_stock_fingerprint(tmp_path, monkeypatch):
    from vizdoom_battle.engine_workers import _battle_engine_path, vzd

    stock = tmp_path / "vizdoom"
    monkeypatch.setattr(vzd, "exe_path", str(stock))
    stock_copy = tmp_path / "renamed-vizdoom"
    stock_copy.write_bytes(b"stock")
    stock_copy.chmod(0o755)
    stock.with_name("vizdoom-stock.sha256").write_text(hashlib.sha256(b"stock").hexdigest() + "\n")

    patched = tmp_path / "vizdoom-battle"
    patched.write_bytes(b"patched")
    patched.chmod(0o755)
    monkeypatch.delenv("BATTLE_VIZDOOM_PATH", raising=False)
    assert _battle_engine_path() == patched

    monkeypatch.setenv("BATTLE_VIZDOOM_PATH", str(stock_copy))
    with pytest.raises(ValueError, match="matches the stock ViZDoom executable"):
        _battle_engine_path()


def test_local_match_fails_when_patched_engine_is_missing(tmp_path, monkeypatch):
    from vizdoom_battle.engine_workers import vzd

    monkeypatch.delenv("BATTLE_VIZDOOM_PATH", raising=False)
    monkeypatch.setattr(vzd, "exe_path", str(tmp_path / "vizdoom" / "vizdoom"))
    match, profile = match_profile()
    with pytest.raises(ValueError, match="vizdoom-battle.*BATTLE_VIZDOOM_PATH"):
        run_local_match(match, tmp_path, registry=ProfileRegistry((profile,)))


def observe_engine_worker(connection, profile, slot, *args):
    from vizdoom_battle import engine_workers

    configure = engine_workers.configure_game
    frame = engine_workers._frame

    def without_prediction(game, *config):
        configure(game, *config)
        game.add_game_args("+cl_noprediction 1")

    def sample(game, io, update):
        result = frame(game, io, update)
        values = tuple(game.get_game_variable(getattr(engine_workers.vzd.GameVariable, name))
                       for name in ("POSITION_X", "POSITION_Y", "ANGLE", "HEALTH", "SELECTED_WEAPON"))
        object.__setattr__(result, "diagnostic", values)
        if profile.id == "test-simultaneous-respawn" and result.tic == 17:
            game.send_game_command("kill")
        if profile.id == "test-weapon-respawn" and slot == 0 and result.tic == 65:
            game.send_game_command("kill")
        return result

    engine_workers.configure_game = without_prediction
    engine_workers._frame = sample
    engine_workers._worker(connection, profile, slot, *args)


@pytest.fixture
def patched_workers(assets, monkeypatch):
    from vizdoom_battle import engine_workers

    if os.environ.get("BATTLE_TEST_ENGINE_PATCH") != "1":
        pytest.skip("run match-engine-patch-tests with the patched runtime image")
    monkeypatch.setattr(engine_workers, "_worker", observe_engine_worker)
    return engine_workers.EngineWorkers


@pytest.mark.parametrize("seed", [43, 44])
def test_competition_initial_spawns_are_clear(assets, patched_workers, seed):
    engines = patched_workers(COMPETITION_AI_VS_AI, assets, seed)
    try:
        frames = engines.start()
        assert all(f.tic == 1 and not f.dead and f.diagnostic[3] == 100 for f in frames)
        assert frames[0].diagnostic[:2] != frames[1].diagnostic[:2]
        assert [(f.frags, f.deaths) for f in frames] == [(0, 0), (0, 0)]
    finally:
        engines.close()


def nearby_spawns(assets, destination):
    # The diagonal spot overlaps the slot at (-1248, -608), while the
    # spot 36 units along X does not.
    starts = ((-1248, -608, 45), (-1217, -577, 225), (-1212, -608, 225))
    config = COMPETITION_AI_VS_AI.model_dump(mode="json")
    config["scenario"]["wad_sha256"] = combat_assets(assets, destination, starts)
    return config


def test_initial_spawn_avoids_overlapping_start(assets, patched_workers, tmp_path):
    directory = tmp_path / "nearby-starts"
    profile = GameProfile.model_validate(nearby_spawns(assets, directory))
    engines = patched_workers(profile, directory, 49)
    try:
        frames = engines.start()
        assert all(not f.dead and f.diagnostic[3] == 100 for f in frames)
        assert [f.diagnostic[:2] for f in frames] == [(-1248, -608), (-1212, -608)]
    finally:
        engines.close()


@pytest.mark.parametrize("interval", [1, 4])
def test_competition_rounds_yaw_symmetrically(assets, patched_workers, interval):
    _, profile = match_profile(ticks=2100, interval=interval)
    engines = patched_workers(profile, assets, 42)
    noop = SafeAction((0,) * 7, 0., 0)
    angle_unit = 360 / 65536
    try:
        frames = engines.start()
        # Wait through the initial movement freeze and run each phase on a decision boundary.
        for tick in range(48):
            frames = engines.advance((noop, noop), (tick + 1) % interval == 0)
        for turns, alternate, expected_units in (
            ((1., -1.), False, (-182 * 400, 182 * 400)),
            ((.001, -.001), False, (0, 0)),
            ((angle_unit / 2, -angle_unit / 2), False, (-400, 400)),
            ((1., -1.), True, (0, 0)),
            ((0., 0.), False, (0, 0)),
        ):
            before = tuple(f.diagnostic[2] for f in frames)
            for tick in range(400):
                decision, offset = divmod(tick, interval)
                sign = -1 if alternate and decision % 2 else 1
                actions = tuple(SafeAction((0,) * 7, sign * turn, 0) for turn in turns)
                frames = engines.advance(actions, offset == interval - 1)
            for start, frame, units in zip(before, frames, expected_units, strict=True):
                change = math.remainder(frame.diagnostic[2] - start, 360.)
                assert change == pytest.approx(math.remainder(units * angle_unit, 360.), abs=1e-8)
    finally:
        engines.close()


@pytest.mark.parametrize("interval", [1, 4])
def test_competition_applies_fixed_turns_through_full_match(assets, patched_workers, interval):
    profile = COMPETITION_AI_VS_AI.model_copy(update={"decision_interval": interval})
    series = []
    for _ in range(2):
        engines = patched_workers(profile, assets, 42)
        try:
            frames = engines.start()
            start = frames[0].tic
            angles = []
            for tick in range(profile.rules.episode_timeout):
                decision, offset = divmod(tick, interval)
                turns = (3., -7.) if decision % 2 == 0 else (-11., 5.)
                actions = tuple(SafeAction((0,) * 7, turn, 0) for turn in turns)
                update = offset == interval - 1
                frames = engines.advance(actions, update)
                assert all(f.tic == start + tick + 1 and not f.dead for f in frames)
                if update:
                    current = tuple(f.diagnostic[2] for f in frames)
                    # The engine has a level-start movement freeze. Check each
                    # subsequent decision against the angle increments for that block.
                    if tick + 1 >= 12:
                        for before, after, turn in zip(angles[-1], current, turns, strict=True):
                            change = (after - before + 180) % 360 - 180
                            assert change == pytest.approx(-interval * turn, abs=.0075 * interval), (
                                tick, before, after, turn)
                    angles.append(current)
            assert len(angles) == profile.rules.episode_timeout // interval
            assert all(f.finished and f.timeout for f in frames)
            series.append(angles)
        finally:
            engines.close()
        assert engines.cleanup["engines_alive"] == {}
        assert engines.cleanup["owned_ipc_remaining"] == []
    assert series[0] == series[1]


@pytest.mark.parametrize("interval", [1, 4])
@pytest.mark.parametrize("selection", ["held", "pressed-while-dead", "released-while-dead"])
def test_weapon_selection_at_respawn(assets, patched_workers, interval, selection):
    _, profile = match_profile(ticks=320, interval=interval)
    profile = profile.model_copy(update={"id": "test-weapon-respawn"})
    engines = patched_workers(profile, assets, 42)
    noop = SafeAction((0,) * 7, 0., 0)
    early_weapon = 0 if selection == "pressed-while-dead" else 1
    respawn_weapon = 0 if selection == "released-while-dead" else 1
    samples = {}
    try:
        frames = engines.start()
        for tick in range(profile.rules.episode_timeout):
            offset = tick % interval
            if offset == 0:
                tic = frames[0].tic
                if tic < 101:
                    weapon = early_weapon
                elif tic < 201:
                    weapon = respawn_weapon
                else:
                    weapon = 2 if tic < 261 else 1
                action = SafeAction((0,) * 7, 0., weapon)
            frames = engines.advance((action, noop), offset == interval - 1)
            samples[frames[0].tic] = (frames[0].dead, frames[0].diagnostic[4])
        dead_tics = [tic for tic, (dead, _) in samples.items() if dead]
        assert dead_tics and dead_tics[0] < 101 < dead_tics[-1]
        assert dead_tics == list(range(dead_tics[0], dead_tics[0] + 71))
        assert samples[65] == (False, early_weapon or 2)
        assert samples[dead_tics[-1] + 1] == (False, 2)
        # The respawn tic equips the default Pistol. The next input can
        # initiate a switch, and the selected weapon settles after animation.
        assert samples[200] == (False, respawn_weapon or 2)
        assert samples[260] == (False, 2)
        assert samples[320] == (False, 1)
    finally:
        engines.close()


@pytest.mark.parametrize("overlapping_starts", [False, True])
def test_simultaneous_respawn_prefers_clear_start(assets, patched_workers, tmp_path, overlapping_starts):
    if overlapping_starts:
        # From (-1248, -608), the diagonal start is farther on the engine's
        # distance metric but the two player collision boxes still overlap.
        directory = tmp_path / "close-starts"
        config = nearby_spawns(assets, directory)
        assets = directory
    else:
        config = COMPETITION_AI_VS_AI.model_dump(mode="json")
    config.update(id="test-simultaneous-respawn", decision_interval=1)
    profile = GameProfile.model_validate(config)
    engines = patched_workers(profile, assets, 44)
    noop = SafeAction((0,) * 7, 0., 0)
    try:
        frames = engines.start()
        assert all(not f.dead for f in frames)
        death_tic = None
        for _ in range(110):
            frames = engines.advance((noop, noop), True)
            assert frames[0].tic == frames[1].tic
            assert frames[0].dead == frames[1].dead, frames
            if frames[0].dead and death_tic is None:
                death_tic = frames[0].tic
            if death_tic is not None and not frames[0].dead:
                # Reborn runs in the following game tick after the 70-tic delay.
                assert frames[0].tic - death_tic == profile.rules.respawn_delay_tics + 1
                assert all(f.diagnostic[3] == 100 for f in frames)
                assert [(f.frags, f.deaths) for f in frames] == [(-1, 1), (-1, 1)]
                break
        else:
            pytest.fail("both players did not respawn")
    finally:
        engines.close()

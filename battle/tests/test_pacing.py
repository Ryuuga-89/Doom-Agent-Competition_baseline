"""実時計に依存せず、絶対期限・追いつき・Kとの独立を検証する。"""

import pytest
from types import SimpleNamespace

from vizdoom_battle.pacing import Pacer
from vizdoom_battle.profiles import AI_VS_AI, HUMAN_VS_AI, GameProfile
from test_match_controller import setup


@pytest.fixture
def clock(monkeypatch):
    now, sleeps = [10.], []
    def sleep(seconds):
        sleeps.append(seconds)
        now[0] += seconds
    monkeypatch.setattr('vizdoom_battle.pacing.time', SimpleNamespace(monotonic=lambda: now[0], sleep=sleep))
    return now, sleeps


def test_realtime_absolute_deadline_and_recovery(clock):
    now, sleeps = clock
    pacer = Pacer('realtime', 35)
    pacer.start()
    now[0] += .1  # 3.5 tic相当の処理遅延
    for tic in range(1, 4):
        pacer.after_tic(tic)
    assert sleeps == []
    assert pacer.late_tics == 3
    pacer.after_tic(4)
    assert sleeps == pytest.approx([4 / 35 - .1])
    assert now[0] == pytest.approx(10 + 4 / 35)
    assert pacer.snapshot()['max_lag_seconds'] == pytest.approx(.1 - 1 / 35)
    assert pacer.snapshot()['last_lag_seconds'] == pytest.approx(0)


def test_oversleep_does_not_shift_future_deadlines(clock, monkeypatch):
    now, sleeps = clock
    def oversleep(seconds):
        sleeps.append(seconds)
        now[0] += seconds + .005
    monkeypatch.setattr('vizdoom_battle.pacing.time.sleep', oversleep)
    pacer = Pacer('realtime', 35)
    pacer.start()
    for tic in range(1, 36):
        pacer.after_tic(tic)
    assert now[0] == pytest.approx(11.005)
    assert pacer.max_lag_seconds == pytest.approx(.005)


@pytest.mark.parametrize('mode', ['fast', 'realtime'])
@pytest.mark.parametrize('interval', [1, 2, 4])
def test_k_does_not_change_tic_progression_or_deadlines(clock, mode, interval):
    now, sleeps = clock
    controller, sessions, engines = setup(interval=interval)
    controller.pacer = Pacer(mode, 35)
    result = controller.run()
    assert result.completed and result.game_tics == 10
    assert len(engines.calls) == 10
    assert result.decisions == (10 + interval - 1) // interval
    assert result.pacing['game_tics'] == 10
    if mode == 'realtime':
        assert sum(sleeps) == pytest.approx(10 / 35)
    else:
        assert sleeps == []


@pytest.mark.parametrize('failure,reason', [(TimeoutError(), 'agent_timeout'), (EOFError(), 'agent_error')])
def test_realtime_agent_failure_still_stops_without_advancing(clock, failure, reason):
    controller, sessions, engines = setup(agent_failure=failure)
    controller.pacer = Pacer('realtime', 35)
    result = controller.run()
    assert result.reason == reason and not result.completed
    assert result.game_tics == 0 and engines.calls == []
    assert all(s.closed for s in sessions) and engines.closed


def test_sustained_overload_holds_all_actions_and_tics(clock):
    now, sleeps = clock
    controller, sessions, engines = setup(interval=4)
    controller.pacer = Pacer('realtime', 35)
    advance = engines.advance
    def slow(*args):
        now[0] += .05
        return advance(*args)
    engines.advance = slow
    result = controller.run()
    assert result.completed and result.game_tics == 10 and result.decisions == 3
    assert sessions[0].seen == sessions[1].seen == [1, 5, 9]
    assert len(engines.calls) == 10 and sleeps == []
    assert result.pacing['late_tics'] == 10
    assert result.pacing['game_tics_per_second'] == pytest.approx(20)
    assert result.pacing['last_lag_seconds'] == pytest.approx(.5 - 10 / 35)


@pytest.mark.parametrize('interval', [1, 2, 4])
def test_ai_contract_is_independent_of_opponent_and_pacing(interval):
    variants = []
    for base in (AI_VS_AI, HUMAN_VS_AI):
        for mode in ('fast', 'realtime'):
            data = base.model_dump(mode='json')
            data.update(pacing=mode, decision_interval=interval)
            variants.append(GameProfile.model_validate(data).io_for(0))
    assert all(io == variants[0] for io in variants)
    assert len({io.fingerprint for io in variants}) == 1
    assert variants[0].observation.image.width == 160
    assert AI_VS_AI.io_for(0).fingerprint != variants[0].fingerprint or interval == 1


def test_pacer_lifecycle_and_invalid_ticrate(clock):
    for rate in (0, -1, True, 35., 70):
        with pytest.raises(ValueError):
            Pacer('realtime', rate)
    with pytest.raises(ValueError):
        Pacer('unknown', 35)
    pacer = Pacer('fast', 35)
    assert pacer.snapshot()['elapsed_seconds'] == 0
    with pytest.raises(RuntimeError):
        pacer.after_tic(1)
    pacer.start()
    with pytest.raises(RuntimeError):
        pacer.start()
    with pytest.raises(ValueError):
        pacer.after_tic(2)


@pytest.mark.parametrize('fault,reason', [(TimeoutError(), 'worker_timeout'), (RuntimeError(), 'worker_error')])
def test_realtime_worker_failure_retains_cleanup(clock, fault, reason):
    controller, sessions, engines = setup(worker_fault=fault)
    controller.pacer = Pacer('realtime', 35)
    result = controller.run()
    assert result.reason == reason and not result.completed
    assert result.game_tics == 0 and engines.closed and all(s.closed for s in sessions)


def test_terminal_notification_does_not_count_another_late_tic(clock):
    now, sleeps = clock
    pacer = Pacer('realtime', 35)
    pacer.start()
    now[0] += .1
    pacer.after_tic(1)
    pacer.after_tic(1)
    assert pacer.tics == 1 and pacer.late_tics == 1

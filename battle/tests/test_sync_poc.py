"""実Engineを使う検証。VIZDOOM_SSL2_CONFIGがない通常実行ではskip。"""

import os
from pathlib import Path

import pytest

from vizdoom_battle.sync_poc import run_match


@pytest.fixture
def scenario() -> Path:
    configured = os.environ.get("VIZDOOM_SSL2_CONFIG")
    if not configured:
        pytest.skip("set VIZDOOM_SSL2_CONFIG to run real-engine integration tests")
    path = Path(configured)
    assert path.is_file(), path
    return path


def assert_cleanup(result: dict) -> None:
    assert result["cleanup"]["workers_alive"] == []
    assert result["cleanup"]["engines_alive"] == {}
    assert result["cleanup"]["new_ipc_entries"] == []


@pytest.mark.parametrize("resolutions", [("160x120", "160x120"), ("160x120", "640x480")])
def test_concurrent_episode(scenario: Path, resolutions: tuple[str, str]) -> None:
    result = run_match(scenario, resolutions=resolutions, ticks=70)
    assert result["ok"], result.get("error")
    assert_cleanup(result)
    assert result["cleanup"]["exitcodes"] == [0, 0]
    for index, resolution in enumerate(resolutions):
        width, height = map(int, resolution.split("x"))
        assert result["initial"][index]["screen_shape"] == [3, height, width]
        assert result["initial"][index]["variables"]["PLAYER_COUNT"] == 2
        assert result["final"][index]["finished"]
        assert "FRAGCOUNT" in result["final"][index]["variables"]
        assert "DEATHCOUNT" in result["final"][index]["variables"]
    previous = result["initial"][0]["tic"]
    for pair in result["trace"]:
        assert pair[0]["tic"] == pair[1]["tic"] == previous + 1
        previous += 1


def test_initial_seed_repeat(scenario: Path) -> None:
    first = run_match(scenario, seed=42, ticks=5)
    second = run_match(scenario, seed=42, ticks=5)
    for result in (first, second):
        assert result["ok"], result.get("error")
        assert_cleanup(result)
    # 役割別の観測値と画像の完全一致。全ゲーム内部状態の証明ではない。
    assert first["initial"] == second["initial"]


@pytest.mark.parametrize("fault", ["stall", "exit", "init-stall"])
def test_bounded_failure(scenario: Path, fault: str) -> None:
    result = run_match(scenario, ticks=70, timeout=3, fault=fault)
    assert not result["ok"]
    assert result["error"]
    assert result["elapsed_seconds"] < 15
    assert_cleanup(result)


def test_invalid_parameters(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        run_match(tmp_path / "missing.cfg", ticks=0)


def test_reject_external_network(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with monkeypatch.context() as patch:
        patch.setattr(Path, "iterdir", lambda _: iter([Path("lo"), Path("eth0")]))
        with pytest.raises(RuntimeError, match="loopback-only"):
            run_match(tmp_path / "missing.cfg")

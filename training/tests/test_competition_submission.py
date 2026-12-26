import importlib.util
import json
from pathlib import Path
import subprocess
import sys
from types import ModuleType, SimpleNamespace
from zipfile import ZipFile

import pytest


TRAINING = Path(__file__).resolve().parents[1]
TEMPLATE = TRAINING / "examples" / "competition"
DEFAULT_CONFIG = {
    "env": "doom_duel",
    "res_w": 128,
    "res_h": 72,
    "pixel_format": "CHW",
    "wide_aspect_ratio": False,
    "env_frameskip": 4,
    "env_framestack": 1,
}


def package(directory, *, remove=(), **overrides):
    config = {**DEFAULT_CONFIG, **overrides}
    for key in remove:
        config.pop(key, None)
    (directory / "config.json").write_text(json.dumps(config))
    (directory / "saved-weights.pth").write_bytes(b"example checkpoint bytes")
    return subprocess.run([
        sys.executable, str(TEMPLATE / "make_submission.py"),
        "--config", "config.json", "--checkpoint", "saved-weights.pth", "--output", "submission.zip",
    ], cwd=directory, capture_output=True, text=True)


def test_zip_copies_agent_adapter_and_selected_checkpoint(tmp_path):
    result = package(tmp_path)
    assert result.returncode == 0, result.stderr
    archive_path = tmp_path / "submission.zip"
    with ZipFile(archive_path) as archive:
        assert set(archive.namelist()) == {
            "agent.py", "requirements.txt", "model/config.json", "model/checkpoint.pth",
            "vizdoom_training/__init__.py", "vizdoom_training/sf_adapter.py", "vizdoom_training/sf_policy.py",
        }
        assert archive.read("model/config.json") == (tmp_path / "config.json").read_bytes()
        assert archive.read("model/checkpoint.pth") == (tmp_path / "saved-weights.pth").read_bytes()
        for name in ("__init__.py", "sf_adapter.py", "sf_policy.py"):
            source = TRAINING / "src" / "vizdoom_training" / name
            assert archive.read(f"vizdoom_training/{name}") == source.read_bytes()

    original = archive_path.read_bytes()
    assert package(tmp_path).returncode != 0
    assert archive_path.read_bytes() == original


@pytest.mark.parametrize(("overrides", "remove", "expected"), [
    ({"env": "doom_basic"}, (), "doom_duel checkpoint"),
    ({"env_frameskip": 1}, (), "env_frameskip=4"),
    ({"env_frameskip": 4.0}, (), "env_frameskip=4"),
    ({"env_frameskip": True}, (), "env_frameskip=4"),
    ({"res_w": 160}, (), "res_w=128"),
    ({"res_w": 128.0}, (), "res_w=128"),
    ({"res_h": 120}, (), "res_h=72"),
    ({"pixel_format": "HWC"}, (), "pixel_format='CHW'"),
    ({"wide_aspect_ratio": True}, (), "wide_aspect_ratio=False"),
    ({"env_framestack": 4}, (), "env_framestack=1"),
    ({"env_framestack": True}, (), "env_framestack=1"),
    ({"env_framestack": 1.0}, (), "env_framestack=1"),
    ({}, ("res_w",), "res_w=128"),
])
def test_incompatible_config_leaves_no_output(tmp_path, overrides, remove, expected):
    result = package(tmp_path, remove=remove, **overrides)
    assert result.returncode != 0
    assert expected in result.stderr
    assert not (tmp_path / "submission.zip").exists()


def test_sample_factory_agent_warms_up_and_reseeds(monkeypatch):
    events = []
    torch_stub = ModuleType("torch")
    torch_stub.manual_seed = lambda value: events.append(("manual_seed", value))

    battle_pkg = ModuleType("vizdoom_battle")
    game_io_stub = ModuleType("vizdoom_battle.game_io")
    game_io_stub.SafeAction = lambda buttons, turn_delta, weapon: (buttons, turn_delta, weapon)

    training_pkg = ModuleType("vizdoom_training")
    sf_adapter_stub = ModuleType("vizdoom_training.sf_adapter")

    class StubRepeatedPolicy:
        def __init__(self, policy, *, frameskip, decision_interval, allow_observation_gaps):
            assert (frameskip, decision_interval, allow_observation_gaps) == (4, 4, True)

        def act(self, tic, image, measurements):
            events.append(("act", tic, len(image), len(measurements)))
            return {"buttons": [0] * 7, "turn_delta": 0.0, "weapon": 0}

        def reset(self):
            events.append(("reset",))

    sf_adapter_stub.RepeatedPolicy = StubRepeatedPolicy
    sf_policy_stub = ModuleType("vizdoom_training.sf_policy")

    class StubCheckpointPolicy:
        def __init__(self, config_path, checkpoint_path):
            self.cfg = SimpleNamespace(env_frameskip=4)

    sf_policy_stub.CheckpointPolicy = StubCheckpointPolicy

    for name, module in (
        ("torch", torch_stub),
        ("vizdoom_battle", battle_pkg),
        ("vizdoom_battle.game_io", game_io_stub),
        ("vizdoom_training", training_pkg),
        ("vizdoom_training.sf_adapter", sf_adapter_stub),
        ("vizdoom_training.sf_policy", sf_policy_stub),
    ):
        monkeypatch.setitem(sys.modules, name, module)

    spec = importlib.util.spec_from_file_location("competition_sf_agent_under_test", TEMPLATE / "agent.py")
    agent_module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(agent_module)

    agent = agent_module.create_agent(77)
    assert agent is not None
    assert events == [
        ("manual_seed", 77),
        ("act", 0, 3 * 120 * 160, 24),
        ("reset",),
        ("manual_seed", 77),
    ]

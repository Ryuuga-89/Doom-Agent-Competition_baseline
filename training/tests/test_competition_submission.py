import json
from pathlib import Path
import subprocess
import sys
from zipfile import ZipFile

import pytest


TRAINING = Path(__file__).resolve().parents[1]
TEMPLATE = TRAINING / "examples" / "competition"


def package(directory, *, env="doom_duel", frameskip=4):
    (directory / "config.json").write_text(json.dumps({"env": env, "env_frameskip": frameskip}))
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


@pytest.mark.parametrize(("env", "frameskip"), [("doom_basic", 4), ("doom_duel", 1), ("doom_duel", 4.0)])
def test_incompatible_config_leaves_no_output(tmp_path, env, frameskip):
    result = package(tmp_path, env=env, frameskip=frameskip)
    assert result.returncode != 0
    assert "doom_duel checkpoint" in result.stderr or "env_frameskip=4" in result.stderr
    assert not (tmp_path / "submission.zip").exists()

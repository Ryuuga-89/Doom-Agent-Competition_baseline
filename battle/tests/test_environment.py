"""Battle単独環境と、推移的依存を含む学習基盤との境界を検証する。"""

import ast
from importlib import metadata, util
from pathlib import Path
import sys
import tomllib

import vizdoom
import vizdoom_battle


PROJECT = Path(__file__).resolve().parents[1]
FORBIDDEN = {"sample-factory", "torch", "wandb", "vizdoom-training"}


def test_independent_environment() -> None:
    assert sys.version_info[:2] == (3, 12)
    assert Path(sys.prefix).resolve() == (PROJECT / ".venv").resolve()
    assert vizdoom_battle.__file__ is not None
    assert vizdoom.__version__ == "1.3.2"
    for name in ("sample_factory", "torch", "wandb", "vizdoom_training"):
        assert util.find_spec(name) is None, name


def test_no_training_dependencies() -> None:
    lock = tomllib.loads((PROJECT / "uv.lock").read_text())
    locked = {package["name"] for package in lock["package"]}
    installed = {
        dist.metadata["Name"].lower().replace("_", "-")
        for dist in metadata.distributions()
    }
    assert not FORBIDDEN & locked
    assert not FORBIDDEN & installed


def test_no_training_imports() -> None:
    forbidden_modules = {"training", "vizdoom_training", "sample_factory", "torch", "wandb"}
    for source in (PROJECT / "src").rglob("*.py"):
        tree = ast.parse(source.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                modules = [node.module or ""]
            else:
                continue
            assert not {name.split(".")[0] for name in modules} & forbidden_modules, source

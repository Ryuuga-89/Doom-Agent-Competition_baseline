"""重い学習依存をimportせず移行後の構造と依存契約を検証する。"""

from pathlib import Path
import sys
import tomllib

import vizdoom_training


PROJECT = Path(__file__).resolve().parents[1]


def test_independent_package() -> None:
    assert sys.version_info[:2] == (3, 12)
    assert Path(sys.prefix).resolve() == (PROJECT / ".venv").resolve()
    assert vizdoom_training.__file__ is not None
    assert (PROJECT / "src") in Path(vizdoom_training.__file__).parents


def test_training_dependency_contract() -> None:
    config = tomllib.loads((PROJECT / "pyproject.toml").read_text())
    assert set(config["project"]["dependencies"]) == {
        "sample-factory[vizdoom]==2.1.1", "torch==2.5.1", "vizdoom==1.3.2",
    }
    assert config["project"]["requires-python"] == ">=3.12,<3.13"
    assert config["tool"]["uv"]["sources"]["torch"] == {"index": "pytorch-cpu"}
    assert config["tool"]["uv"]["index"] == [
        {"name": "pytorch-cpu", "url": "https://download.pytorch.org/whl/cpu"},
    ]
    lock = tomllib.loads((PROJECT / "uv.lock").read_text())
    versions = {(package["name"], package["version"]) for package in lock["package"]}
    assert ("sample-factory", "2.1.1") in versions
    assert ("vizdoom", "1.3.2") in versions
    assert ("torch", "2.5.1+cpu") in versions
    assert not any(name == "vizdoom-battle" for name, _ in versions)


def test_training_uses_only_public_battle_contract():
    import ast
    import json
    for source in (PROJECT / 'src').rglob('*.py'):
        for node in ast.walk(ast.parse(source.read_text())):
            if isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                modules = [node.module or '']
            else:
                continue
            assert not {name.split('.')[0] for name in modules} & {'vizdoom_battle', 'battle'}, source
    profile = json.loads((PROJECT / 'src/vizdoom_training/profiles/sf-doom-duel-1.0.0.json').read_text())
    public = json.loads((PROJECT.parent / 'docs/examples/agent-requirements.json').read_text())
    assert profile['required_io'] == public['required_io']

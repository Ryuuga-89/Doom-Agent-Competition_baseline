"""公開スキーマを標準バリデータで確認し、設定例とモデルを照合する。"""

import runpy
from pathlib import Path

from jsonschema import Draft202012Validator

from vizdoom_battle.match_config import MatchConfig
from vizdoom_battle.profiles import AgentRequirements, GameProfile


def test_exported_schemas_and_examples() -> None:
    exporter = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/export_contracts.py"))
    docs = exporter["examples_and_schemas"]()
    for name, document in docs.items():
        if name.startswith("schemas/"):
            Draft202012Validator.check_schema(document)
    examples = (
        ("game-profile", "duel-ai-vs-ai-1.0.0", GameProfile),
        ("game-profile", "duel-human-vs-ai-1.0.0", GameProfile),
        ("match-config", "match-duel-ai-vs-ai", MatchConfig),
        ("match-config", "match-duel-human-vs-ai", MatchConfig),
        ("agent-requirements", "agent-requirements", AgentRequirements),
    )
    for schema, example, model in examples:
        data = docs[f"examples/{example}.json"]
        Draft202012Validator(docs[f"schemas/{schema}.schema.json"]).validate(data)
        assert model.model_validate(data).model_dump(mode="json") == data

"""公開スキーマと代表設定例を生成し、--checkで文書との不整合を検出する。"""

import argparse
import json
from pathlib import Path

from vizdoom_battle.game_io import action_json_schema
from vizdoom_battle.results import MatchResult
from vizdoom_battle.match_config import MatchConfig, resolve_match, validate_connection
from vizdoom_battle.profiles import (
    AI_VS_AI, AI_VS_HUMAN, COMPETITION_AI_VS_AI, HUMAN_VS_AI, HUMAN_VS_HUMAN,
    AgentRequirements, GameIO, GameProfile,
)


def examples_and_schemas() -> dict[str, dict]:
    agent = AgentRequirements(agent_profile_id="example-rgb-adapter", agent_profile_version="1.0.0",
                              required_io=AI_VS_AI.io_for(0))
    documents = {}
    for name, model in (("game-profile", GameProfile), ("game-io", GameIO),
                        ("match-config", MatchConfig), ("match-result", MatchResult), ("agent-requirements", AgentRequirements)):
        schema = model.model_json_schema()
        schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
        documents[f"schemas/{name}.schema.json"] = schema
    documents["schemas/duel-action-v1.schema.json"] = action_json_schema(AI_VS_AI.action)
    documents["examples/agent-requirements.json"] = agent.model_dump(mode="json")
    for profile in (AI_VS_AI, HUMAN_VS_AI, AI_VS_HUMAN, HUMAN_VS_HUMAN, COMPETITION_AI_VS_AI):
        documents[f"examples/{profile.id}-{profile.version}.json"] = profile.model_dump(mode="json")
        config = {
            "match_id": f"example-{profile.id}", "seed": 42,
            "game_profile": {"id": profile.id, "version": profile.version},
            "participants": [
                {"slot": player.slot, "id": f"participant-{player.slot}", "kind": player.kind,
                 "image": "prepared/example-agent:1" if player.kind == "ai" else None}
                for player in profile.players
            ],
            "recording": {"actions": False, "observations": False, "referee": False,
                          "directory": "artifacts/matches"},
            "sandbox_policy": {"id": "competition-cpu" if profile == COMPETITION_AI_VS_AI else "example-cpu-policy",
                               "version": "1.0.0"},
        }
        match = MatchConfig.model_validate_json(json.dumps(config))
        assert resolve_match(match) == profile
        for player in profile.players:
            if player.kind == "ai":
                requirements = agent.model_copy(update={"required_io": profile.io_for(player.slot)})
                validate_connection(match, player.slot, requirements)
        documents[f"examples/match-{profile.id}.json"] = match.model_dump(mode="json")
    evaluation = MatchConfig.model_validate({
        **documents['examples/match-duel-ai-vs-ai.json'],
        'match_id': 'evaluation-example',
        'participants': [{'slot': i, 'id': f'random-{i}', 'kind': 'ai',
                          'image': 'vizdoom-random-agent:issue12'} for i in (0, 1)],
        'sandbox_policy': {'id': 'default-cpu', 'version': '1.0.0'},
    })
    documents['examples/evaluation-match.json'] = evaluation.model_dump(mode='json')
    return documents


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    docs = Path(__file__).resolve().parents[2] / "docs"
    for relative, document in examples_and_schemas().items():
        destination = docs / relative
        text = json.dumps(document, indent=2, ensure_ascii=False) + "\n"
        if args.check:
            if not destination.is_file() or destination.read_text() != text:
                raise SystemExit(f"outdated contract document: {relative}")
        else:
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_text(text)
    print("contract schemas and examples verified" if args.check else "contract schemas and examples exported")


if __name__ == "__main__":
    main()

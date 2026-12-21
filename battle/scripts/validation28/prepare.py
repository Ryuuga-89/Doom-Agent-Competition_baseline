"""Regenerate and verify every original #26 accepted action; retain provenance."""
import hashlib
import json
from pathlib import Path

from vizdoom_battle.agent_runner import RandomAgent
from vizdoom_battle.profiles import AI_VS_AI

root = Path(__file__).resolve().parent
manifest = []
for seed in (42, 123, 2026):
    source = Path(f'artifacts/issue26/recordings/v26-trace-s{seed}-r0/history.jsonl')
    actions = {}
    for slot in (0, 1):
        agent = RandomAgent(seed + slot)
        agent.reset(AI_VS_AI.io_for(slot))
        actions[str(slot)] = {str(tic): agent.act(None).to_payload() for tic in range(1, 8401)}
    if source.exists():
        rows = [json.loads(line) for line in source.read_text().splitlines()]
        recorded = {str(slot): {str(r['tic']): r['action'] for r in rows
                               if r['kind'] == 'actions' and r['slot'] == slot} for slot in (0, 1)}
        assert actions == recorded, 'generated inputs differ from #26 accepted actions'
    assert all(len(a) == 8400 for a in actions.values())
    target = root / f'actions-{seed}.json'
    target.write_text(json.dumps(actions, separators=(',', ':')))
    manifest.append({'seed': seed, 'source': str(source.resolve()),
                     'source_sha256': hashlib.sha256(source.read_bytes()).hexdigest() if source.exists() else None,
                     'original_actions_verified': source.exists(),
                     'actions_sha256': hashlib.sha256(target.read_bytes()).hexdigest(),
                     'actions_per_slot': [len(a) for a in actions.values()]})
Path('../docs/validation/issue28/input-manifest.json').write_text(json.dumps(manifest, indent=2) + '\n')

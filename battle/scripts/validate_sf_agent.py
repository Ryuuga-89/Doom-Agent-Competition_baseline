"""Host-only Issue #8 Docker match: SF Agent vs existing Custom RandomAgent.

Only prepared image names cross the boundary; no Training modules are imported.
"""

import argparse
import json
from pathlib import Path

from vizdoom_battle.match_config import MatchConfig
from vizdoom_battle.sandbox import SandboxPolicy, run_match


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--assets', type=Path, required=True)
    parser.add_argument('--server-image', default='vizdoom-battle:issue7')
    parser.add_argument('--sf-image', default='vizdoom-sf-checkpoint:issue8')
    parser.add_argument('--custom-image', default='vizdoom-random-agent:issue7')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    match = MatchConfig.model_validate({
        'match_id': 'sf-checkpoint-vs-custom', 'game_profile': {'id': 'duel-ai-vs-ai', 'version': '1.0.0'},
        'seed': 42, 'participants': [
            {'slot': 0, 'id': 'sf-checkpoint', 'kind': 'ai', 'image': args.sf_image},
            {'slot': 1, 'id': 'custom-random', 'kind': 'ai', 'image': args.custom_image}],
        'sandbox_policy': {'id': 'default-cpu', 'version': '1.0.0'}})
    result = run_match(match, args.assets, args.server_image,
                       policy=SandboxPolicy(memory=1024**3, pids=64, wall_seconds=240))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2) + '\n')
    assert result['completed'], result
    assert result['game_tics'] == 8400 and result['invalid_actions'] == [0, 0], result
    assert not result['runtime']['containers_remaining'], result
    assert not result['runtime']['filesystem_remaining'], result
    assert result['cleanup']['workers_alive'] == [] and result['cleanup']['engines_alive'] == {}, result
    assert result['cleanup']['owned_ipc_remaining'] == [], result
    print(json.dumps({k: result[k] for k in ('completed', 'reason', 'game_tics', 'invalid_actions', 'stats')}))


if __name__ == '__main__':
    main()

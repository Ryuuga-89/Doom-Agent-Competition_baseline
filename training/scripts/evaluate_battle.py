"""Training-side stdlib consumer of the public Battle CLI (no Battle imports)."""

import argparse
import json
from pathlib import Path
import subprocess


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--battle-project', type=Path, required=True)
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--assets', type=Path, required=True)
    parser.add_argument('--server-image', required=True)
    parser.add_argument('--state-dir', type=Path, required=True)
    args = parser.parse_args()
    command = ['uv', 'run', '--project', str(args.battle_project), '--locked', 'python',
               '-m', 'vizdoom_battle.evaluation', '--config', str(args.config),
               '--assets', str(args.assets), '--server-image', args.server_image,
               '--state-dir', str(args.state_dir)]
    completed = subprocess.run(command, text=True, capture_output=True, check=False)
    if completed.returncode not in (0, 1) or not completed.stdout.strip():
        raise RuntimeError(f'Battle CLI failed (exit {completed.returncode})')
    payload = json.loads(completed.stdout)
    assert payload['schema_version'] == 1
    for match_id, result in payload['results'].items():
        assert match_id == result['match_id'] and result['schema_version'] == 1
    print(json.dumps(payload))
    raise SystemExit(completed.returncode)


if __name__ == '__main__':
    main()

"""Benchmark prepared competition agents on an evaluation host."""

import argparse
from itertools import count
import json
from pathlib import Path
import time

from vizdoom_battle.evaluation import Limits, SandboxPolicy, evaluate
from vizdoom_battle.match_config import MatchConfig
from vizdoom_battle.ownership import atomic_json
from vizdoom_battle.participant_control import PreparationPolicy
from vizdoom_battle.profiles import COMPETITION_AI_VS_AI


def match(number, seed, first, second, policy):
    return MatchConfig.model_validate({
        'match_id': f'competition-bench-{number:03}',
        'game_profile': {'id': COMPETITION_AI_VS_AI.id, 'version': COMPETITION_AI_VS_AI.version},
        'seed': seed,
        'participants': [{'slot': slot, 'id': f'agent-{slot}', 'kind': 'ai', 'image': image}
                         for slot, image in enumerate((first, second))],
        'sandbox_policy': {'id': policy.id, 'version': policy.version},
    })


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--assets', type=Path, required=True)
    parser.add_argument('--state-dir', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--server-image', required=True)
    parser.add_argument('--random-image', required=True)
    parser.add_argument('--sf-image', required=True)
    parser.add_argument('--cnn-image', required=True)
    parser.add_argument('--policy', type=Path, required=True)
    parser.add_argument('--prepare-seconds', type=float, default=120)
    parser.add_argument('--repetitions', type=int, choices=range(1, 6), default=2)
    args = parser.parse_args()
    policy = SandboxPolicy.model_validate_json(args.policy.read_text())
    preparation = PreparationPolicy(seconds=args.prepare_seconds)
    jobs = count(1)
    cases = [('smoke', 1, args.random_image, args.random_image)]
    cases += [(f'sf-cnn-{parallelism}', parallelism, args.sf_image, args.cnn_image)
              for parallelism in (1, 2, 4)]
    cases += [('cnn-stress-4', 4, args.cnn_image, args.cnn_image)]
    match_results = []
    args.output.parent.mkdir(parents=True, exist_ok=True)
    for case, concurrency, first, second in cases:
        repetitions = 1 if case == 'smoke' else args.repetitions
        configs = [
            match(next(jobs), 403 + index // 2, first if index % 2 == 0 else second,
                  second if index % 2 == 0 else first, policy)
            for index in range(concurrency * repetitions)
        ]
        started = time.monotonic()
        results = evaluate(configs, assets=args.assets, server_image=args.server_image,
                           state_dir=args.state_dir / case, policy=policy, preparation=preparation,
                           limits=Limits(max_concurrent=concurrency, cpus=4 * concurrency,
                                         memory=concurrency * (1024**3 + 2 * policy.memory)))
        values = list(results.values())
        passed = all(result.completed and result.game_tics == 4200 and result.decisions == 1050
                     for result in values)
        entry = {'case': case, 'concurrency': concurrency, 'elapsed_seconds': time.monotonic() - started,
                 'passed': passed, 'results': {key: value.model_dump(mode='json') for key, value in results.items()}}
        match_results.append(entry)
        atomic_json(args.output, {'schema_version': 1, 'cases': match_results})
        print(json.dumps({'case': case, 'matches': len(values), 'passed': passed,
                          'elapsed_seconds': round(entry['elapsed_seconds'], 3)}), flush=True)
        if case == 'smoke' and not passed:
            break
    raise SystemExit(0 if len(match_results) == len(cases) and all(item['passed'] for item in match_results) else 1)


if __name__ == '__main__':
    main()

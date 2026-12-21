"""Sequential bounded Docker experiments; all attempts retained, no retries."""
import argparse
import json
from pathlib import Path
import time

from vizdoom_battle.match_config import MatchConfig
from vizdoom_battle.ownership import atomic_json
from vizdoom_battle.sandbox import run_match


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--modes', nargs='+', choices=['baseline', 'hash-only', 'cmd', 'no-prediction', 'no-weapon-render', 'random-no-select', 'single', 'noop', 'move', 'turn', 'fire', 'select-only', 'world', 'world-no-prediction'], default=['baseline'])
    parser.add_argument('--seeds', nargs='+', type=int, choices=[42, 123, 2026], default=[42, 123, 2026])
    parser.add_argument('--repeats', type=int, default=2)
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error('--repeats must be positive')
    args.output.mkdir(parents=True, exist_ok=False)
    # Runtime's existing command is retained; a thin image sets only fixture env.
    report = {'started_unix': time.time(), 'attempts': []}
    for mode in args.modes:
        for seed in args.seeds:
            for repeat in range(args.repeats):
                name = f'{mode}-s{seed}-r{repeat}'
                atomic_json(args.output / 'status.json', {'case': name, 'completed': len(report['attempts'])})
                match = MatchConfig.model_validate({
                    'match_id': 'v28-' + name, 'seed': seed,
                    'game_profile': {'id': 'duel-ai-vs-ai', 'version': '1.0.0'},
                    'participants': [{'slot': i, 'id': f'agent-{i}', 'kind': 'ai',
                                      'image': 'vizdoom-probe:issue28'} for i in (0, 1)],
                    'sandbox_policy': {'id': 'default-cpu', 'version': '1.0.0'},
                    'recording': {'actions': True, 'events': True, 'observations': True,
                                  'max_bytes': 256 * 1024**2}})
                behavior = mode if mode in ('noop', 'move', 'turn', 'fire', 'random-no-select', 'select-only') else 'replay'
                commands = {i: ['/app/fixture.py', '--socket', '/run/vizdoom/uds/agent.sock',
                               '--match-id', match.match_id, '--slot', str(i), '--seed', str(seed+i),
                               '--behavior', behavior] for i in (0, 1)}
                state = (args.output / name).resolve()
                state.mkdir(mode=0o700)
                atomic_json(state / "ownership.json", {"labels": {"vizdoom.match": match.match_id, "vizdoom.runtime": f"vz-{name}-{time.time_ns()}-server"}})
                started = time.monotonic()
                item = {'case': name, 'seed': seed, 'repeat': repeat, 'mode': mode}
                try:
                    raw = run_match(match, Path('artifacts/scenario'), f'vizdoom-probe-{mode}:issue28',
                                    agent_commands=commands, state_dir=state)
                    item['result'] = raw
                    item['ok'] = bool(raw['completed'] and raw['game_tics'] == 8400
                                      and not raw['recording']['truncated'] and not raw['recording']['error']
                                      and not raw['cleanup']['workers_alive']
                                      and not raw['cleanup']['engines_alive']
                                      and not raw['cleanup']['owned_ipc_remaining']
                                      and not raw['runtime']['containers_remaining']
                                      and not raw['runtime']['filesystem_remaining'])
                except Exception as exc:
                    item.update(ok=False, error=f'{type(exc).__name__}: {exc}')
                item['elapsed_seconds'] = time.monotonic() - started
                report['attempts'].append(item)
                atomic_json(args.output / 'results.json', report)
                print(json.dumps({k: item[k] for k in ('case', 'ok', 'elapsed_seconds')}), flush=True)
    report['elapsed_seconds'] = time.time() - report['started_unix']
    report['ok'] = all(a['ok'] for a in report['attempts'])
    atomic_json(args.output / 'results.json', report)
    atomic_json(args.output / 'status.json', {'finished': True, 'ok': report['ok'], 'completed': len(report['attempts'])})
    raise SystemExit(0 if report['ok'] else 1)


if __name__ == '__main__':
    main()

"""Public v1 evaluation API and CLI, using the existing Docker orchestrator."""

import argparse
import json
from pathlib import Path

from vizdoom_battle.match_config import MatchConfig, resolve_match
from vizdoom_battle.orchestrator import CleanupError, Job, Limits, run_batch
from vizdoom_battle.ownership import atomic_json
from vizdoom_battle.participant_control import PreparationPolicy
from vizdoom_battle.profiles import COMPETITION_AI_VS_AI
from vizdoom_battle.results import MatchResult, formal_result
from vizdoom_battle.sandbox import SandboxPolicy

__all__ = ['evaluate', 'MatchConfig', 'MatchResult', 'Limits', 'SandboxPolicy']


def evaluate(matches, *, assets, server_image, state_dir, limits=None, policy=None,
             web_human_socket=None, preparation: PreparationPolicy | None = None) -> dict[str, MatchResult]:
    """Run a MatchConfig or sequence on the host main thread; return IDs and results.

    A single Human match requires the trusted host Gateway socket.
    """
    if isinstance(matches, (MatchConfig, dict)):
        matches = [matches]
    configs = [MatchConfig.model_validate(m) for m in matches]
    if not configs:
        raise ValueError("at least one MatchConfig is required")
    if web_human_socket is not None and len(configs) != 1:
        raise ValueError("a Web Human Gateway socket requires a single match")
    raw = run_batch([Job(match=m, policy=policy or SandboxPolicy(),
                         web_human_socket=str(web_human_socket) if web_human_socket is not None else None)
                     for m in configs],
                    Path(assets), server_image, Path(state_dir), limits=limits, preparation=preparation)
    for match in configs:
        recovery = raw['results'][match.match_id].get('recovery') or {}
        if resolve_match(match) == COMPETITION_AI_VS_AI and (
                recovery.get('containers_remaining') or recovery.get('filesystem_remaining')):
            raise CleanupError(f'incomplete recovery: {match.match_id} in {state_dir}')
    results = {m.match_id: formal_result(m, raw['results'][m.match_id]) for m in configs}
    atomic_json(Path(state_dir) / 'evaluation.json',
                {'schema_version': 1, 'results': {k: v.model_dump(mode='json') for k, v in results.items()}})
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, required=True, help='MatchConfig object or array')
    parser.add_argument('--assets', type=Path, required=True)
    parser.add_argument('--server-image', required=True)
    parser.add_argument('--state-dir', type=Path, required=True)
    parser.add_argument('--limits', type=Path)
    parser.add_argument('--prepare-seconds', type=float)
    parser.add_argument('--policy', type=Path)
    parser.add_argument('--web-human-socket', type=Path, help='deprecated Gateway socket for one Human match')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    results = evaluate(json.loads(args.config.read_text()), assets=args.assets,
        server_image=args.server_image, state_dir=args.state_dir,
        limits=Limits.model_validate_json(args.limits.read_text()) if args.limits else None,
        policy=SandboxPolicy.model_validate_json(args.policy.read_text()) if args.policy else None,
        web_human_socket=args.web_human_socket,
        preparation=PreparationPolicy(seconds=args.prepare_seconds) if args.prepare_seconds is not None else None)
    payload = {'schema_version': 1, 'results': {k: v.model_dump(mode='json') for k, v in results.items()}}
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        atomic_json(args.output, payload)
    print(json.dumps(payload, allow_nan=False))
    raise SystemExit(0 if all(r.completed for r in results.values()) else 1)


if __name__ == '__main__':
    main()

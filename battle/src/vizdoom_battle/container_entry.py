"""Trusted server entrypoint; Agents use only the public UDS protocol."""

from contextlib import ExitStack
import argparse
import math
import os
from pathlib import Path
import time

from vizdoom_battle.agent_session import ServerSession
from vizdoom_battle.engine_workers import EngineWorkers
from vizdoom_battle.match_config import MatchConfig, resolve_match
from vizdoom_battle.match_controller import MatchController
from vizdoom_battle.ownership import atomic_json
from vizdoom_battle.profiles import COMPETITION_AI_VS_AI
from vizdoom_battle.transport import AgentListener, checked_timeout
from vizdoom_battle.recording import Recorder


def wait_for_start(timeout):
    deadline = time.monotonic() + timeout
    Path('/results/reset').touch()
    while not Path('/results/start').exists():
        if time.monotonic() >= deadline:
            raise TimeoutError('host start deadline')
        time.sleep(.02)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--startup-timeout', type=float, default=60.)
    parser.add_argument('--action-timeout', type=float)
    parser.add_argument('--synchronized-start', action='store_true')
    args = parser.parse_args()
    try:
        checked_timeout(args.startup_timeout)
        if args.action_timeout is not None:
            checked_timeout(args.action_timeout)
    except ValueError as exc:
        parser.error(str(exc))
    match = MatchConfig.model_validate_json(Path('/config/match.json').read_text())
    profile = resolve_match(match)
    competition = profile == COMPETITION_AI_VS_AI
    result_path = Path('/results/result.json')
    engines = EngineWorkers(profile, Path('/assets'), match.seed, 20.)
    sessions = []
    action_options = {} if args.action_timeout is None else {"action_timeout": args.action_timeout}
    try:
        with ExitStack() as stack:
            listeners = []
            for slot in (0, 1):
                root = Path(f'/channels/{slot}')
                gid = 22001 + slot
                os.chown(root, -1, gid)
                root.chmod(0o710)
                listener = stack.enter_context(AgentListener(root / 'uds', 10.))
                os.chown(listener.directory, -1, gid)
                listener.directory.chmod(0o710)
                os.chown(listener.path, -1, gid)
                listener.path.chmod(0o660)
                listeners.append(listener)
            # 両slotで共有する一度限りの接続期限。slot順で猶予を追加しない。
            deadline = time.monotonic() + args.startup_timeout
            Path('/results/listening' if args.synchronized_start else '/tmp/ready').touch()
            for slot, listener in enumerate(listeners):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError('agent startup deadline')
                sessions.append(ServerSession(listener.accept(timeout=remaining), match.match_id, profile, slot,
                                              **action_options))
            result = MatchController(
                match, profile, tuple(sessions), engines,
                recorder=Recorder(match.recording, '/results/recordings'),
                on_reset=(lambda: wait_for_start(args.startup_timeout)) if args.synchronized_start else None,
                on_start=(lambda: Path('/results/running').touch()) if competition else None,
                checkpoint=(lambda result: atomic_json(result_path, result.to_payload())) if competition else None,
            ).run().to_payload()
    except Exception as exc:
        result = {'completed': False, 'reason': 'setup_error', 'error': type(exc).__name__}
    finally:
        cleanup_errors = {}
        for session in sessions:
            try:
                session.close()
            except Exception as exc:
                cleanup_errors[f'session_{session.slot}'] = type(exc).__name__
        try:
            engines.close()
        except Exception as exc:
            cleanup_errors['engine'] = type(exc).__name__
    result.setdefault('cleanup', {}).update(engines.cleanup)
    if cleanup_errors:
        result['cleanup'].setdefault('errors', {}).update(cleanup_errors)
        if not result.get('execution', {}).get('game_completed'):
            result.update(completed=False, reason='cleanup_error', winner_slot=None)
    if args.action_timeout is not None:
        action_wait = []
        for session in sessions:
            values = sorted(session.action_wait_seconds)
            summary = {'slot': session.slot, 'samples': len(values)}
            if values:
                for pct in (50, 95, 99, 100):
                    summary[f'p{pct}'] = round(values[math.ceil(pct * len(values) / 100) - 1], 6)
            action_wait.append(summary)
        result.setdefault('pacing', {})['action_wait_seconds'] = action_wait
    atomic_json(result_path, result)


if __name__ == '__main__':
    main()

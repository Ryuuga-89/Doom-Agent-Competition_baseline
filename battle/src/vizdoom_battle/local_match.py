"""信頼されたローカルRandomAgentによる統合実行。コンテナ隔離runtimeではない。"""

import argparse
from collections.abc import Callable
from contextlib import ExitStack
import json
import multiprocessing as mp
from pathlib import Path
import tempfile
import time

from vizdoom_battle.agent_runner import Agent, AgentRunner, RandomAgent
from vizdoom_battle.agent_session import ServerSession
from vizdoom_battle.engine_workers import EngineWorkers
from vizdoom_battle.match_config import MatchConfig, resolve_match
from vizdoom_battle.match_controller import MatchController, MatchResult
from vizdoom_battle.profiles import AgentRequirements, ProfileRegistry, STANDARD_PROFILES
from vizdoom_battle.transport import AgentListener, connect


def _agent(path, match_id, io, seed, agent_factory, timeout):
    requirements = AgentRequirements(agent_profile_id="random", agent_profile_version="1.0.0", required_io=io)
    AgentRunner(connect(path, timeout), match_id, requirements, agent_factory(seed)).run()


def run_local_match(match: MatchConfig, assets: Path, *, registry: ProfileRegistry = STANDARD_PROFILES,
                    agent_timeout: float = 5., worker_timeout: float = 20.,
                    agent_factory: Callable[[int], Agent] = RandomAgent) -> dict:
    """2独立プロセスを起動する参考harness。Prepared image/SandboxPolicyは実行しない。"""
    profile = resolve_match(match, registry)
    if any(p.kind != "ai" for p in match.participants):
        raise ValueError("local RandomAgent harness supports AI vs AI only")
    context = mp.get_context("spawn")
    processes, sessions = [], []
    engines = EngineWorkers(profile, assets, match.seed, worker_timeout)
    result = None
    started = time.monotonic()
    try:
        with tempfile.TemporaryDirectory(prefix="vz-battle-") as root, ExitStack() as stack:
            listeners = [stack.enter_context(AgentListener(Path(root) / str(slot), agent_timeout)) for slot in (0, 1)]
            for slot, listener in enumerate(listeners):
                process = context.Process(target=_agent, args=(listener.path, match.match_id,
                                                               profile.io_for(slot), match.seed + slot, agent_factory,
                                                               max(agent_timeout, worker_timeout) + 5.))
                process.start()
                processes.append(process)
            for slot, listener in enumerate(listeners):
                sessions.append(ServerSession(listener.accept(), match.match_id, profile, slot))
            result = MatchController(match, profile, tuple(sessions), engines).run().to_payload()
    except (OSError, TimeoutError, ValueError) as exc:
        result = MatchResult(match.match_id, match.seed, profile.id, profile.version,
                             [p.id for p in match.participants],
                             reason="agent_timeout" if isinstance(exc, TimeoutError) else "setup_error",
                             failure={"phase": "setup", "type": type(exc).__name__}).to_payload()
        result["elapsed_seconds"] = round(time.monotonic() - started, 3)
    finally:
        for session in sessions:
            session.close()
        engines.close()
        deadline = time.monotonic() + 2
        for process in processes:
            process.join(max(0, deadline - time.monotonic()))
        for process in processes:
            if process.is_alive():
                process.terminate()
        for process in processes:
            process.join(1)
            if process.is_alive():
                process.kill()
                process.join(1)
        if result is not None:
            result["cleanup"].update(engines.cleanup)
            result["cleanup"]["agents_alive"] = [p.pid for p in processes if p.is_alive()]
            result["cleanup"]["agent_exitcodes"] = [p.exitcode for p in processes]
            result["harness_elapsed_seconds"] = round(time.monotonic() - started, 3)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--match", required=True, type=Path)
    parser.add_argument("--assets", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    match = MatchConfig.model_validate_json(args.match.read_text())
    try:
        result = run_local_match(match, args.assets)
    except ValueError as exc:
        parser.error(str(exc))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result))
    raise SystemExit(0 if result["completed"] else 1)


if __name__ == "__main__":
    main()

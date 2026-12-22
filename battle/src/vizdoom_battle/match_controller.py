"""公開I/O→両Actionの収集→1 tic並行進行を担うMatch Controller。"""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
import time
import resource
import hashlib
import json
from typing import Protocol

from vizdoom_battle.agent_session import ACTION_TIMEOUT, OBSERVATION_SKIPPED, ServerSession
from vizdoom_battle.engine_workers import EngineFrame
from vizdoom_battle.game_io import SafeAction
from vizdoom_battle.match_config import MatchConfig, resolve_match
from vizdoom_battle.pacing import Pacer
from vizdoom_battle.profiles import COMPETITION_AI_VS_AI, GameProfile, ProfileRegistry


class Engines(Protocol):
    profile: GameProfile
    seed: int
    cleanup: dict
    def start(self) -> tuple[EngineFrame, EngineFrame]: ...
    def advance(self, actions: tuple[SafeAction, SafeAction], update_state: bool) -> tuple[EngineFrame, EngineFrame]: ...
    def close(self) -> None: ...


@dataclass
class MatchResult:
    match_id: str
    seed: int
    profile_id: str
    profile_version: str
    participants: list[str]
    reason: str = "worker_error"
    completed: bool = False
    game_tics: int = 0
    start_tic: int | None = None
    end_tic: int | None = None
    stats_tic: int | None = None
    decisions: int = 0
    winner_slot: int | None = None
    stats: list[dict] = field(default_factory=list)
    invalid_actions: list[int] = field(default_factory=lambda: [0, 0])
    failure: dict | None = None
    elapsed_seconds: float = 0.
    cleanup: dict = field(default_factory=dict)
    pacing: dict = field(default_factory=dict)
    resources: dict = field(default_factory=dict)
    recording: dict = field(default_factory=dict)
    reproducibility: dict = field(default_factory=dict)
    agent_profiles: list[dict] = field(default_factory=list)
    competition: dict | None = None
    execution: dict | None = None
    completed_at: float | None = None

    def to_payload(self) -> dict:
        payload = asdict(self)
        if self.competition is None:
            del payload["competition"]
            del payload["execution"]
        if self.completed_at is None:
            del payload["completed_at"]
        return payload


class AgentFailure(RuntimeError):
    def __init__(self, slot: int, cause: Exception):
        self.slot, self.cause = slot, cause
        self.other_failures = []
        super().__init__(f"Agent slot {slot} failed: {type(cause).__name__}")


class ControllerError(RuntimeError):
    """入力値を含まない、Controller自身の整合性エラー。"""


class MatchController:
    def __init__(self, match: MatchConfig, profile: GameProfile,
                 sessions: tuple[ServerSession, ServerSession], engines: Engines, pacer: Pacer | None = None,
                 recorder=None, *, on_reset=None, on_start=None, checkpoint=None):
        # 呼び出し側の確定ProfileとMatchConfigの整合性を起動前に検証する。
        resolve_match(match, ProfileRegistry((profile,)))
        if engines.profile != profile or engines.seed != match.seed:
            raise ValueError("Engine configuration differs from resolved match")
        if len(sessions) != 2 or any(session.slot != slot or session.profile != profile
                                     or session.match_id != match.match_id
                                     for slot, session in enumerate(sessions)):
            raise ValueError("sessions differ from resolved match")
        self.match, self.profile, self.sessions, self.engines = match, profile, sessions, engines
        self.pacer = pacer or Pacer(profile.pacing, profile.rules.ticrate)
        self.recorder = recorder
        self.on_reset = on_reset
        self.on_start = on_start
        self.checkpoint = checkpoint
        self.competition = (profile.id, profile.version) == (COMPETITION_AI_VS_AI.id, COMPETITION_AI_VS_AI.version)
        self.used = False

    def _agents(self, executor, operation, observations=None):
        def invoke(slot):
            try:
                method = getattr(self.sessions[slot], operation)
                return method() if observations is None else method(observations[slot])
            except Exception as exc:
                raise AgentFailure(slot, exc) from exc
        # 観測は両Agentへ並行配信する。全Futureの成功を確認するまでEngineを進めない。
        futures = [executor.submit(invoke, slot) for slot in (0, 1)]
        if not self.competition:
            return [future.result() for future in futures]
        # Observe both slots before closing either connection. Closing a healthy peer
        # during abort can make its runner exit nonzero without an independent fault.
        values, failures = [], []
        for future in futures:
            try:
                values.append(future.result())
            except AgentFailure as exc:
                failures.append(exc)
        if failures:
            failures[0].other_failures = failures[1:]
            raise failures[0]
        return values

    def _check_frames(self, frames, previous=None, require_observation=False):
        if len(frames) != 2 or frames[0].tic != frames[1].tic:
            raise ControllerError("engine_tics_diverged")
        if previous is not None and not (frames[0].tic == previous + 1 or (
                frames[0].tic == previous and all(frame.finished for frame in frames))):
            raise ControllerError("engine_did_not_advance_one_tic")
        if frames[0].finished != frames[1].finished:
            raise ControllerError("engine_finish_states_diverged")
        if frames[0].timeout != frames[1].timeout:
            raise ControllerError("engine_timeout_states_diverged")
        if require_observation and not frames[0].finished:
            for frame in frames:
                if frame.observation is None or frame.observation.tic != frame.tic:
                    raise ControllerError("missing_or_stale_public_observation")

    def _frag_limit(self, frames) -> bool:
        limit = self.profile.rules.frag_limit
        return bool(limit and max(frame.frags for frame in frames) >= limit)

    def _set_stats(self, result, frames):
        result.stats_tic = frames[0].tic
        result.stats = [{"slot": slot, "participant_id": self.match.participants[slot].id,
                         "frags": frame.frags, "deaths": frame.deaths}
                        for slot, frame in enumerate(frames)]

    def run(self) -> MatchResult:
        if self.used:
            raise RuntimeError("Match Controller is single-use")
        self.used = True
        result = MatchResult(self.match.match_id, self.match.seed, self.profile.id, self.profile.version,
                             [p.id for p in self.match.participants])
        if self.competition:
            result.competition = {"applied_actions": []}
            result.execution = {"match_started": False, "game_completed": False, "participant_failures": []}
        started = time.monotonic()
        cpu_start = time.process_time()
        action_digest = hashlib.sha256()
        children_start = resource.getrusage(resource.RUSAGE_CHILDREN)
        frames = None
        stats_frames = None
        executor = ThreadPoolExecutor(max_workers=2)
        phase = "agents"
        wall_deadline = None
        try:
            requirements = self._agents(executor, "initialize")
            result.agent_profiles = [{"slot": slot, "id": req.agent_profile_id,
                                      "version": req.agent_profile_version}
                                     for slot, req in enumerate(requirements) if req is not None]
            phase = "workers"
            initial = self.engines.start()
            self._check_frames(initial, require_observation=True)
            frames = stats_frames = initial
            result.reproducibility['initial_public_sha256'] = [hashlib.sha256(
                f.observation.image + json.dumps(dict(f.observation.measurements), sort_keys=True).encode()
            ).hexdigest() for f in initial]
            if self.recorder:
                self.recorder.write("events", event="initial", tic=initial[0].tic)
                self.recorder.observations(initial, initial=True)
            result.start_tic = result.end_tic = frames[0].tic
            if frames[0].finished:
                raise ControllerError("engine_finished_before_reset")
            phase = "agents"
            self._agents(executor, "reset")
            if self.on_reset:
                phase = "start"
                wall_deadline = self.on_reset()
            self.pacer.start()
            if self.on_start:
                self.on_start()
            if self.competition:
                result.execution["match_started"] = True
            while not frames[0].finished and not self._frag_limit(frames):
                phase = "agents"
                actions = self._agents(executor, "exchange", [f.observation for f in frames])
                applied = [a.action.to_payload() for a in actions]
                statuses = []
                for slot, action in enumerate(actions):
                    status = (action.reason if action.reason in (ACTION_TIMEOUT, OBSERVATION_SKIPPED)
                              else "accepted" if action.accepted else "invalid")
                    statuses.append(status)
                    result.invalid_actions[slot] += int(status == "invalid")
                    if self.recorder:
                        extra = {"status": status} if result.competition is not None else {}
                        self.recorder.write("actions", slot=slot, tic=frames[0].tic,
                                            accepted=action.accepted, action=applied[slot], **extra)
                action_digest.update(json.dumps(applied,
                                                sort_keys=True, separators=(',', ':')).encode() + b'\n')
                result.decisions += 1
                engine_actions = tuple(a.action for a in actions)
                for offset in range(self.profile.decision_interval):
                    phase = "workers"
                    previous = frames[0].tic
                    # 毎tic同じActionを再適用。K境界と時間制限のticでは画像を更新する。
                    update = (offset + 1 == self.profile.decision_interval
                              or result.game_tics + 1 >= self.profile.rules.episode_timeout
                              or self.profile.rules.frag_limit > 0 or self.profile.rules.level_exit)
                    next_frames = self.engines.advance(engine_actions, update)
                    self._check_frames(next_frames, previous, require_observation=update)
                    frames = next_frames
                    if result.competition is not None and offset == 0 and frames[0].tic > previous:
                        result.competition["applied_actions"].append({"tic": previous, "actions": [
                            {"action": action, "status": status} for action, status in zip(applied, statuses)]})
                    if update:
                        stats_frames = frames
                        if self.recorder:
                            self.recorder.observations(frames)
                    result.end_tic = frames[0].tic
                    result.game_tics += frames[0].tic - previous
                    self.pacer.after_tic(result.game_tics)
                    if frames[0].finished or self._frag_limit(frames):
                        break
                    if result.game_tics > self.profile.rules.episode_timeout:
                        raise ControllerError("engine_exceeded_tic_budget")
            if self.competition:
                ticks = COMPETITION_AI_VS_AI.rules.episode_timeout
                decisions = ticks // COMPETITION_AI_VS_AI.decision_interval
                if (result.game_tics != ticks or result.decisions != decisions
                        or len(result.competition["applied_actions"]) != decisions
                        or not frames[0].timeout or stats_frames[0].tic != result.end_tic):
                    raise ControllerError("incomplete_competition_game")
                result.completed_at = time.monotonic()
                if wall_deadline is not None and result.completed_at > wall_deadline:
                    result.reason = "wall_timeout"
                    return result
            result.completed = True
            result.pacing = self.pacer.snapshot()
            result.reason = "time_limit" if frames[0].timeout else "episode_end"
            if self._frag_limit(frames):
                result.reason = "frag_limit"
            if frames[0].frags != frames[1].frags:
                result.winner_slot = int(frames[1].frags > frames[0].frags)
            if self.competition:
                self._set_stats(result, stats_frames)
                self._competition_stats(result)
                result.reproducibility["accepted_action_series_sha256"] = action_digest.hexdigest()
                result.execution["game_completed"] = True
                if self.checkpoint:
                    self.checkpoint(result)
            try:
                self._agents(executor, "finish", [result.reason, result.reason])
            except AgentFailure as exc:
                result.failure = {"phase": "finish", "slot": exc.slot, "type": type(exc.cause).__name__}
        except AgentFailure as exc:
            result.reason = "agent_timeout" if isinstance(exc.cause, TimeoutError) else "agent_error"
            result.failure = {"phase": "agents", "slot": exc.slot, "type": type(exc.cause).__name__}
            if self.competition:
                running = result.execution["match_started"]
                for failure in (exc, *exc.other_failures):
                    reason = getattr(self.sessions[failure.slot], "peer_failure", None)
                    if reason and (running or reason != "participant_disconnected"):
                        result.execution["participant_failures"].append({
                            "slot": failure.slot, "phase": "running" if running else "startup", "reason": reason})
        except Exception as exc:
            result.failure = {"phase": phase, "type": type(exc).__name__}
            if not (self.competition and result.completed):
                result.reason = "worker_timeout" if isinstance(exc, TimeoutError) else "worker_error"
            if isinstance(exc, ControllerError):
                result.failure["code"] = str(exc)
        finally:
            if not result.pacing:
                result.pacing = self.pacer.snapshot()
            cleanup_errors = {}
            if self.competition and self.checkpoint and not result.completed:
                self._competition_stats(result)
                if stats_frames is not None:
                    self._set_stats(result, stats_frames)
                try:
                    self.checkpoint(result)
                except Exception as exc:
                    cleanup_errors["checkpoint"] = type(exc).__name__
            # executorをjoinする前に接続を閉じ、他Agentの待機も解除する。
            for session in self.sessions:
                try:
                    session.close()
                except Exception as exc:
                    cleanup_errors[f"session_{session.slot}"] = type(exc).__name__
            executor.shutdown(wait=True, cancel_futures=True)
            self._competition_stats(result)
            try:
                self.engines.close()
            except Exception as exc:
                cleanup_errors["engine"] = type(exc).__name__
            if stats_frames is not None:
                self._set_stats(result, stats_frames)
            result.cleanup = dict(self.engines.cleanup)
            if cleanup_errors:
                result.cleanup["errors"] = cleanup_errors
            if cleanup_errors or any(result.cleanup.get(name) for name in (
                    "workers_alive", "engines_alive", "owned_ipc_remaining")):
                if not (self.competition and result.completed):
                    result.completed = False
                    result.reason = "cleanup_error"
                    result.winner_slot = None
                if cleanup_errors and result.failure is None:
                    result.failure = {"phase": "cleanup", "type": next(iter(cleanup_errors.values()))}
            if self.recorder:
                self.recorder.write("events", event="end", reason=result.reason, tic=result.end_tic)
                result.recording = self.recorder.close()
                result.recording["partial"] = not result.completed
            result.elapsed_seconds = round(time.monotonic() - started, 3)
            result.reproducibility["accepted_action_series_sha256"] = action_digest.hexdigest()
            children = resource.getrusage(resource.RUSAGE_CHILDREN)
            own = resource.getrusage(resource.RUSAGE_SELF)
            result.resources = {"measured_at": "after_engine_cleanup",
                "controller_cpu_seconds": time.process_time() - cpu_start,
                "children_cpu_seconds": children.ru_utime + children.ru_stime - children_start.ru_utime - children_start.ru_stime,
                "controller_max_rss_bytes": own.ru_maxrss * 1024,
                "largest_child_max_rss_bytes": children.ru_maxrss * 1024,
                "scope": "CPU delta during match; Linux process-lifetime RSS maxima; child CPU includes reaped workers/engines; RSS is not a sum"}
        return result

    def _competition_stats(self, result):
        if self.competition:
            result.competition.update(
                action_timeouts=[session.action_timeouts for session in self.sessions],
                observations_skipped=[session.observations_skipped for session in self.sessions],
                pending_action_slots=[session.slot for session in self.sessions if session.pending_action],
            )

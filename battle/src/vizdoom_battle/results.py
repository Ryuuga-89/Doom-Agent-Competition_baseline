"""Version 1 evaluation result contract; independent of training frameworks."""

import hashlib
from typing import Literal
from pydantic import Field, model_validator
from vizdoom_battle.game_io import ActionMessage
from vizdoom_battle.match_config import MatchConfig, Participant, VersionedRef, resolve_match
from vizdoom_battle.profiles import COMPETITION_AI_VS_AI, StrictModel


class Score(StrictModel):
    slot: Literal[0, 1]
    participant_id: str
    frags: int
    deaths: int = Field(ge=0)
    kills: None = None  # No reliable player-kill counter in the current engine adapter.


class AppliedAction(StrictModel):
    action: ActionMessage
    status: Literal['accepted', 'invalid', 'action_timeout', 'observation_skipped']


class AppliedDecision(StrictModel):
    tic: int = Field(ge=0)
    actions: tuple[AppliedAction, AppliedAction]


class CompetitionResult(StrictModel):
    action_timeouts: tuple[int, int]
    observations_skipped: tuple[int, int]
    pending_action_slots: list[Literal[0, 1]]
    applied_actions: list[AppliedDecision]


class MatchResult(StrictModel):
    schema_version: Literal[1] = 1
    match_id: str
    game_profile: VersionedRef
    seed: int
    participants: list[Participant]
    agent_profiles: list[dict] = Field(default_factory=list)
    reason: str
    completed: bool
    outcome: Literal['win', 'draw', 'aborted']
    winner_slot: Literal[0, 1] | None = None
    stats: list[Score] = Field(default_factory=list)
    start_tic: int | None = None
    end_tic: int | None = None
    stats_tic: int | None = None
    game_tics: int = Field(default=0, ge=0)
    decisions: int = Field(default=0, ge=0)
    invalid_actions: list[int] = Field(default_factory=lambda: [0, 0])
    elapsed_seconds: float | None = None
    pacing: dict = Field(default_factory=dict)
    failure: dict | None = None
    failure_class: str | None = None
    resources: dict = Field(default_factory=dict)
    cleanup: dict = Field(default_factory=dict)
    recording: dict = Field(default_factory=dict)
    provenance: dict = Field(default_factory=dict)
    reproducibility: dict = Field(default_factory=dict)
    competition: CompetitionResult | None = Field(default=None, exclude_if=lambda value: value is None)

    @model_validator(mode='after')
    def consistent_outcome(self):
        expected = 'aborted' if not self.completed else ('draw' if self.winner_slot is None else 'win')
        if self.outcome != expected or (not self.completed and self.winner_slot is not None):
            raise ValueError('inconsistent outcome')
        return self


def formal_result(match: MatchConfig, raw: dict) -> MatchResult:
    """Project runtime evidence, including pre-engine failures, onto the public contract."""
    completed = raw.get('completed', False)
    winner = raw.get('winner_slot') if completed else None
    profile = resolve_match(match)
    runtime = raw.get('runtime', {})
    execution = {}
    if profile == COMPETITION_AI_VS_AI:
        execution['execution'] = raw.get('execution') or {
            'match_started': False, 'game_completed': False, 'participant_failures': []}
    recovery = raw.get('recovery') or {}
    if not raw.get('recording') and recovery.get('recording'):
        raw = {**raw, 'recording': {**recovery['recording'], 'partial': True}}
    recovery_summary = {k: recovery.get(k) for k in ('containers_remaining', 'filesystem_remaining', 'recording')}
    if 'error' in recovery:
        recovery_summary['error'] = recovery['error']
    return MatchResult(
        match_id=match.match_id, game_profile=match.game_profile, seed=match.seed,
        participants=list(match.participants), reason=raw.get('reason', 'runtime_error'),
        completed=completed, winner_slot=winner,
        outcome='aborted' if not completed else ('draw' if winner is None else 'win'),
        stats=raw.get('stats', []),
        **{k: raw[k] for k in ('start_tic', 'end_tic', 'stats_tic', 'game_tics', 'decisions',
            'invalid_actions', 'elapsed_seconds', 'pacing', 'failure_class', 'recording', 'reproducibility',
            'agent_profiles', 'competition') if k in raw},
        failure=raw.get('failure') or ({'phase': 'runtime', 'type': raw['error']} if raw.get('error') else None),
        resources={**execution, 'controller': raw.get('resources'), 'human': raw.get('human'),
                   'runtime_elapsed_seconds': runtime.get('elapsed_seconds'),
                   'docker_limits': runtime.get('policy'), 'container_usage': runtime.get('agent_memory_peak_bytes') or None,
                   'container_usage_note': 'Agent cgroup v2 memory.peak in bytes by slot when available.',
                   'wall_limit_seconds': runtime.get('wall_limit_seconds'),
                   'preparation_seconds': runtime.get('preparation_seconds'),
                   'startup_seconds': runtime.get('startup_seconds'),
                   'container_exit_states': [
                       {'role': 'server' if name.endswith('-server') else ('agent-0' if name.endswith('-a') else 'agent-1'),
                        'oom_killed': state.get('OOMKilled'), 'exit_code': state.get('ExitCode'),
                        'running': state.get('Running'), 'measured_at': 'before_container_removal'}
                       for name, state in runtime.get('states', {}).items()]},
        cleanup={'engine': raw.get('cleanup'), 'runtime': {
                 **{k: runtime.get(k) for k in ('containers_remaining', 'filesystem_remaining')},
                 **{k: raw[k] for k in ('cleanup_detail', 'container_finish_error', 'participant_state_error',
                                       'monitoring_error', 'container_state_error') if k in raw}},
                 'recovery': recovery_summary if recovery else None,
                 'measured_at': 'after_runtime_cleanup_and_orchestrator_recovery'},
        provenance={'resolved_images': runtime.get('resolved_images', []),
                    'profile_id': match.game_profile.id, 'profile_version': match.game_profile.version,
                    'profile_sha256': hashlib.sha256(profile.model_dump_json().encode()).hexdigest(),
                    'config_sha256': hashlib.sha256(match.model_dump_json().encode()).hexdigest(),
                    'scenario': profile.scenario.model_dump(mode='json')},
    )

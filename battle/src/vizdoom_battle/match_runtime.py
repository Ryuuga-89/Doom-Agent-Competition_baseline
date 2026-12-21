"""Trusted host API and CLI for one match."""

import argparse
from enum import StrEnum
from pathlib import Path
import signal
from threading import Event, RLock, Thread

from vizdoom_battle.container_human import HumanLaunch, HumanRoutes, JoinInfo
from vizdoom_battle.match_config import MatchConfig, resolve_match
from vizdoom_battle.orchestrator import CleanupError, Job, Limits, run_batch, validate_state_path
from vizdoom_battle.participant_control import ParticipantState, PreparationPolicy
from vizdoom_battle.profiles import verify_scenario_assets
from vizdoom_battle.results import MatchResult, formal_result
from vizdoom_battle.sandbox import SandboxPolicy, resolve_images


class MatchState(StrEnum):
    CREATED = 'CREATED'
    PREPARING = 'PREPARING'
    WAITING_READY = 'WAITING_READY'
    STARTING = 'STARTING'
    RUNNING = 'RUNNING'
    CLEANUP = 'CLEANUP'
    COMPLETED = 'COMPLETED'
    ABORTED = 'ABORTED'
    CLEANUP_ERROR = 'CLEANUP_ERROR'


class MatchRuntime:
    """Single-use lifecycle backed by the existing Orchestrator worker and ownership records."""

    def __init__(self, match: MatchConfig, *, assets: Path, server_image: str, state_dir: Path,
                 policy: SandboxPolicy | None = None, preparation: PreparationPolicy | None = None,
                 human_image: str | None = None, ingress=None):
        match = MatchConfig.model_validate(match)
        if not server_image.strip():
            raise ValueError('a prepared local server image is required')
        self._preparation = preparation or PreparationPolicy()
        policy = policy or SandboxPolicy()
        human = bool(match.human_slots)
        if human != (human_image is not None) or human != (ingress is not None):
            raise ValueError('container Human requires both human_image and a shared ingress owner')
        self._human_routes = None
        launch = None
        if human:
            if self._preparation.legacy_slots:
                raise ValueError('container Human requires PREPARE control for both Agents')
            lifetime = self._preparation.seconds + policy.startup_seconds + policy.wall_seconds + 60
            launch = HumanLaunch(image=human_image, origin=ingress.origin,
                                 prepare_seconds=self._preparation.seconds, session_seconds=lifetime)
            self._human_routes = HumanRoutes(ingress, match.match_id, match.human_slots, lifetime)
        self._job = Job(match=match, policy=policy, human_launch=launch)
        self._assets = Path(assets).resolve()
        self._server_image = server_image
        self._state_dir = Path(state_dir).absolute()
        self._state = MatchState.CREATED
        self._result = None
        self._error = None
        self._lock = RLock()
        self._stop_requested = Event()
        self._run_requested = Event()
        self._prepared = Event()
        self._finished = Event()
        self._participants: tuple[ParticipantState, ...] = ()

    def prepare(self) -> None:
        """Start participant preparation and return once the endpoints and containers are set up."""
        with self._lock:
            self._begin(MatchState.CREATED, MatchState.PREPARING)
        try:
            if self._job.human_launch is None:
                validate_state_path(self._state_dir)
            verify_scenario_assets(resolve_match(self._job.match), self._assets)
            images = (resolve_images(self._job.match, self._server_image, human_image=self._job.human_launch.image)
                      if self._job.human_launch else resolve_images(self._job.match, self._server_image))
        except BaseException as exc:
            with self._lock:
                self._finish_exception('prepare_error', exc)
            raise
        with self._lock:
            if self._stop_requested.is_set():
                self._finish_cancelled()
                self._finished.set()
                self._prepared.set()
                return
            self._participants = (ParticipantState.PREPARING, ParticipantState.PREPARING)
            try:
                Thread(target=self._supervise, args=(images,), name='match-runtime').start()
            except BaseException as exc:
                self._finish_exception('prepare_error', exc)
                raise
        self._wait(self._prepared)

    def get_join_info(self, slot: int = 1) -> JoinInfo:
        """Fetch a still-available Human invitation over the trusted host Join UDS."""
        with self._lock:
            if (type(slot) is not int or self._human_routes is None or slot not in self._human_routes.slots
                    or self._state != MatchState.WAITING_READY or self._stop_requested.is_set()):
                raise RuntimeError('Human invitation is unavailable')
            return self._human_routes.join_info(slot)

    def run(self) -> MatchResult:
        """Authorize start once after prepare, then wait for the result and verified cleanup."""
        with self._lock:
            if not self._prepared.is_set() or self._run_requested.is_set():
                raise RuntimeError(f'run requires a prepared match and can be called once; current state is {self._state}')
            self._run_requested.set()
        self._wait(self._finished)
        with self._lock:
            if self._error is not None:
                raise self._error
            return self._result.model_copy(deep=True)

    def _wait(self, event):
        try:
            event.wait()
        except BaseException:
            self.stop()
            self._finished.wait()
            raise

    def _supervise(self, images):
        try:
            cpus, memory = self._job.reservation()
            report = run_batch([self._job], self._assets, self._server_image, self._state_dir,
                               limits=Limits(max_concurrent=1, cpus=cpus, memory=memory),
                               prepared_images=images, stop_requested=self._stop_requested, on_event=self._on_event,
                               preparation=self._preparation, run_requested=self._run_requested,
                               on_participants=self._on_participants,
                               **({'human_routes': self._human_routes} if self._human_routes else {}))
            with self._lock:
                self._finish(report['results'][self._job.match.match_id])
        except BaseException as exc:
            with self._lock:
                self._error = exc
                self._finish_exception('runtime_error', exc)
        finally:
            self._finished.set()
            self._prepared.set()

    def stop(self) -> None:
        """Request cancellation without waiting. Safe to call repeatedly from another thread."""
        with self._lock:
            if self._state == MatchState.CREATED:
                self._finish_cancelled()
            elif self._state in (MatchState.PREPARING, MatchState.WAITING_READY, MatchState.STARTING, MatchState.RUNNING):
                self._stop_requested.set()

    def status(self) -> MatchState:
        with self._lock:
            return self._state

    def result(self) -> MatchResult | None:
        with self._lock:
            return None if self._result is None else self._result.model_copy(deep=True)

    def participant_states(self) -> tuple[ParticipantState, ...]:
        """Return the latest participant states in slot order, once preparation has started."""
        with self._lock:
            return self._participants

    def _begin(self, expected, new):
        if self._state != expected:
            raise RuntimeError(f'{new} requires {expected}; current state is {self._state}')
        self._state = new

    def _on_event(self, state):
        with self._lock:
            if state == 'prepared':
                self._state = MatchState.WAITING_READY
                self._prepared.set()
            elif state == 'starting':
                self._state = MatchState.STARTING
            elif state == 'running':
                self._state = MatchState.RUNNING
            elif state == 'cleaning':
                self._state = MatchState.CLEANUP

    def _on_participants(self, snapshot):
        with self._lock:
            self._participants = tuple(ParticipantState(item['state']) for item in snapshot)

    def _finish(self, raw):
        self._result = formal_result(self._job.match, raw)
        self._participants = tuple(state if state == ParticipantState.FAILED else ParticipantState.STOPPING
                                   for state in self._participants)
        if self._result.failure_class == 'cleanup_error':
            self._state = MatchState.CLEANUP_ERROR
        elif self._result.completed:
            self._state = MatchState.COMPLETED
        else:
            self._state = MatchState.ABORTED

    def _finish_cancelled(self):
        self._finish({'completed': False, 'reason': 'cancelled', 'failure_class': 'interrupted'})

    def _finish_exception(self, reason, exc):
        if isinstance(exc, CleanupError):
            self._finish({'completed': False, 'reason': 'cleanup_error', 'failure_class': 'cleanup_error',
                          'error': type(exc).__name__, 'recovery': {'containers_remaining': ['unverified'],
                                                                   'filesystem_remaining': ['unverified']}})
        elif self._stop_requested.is_set() or isinstance(exc, (KeyboardInterrupt, SystemExit)):
            self._finish_cancelled()
        else:
            self._finish({'completed': False, 'reason': reason, 'failure_class': reason,
                          'error': type(exc).__name__})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, required=True, help='single MatchConfig object')
    parser.add_argument('--assets', type=Path, required=True)
    parser.add_argument('--server-image', required=True)
    parser.add_argument('--state-dir', type=Path, required=True)
    parser.add_argument('--policy', type=Path)
    parser.add_argument('--prepare-seconds', type=float, default=120.)
    parser.add_argument('--legacy-slot', type=int, choices=(0, 1), action='append', default=[])
    args = parser.parse_args()
    runtime = MatchRuntime(MatchConfig.model_validate_json(args.config.read_text()), assets=args.assets,
                           server_image=args.server_image, state_dir=args.state_dir,
                           policy=SandboxPolicy.model_validate_json(args.policy.read_text()) if args.policy else None,
                           preparation=PreparationPolicy(seconds=args.prepare_seconds, legacy_slots=args.legacy_slot))
    previous = {s: signal.signal(s, lambda *_: runtime.stop()) for s in (signal.SIGINT, signal.SIGTERM)}
    try:
        runtime.prepare()
        result = runtime.run()
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
    print(result.model_dump_json())
    raise SystemExit(0 if result.completed else 1)


if __name__ == '__main__':
    main()

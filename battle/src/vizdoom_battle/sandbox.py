"""Host-only single-match Docker runtime. No Docker socket enters a container."""

import argparse
from contextlib import ExitStack
import json
import math
import os
from pathlib import Path
import signal
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import uuid

from pydantic import Field

from vizdoom_battle.container_human import HumanLaunch, human_directory, sockets_ready
from vizdoom_battle.docker_creation import confirm_creation, create_container, creation_lock
from vizdoom_battle.match_config import MatchConfig, resolve_match
from vizdoom_battle.ownership import MATCH, OWNER, RUNTIME, RecoveryUnverified, job_ownership
from vizdoom_battle.recording import recover_history
from vizdoom_battle.profiles import COMPETITION_AI_VS_AI, StrictModel
from vizdoom_battle.ownership import atomic_json, checkpoint_recording, cleanup_containers, process_identity
from vizdoom_battle.participant_control import (
    CONTROL_ENV, CONTROL_SOCKET, ParticipantControl, ParticipantState, PreparationError, PreparationPolicy,
)


class SandboxPolicy(StrictModel):
    id: str = 'default-cpu'
    version: str = '1.0.0'
    cpus: float = Field(default=1., gt=0, le=16, allow_inf_nan=False)
    memory: int = Field(default=256 * 1024**2, ge=64 * 1024**2)
    pids: int = Field(default=32, ge=16, le=1024)
    wall_seconds: float = Field(default=360., gt=0, le=3600, allow_inf_nan=False)
    startup_seconds: float = Field(default=60., gt=0, le=300, allow_inf_nan=False)
    action_seconds: float | None = Field(default=None, gt=0, le=60, allow_inf_nan=False)
    wall_buffer_seconds: float | None = Field(default=None, ge=0, le=3600, allow_inf_nan=False)

    def wall_limit(self, profile) -> float:
        if self.wall_buffer_seconds is None:
            return self.wall_seconds
        if self.action_seconds is None:
            raise ValueError('a calculated wall limit requires an action deadline')
        ticks = profile.rules.episode_timeout
        interval = profile.decision_interval
        steps = (ticks + interval - 1) // interval
        seconds = steps * self.action_seconds + self.wall_buffer_seconds
        if seconds > 3600:
            raise ValueError('calculated wall limit exceeds 3600 seconds')
        return seconds

    def flags(self, uid, gid, *, server=False):
        return ['--network', 'none', '--ipc', 'private', '--read-only', '--init',
                '--user', f'{uid}:{gid}', '--cap-drop', 'ALL',
                '--security-opt', 'no-new-privileges', '--pids-limit', str(128 if server else self.pids),
                '--memory', str(1024**3 if server else self.memory),
                '--memory-swap', str(1024**3 if server else self.memory),
                '--cpus', str(2 if server else self.cpus), '--shm-size', '64m' if server else '8m',
                '--tmpfs', '/tmp:rw,noexec,nosuid,nodev,size=134217728,mode=1777',
                '--ulimit', 'core=0:0', '--ulimit', 'nofile=256:256',
                '--restart', 'no', '--log-driver', 'local', '--log-opt', 'max-size=1m',
                '--log-opt', 'max-file=2']


class _MatchInterrupted(Exception):
    """A stop signal that cannot be swallowed by standard I/O retries for InterruptedError."""


def docker(*args, timeout=30, pass_fds=()):
    proc = subprocess.run(['docker', *map(str, args)], capture_output=True, text=True, timeout=timeout,
                          pass_fds=pass_fds)
    if proc.returncode:
        raise RuntimeError(f'Docker {args[0]} failed: {proc.stderr[:1000]}')
    # In particular do not accept "kernel does not support ... discarded" warnings.
    if 'WARNING' in proc.stderr.upper():
        raise RuntimeError(f'Docker rejected constraints: {proc.stderr[:1000]}')
    return (proc.stdout + (proc.stderr if args[0] == 'logs' else '')).strip()


def inspect(name, *, timeout=30):
    return json.loads(docker('inspect', name, timeout=timeout))[0]


def verify(info, policy, uid, gid, mounts, *, server=False):
    h, c = info['HostConfig'], info['Config']
    expected = {'NetworkMode': 'none', 'IpcMode': 'private', 'ReadonlyRootfs': True,
                'Privileged': False, 'PidMode': '', 'PidsLimit': 128 if server else policy.pids,
                'Memory': 1024**3 if server else policy.memory,
                'MemorySwap': 1024**3 if server else policy.memory,
                'NanoCpus': int((2 if server else policy.cpus) * 10**9),
                'ShmSize': 64 * 1024**2 if server else 8 * 1024**2,
                'Init': True}
    if any(h.get(k) != v for k, v in expected.items()):
        raise RuntimeError('Docker constraints differ from SandboxPolicy')
    if (c['User'] != f'{uid}:{gid}' or h['CapDrop'] != ['ALL'] or h['CapAdd']
            or h['Devices'] or h['DeviceRequests'] or h['PortBindings']
            or set(h['SecurityOpt']) != {'no-new-privileges'}
            or h['RestartPolicy']['Name'] != 'no'
            or set(h.get('GroupAdd') or []) != ({'22001', '22002'} if server else set())):
        raise RuntimeError('Docker permissions differ from SandboxPolicy')
    actual = {(m['Source'], m['Destination'], m['RW']) for m in info['Mounts'] if m['Type'] == 'bind'}
    if actual != set(mounts) or any(m['Type'] == 'volume' for m in info['Mounts']):
        raise RuntimeError('Unexpected container mounts')
    if h['Tmpfs'] != {'/tmp': 'rw,noexec,nosuid,nodev,size=134217728,mode=1777'}:
        raise RuntimeError('Missing bounded tmpfs')


def validate_web_human_socket(match, web_human_socket):
    if match.human_slots == (1,):
        if web_human_socket is None:
            raise ValueError('Human slot 1 requires web_human_socket for the legacy Gateway; use MatchRuntime for a container Human')
        from vizdoom_battle.web_human_agent import validate_gateway_path
        validate_gateway_path(web_human_socket)
    elif web_human_socket is not None or match.human_slots:
        raise ValueError('Web Human Gateway requires Human slot 1')


def resolve_images(match, server_image, *, human_image=None):
    """Resolve prepared local images without pulling or changing MatchConfig."""
    return [json.loads(docker('image', 'inspect', '--', image))[0]['Id'] if image else None
            for image in [server_image, *(p.image or human_image for p in match.participants)]]


class _SynchronizedStart:
    """Worker-side start barrier and durable participant status for the host API."""

    def __init__(self, directory, policy, names, output_dir, *, competition=False):
        self.directory, self.policy, self.names, self.output_dir = directory, policy, names, output_dir
        self.controls = {}
        self.stack = ExitStack()
        self.states = [ParticipantState.PREPARING] * 2
        self.started_slots = []
        self.deadline = time.monotonic() + policy.seconds
        self.timeout_reason = 'prepare_timeout'
        self.next_inspect = 0.
        self.competition = competition
        self.released = False
        self.failures = {}
        self.container_state_error = None

    @property
    def phase(self):
        return 'prepare' if self.timeout_reason == 'prepare_timeout' else 'startup'

    def record_failure(self, slot, reason):
        self.states[slot] = ParticipantState.FAILED
        self.failures.setdefault(slot, {'slot': slot, 'phase': self.phase, 'reason': reason})

    def publish(self):
        record = [{'slot': slot, 'state': state, 'mode': 'legacy' if slot in self.policy.legacy_slots else 'control'}
                  for slot, state in enumerate(self.states)]
        atomic_json(self.directory / 'participants.json', record)

    def close(self):
        self.stack.close()
        self.states = [state if state == ParticipantState.FAILED else ParticipantState.STOPPING
                       for state in self.states]
        self.publish()

    def mounts(self, slot, root):
        if slot in self.policy.legacy_slots:
            return [], []
        channel = root / f'p{slot}'
        self.controls[slot] = self.stack.enter_context(ParticipantControl(slot, channel))
        return [(str(channel), str(Path(CONTROL_SOCKET).parent), False)], ['--env', f'{CONTROL_ENV}={CONTROL_SOCKET}']

    def remaining(self):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            if self.timeout_reason == 'prepare_timeout' and not self.competition:
                pending = [slot for slot, state in enumerate(self.states)
                           if slot not in self.policy.legacy_slots and state == ParticipantState.PREPARING]
                if not pending and (self.directory / 'prepared.json').exists() and not (
                        self.directory / 'run.requested').exists():
                    raise PreparationError('start_not_requested')
                for slot in pending:
                    self.states[slot] = ParticipantState.FAILED
            raise PreparationError(self.timeout_reason)
        return min(30., remaining)

    def docker(self, *args):
        try:
            return docker(*args, timeout=self.remaining())
        except subprocess.TimeoutExpired:
            self.remaining()
            raise

    def check(self):
        self.remaining()
        if self.competition:
            self.check_competition()
            return
        previous = self.states.copy()
        for slot, control in self.controls.items():
            try:
                control.poll()
            finally:
                self.states[slot] = control.state
        if previous != self.states:
            self.publish()
        if self.started_slots and time.monotonic() >= self.next_inspect:
            records = json.loads(self.docker('inspect', *(self.names[slot + 1] for slot in self.started_slots)))
            self.next_inspect = time.monotonic() + .25
            for slot, record in zip(self.started_slots, records, strict=True):
                if not record['State']['Running']:
                    reason = ('participant_disconnected' if self.states[slot] == ParticipantState.READY
                              else 'participant_exited')
                    self.states[slot] = ParticipantState.FAILED
                    raise PreparationError(reason, slot)

    def check_competition(self, *, at_deadline=False, inspect_now=False, stopping=False):
        errors = []
        previous = self.states.copy()
        connected = {slot: control.peer for slot, control in self.controls.items()
                     if control.peer is not None}
        readiness_unverified = False

        def poll(slot, control):
            nonlocal readiness_unverified
            was_ready = control.state == ParticipantState.READY
            try:
                control.poll()
            except PreparationError as exc:
                errors.append(exc)
                if exc.reason in ('participant_prepare_failed', 'participant_protocol_error'):
                    self.record_failure(slot, exc.reason)
            finally:
                self.states[slot] = control.state
                if not was_ready and control.state == ParticipantState.READY and time.monotonic() >= self.deadline:
                    readiness_unverified = True

        def drain_preparing(*, explicit_only=False):
            if self.released:
                return
            for slot, control in self.controls.items():
                if control.peer is None or control.state != ParticipantState.PREPARING:
                    continue
                if not explicit_only:
                    poll(slot, control)
                    continue
                try:
                    control.poll()
                except PreparationError as exc:
                    if exc.reason in ('participant_prepare_failed', 'participant_protocol_error'):
                        errors.append(exc)
                        self.record_failure(slot, exc.reason)
                        self.states[slot] = control.state
                    else:
                        control.state = ParticipantState.PREPARING
                else:
                    if control.state == ParticipantState.READY:
                        control.state = ParticipantState.PREPARING

        if not self.released:
            if stopping:
                drain_preparing(explicit_only=True)
            else:
                for slot, control in self.controls.items():
                    poll(slot, control)
        inspected = True
        if self.started_slots and (at_deadline or inspect_now or time.monotonic() >= self.next_inspect):
            names = [self.names[slot + 1] for slot in self.started_slots]
            try:
                try:
                    output = (docker('inspect', *names, timeout=2.) if at_deadline or inspect_now
                              else self.docker('inspect', *names))
                finally:
                    # An explicit PREPARE failure can arrive even when Docker inspection fails.
                    drain_preparing(explicit_only=stopping)
                records = json.loads(output)
                for slot, record in zip(self.started_slots, records, strict=True):
                    state = record['State']
                    if not state['Running'] and state['OOMKilled']:
                        self.states[slot] = ParticipantState.FAILED
                        self.failures[slot] = {'slot': slot, 'phase': self.phase, 'reason': 'oom'}
                        errors.append(PreparationError('participant_exited', slot))
                    elif not state['Running'] and not self.released and slot not in self.failures:
                        self.states[slot] = ParticipantState.FAILED
                        errors.append(PreparationError('participant_exited', slot))
            except (OSError, RuntimeError, subprocess.TimeoutExpired, ValueError, KeyError) as exc:
                self.container_state_error = type(exc).__name__
                inspected = False
            self.next_inspect = time.monotonic() + .25
        expired = at_deadline or time.monotonic() >= self.deadline
        if self.phase == 'prepare' and expired and not stopping:
            # Docker inspection may have blocked across the deadline. Drain the
            # same channels again before attributing a timeout to either slot.
            for slot, peer in connected.items():
                control = self.controls[slot]
                if self.states[slot] == ParticipantState.PREPARING and control.peer is peer:
                    poll(slot, control)
            pending = [slot for slot in self.controls if self.states[slot] == ParticipantState.PREPARING]
            if (self.directory / 'run.requested').exists():
                # A missing PREPARE connection can also be an operator-side
                # socket or UID mapping problem. A connected peer got PREPARE.
                uncertain_exit = any(error.reason in ('participant_disconnected', 'participant_exited')
                                     and error.slot not in self.failures for error in errors)
                can_attribute_timeout = inspected and not readiness_unverified and not uncertain_exit
                late = [slot for slot in pending if can_attribute_timeout and slot in connected
                        and self.controls[slot].peer is connected[slot]]
                for slot in late:
                    self.record_failure(slot, 'prepare_timeout')
                if pending:
                    errors.append(PreparationError('prepare_timeout', late[0] if len(late) == 1 else None))
            elif not errors:
                errors.append(PreparationError('prepare_timeout' if pending else 'start_not_requested'))
        if expired and not errors:
            errors.append(PreparationError(self.timeout_reason))
        if previous != self.states:
            self.publish()
        if errors:
            raise errors[0]

    def wait(self, predicate, *, server=False):
        while True:
            if self.competition:
                if server and (self.output_dir / 'result.json').exists():
                    self.check_competition(inspect_now=True)
                    raise PreparationError('startup_failed')
                self.check_competition(at_deadline=time.monotonic() >= self.deadline)
            else:
                self.check()
            if predicate():
                return
            if server and (self.output_dir / 'result.json').exists():
                raise PreparationError('startup_failed')
            if server:
                try:
                    running = json.loads(self.docker('inspect', self.names[0]))[0]['State']['Running']
                except (OSError, RuntimeError, subprocess.TimeoutExpired, ValueError, IndexError, KeyError) as exc:
                    if not self.competition:
                        raise
                    self.container_state_error = type(exc).__name__
                else:
                    if not running:
                        if self.competition:
                            self.check_competition(inspect_now=True)
                        raise PreparationError('startup_failed')
            time.sleep(.05)

    def await_run(self, startup_seconds, endpoints=None):
        atomic_json(self.directory / 'prepared.json', endpoints or {})
        self.wait(lambda: all(self.states[slot] == ParticipantState.READY for slot in self.controls)
                  and (self.directory / 'run.requested').exists())
        if self.competition:
            atomic_json(self.output_dir / 'preparation.json', {'deadline': self.deadline})
        else:
            self.deadline = time.monotonic() + startup_seconds
        self.timeout_reason = 'startup_timeout'
        atomic_json(self.directory / 'starting.json', {})

    def await_reset(self, container_ids):
        self.wait(lambda: (self.output_dir / 'listening').exists(), server=True)
        for control in self.controls.values():
            control.start()
        for slot in self.policy.legacy_slots:
            self.docker('start', container_ids[slot])
            self.started_slots.append(slot)
        self.released = True
        self.wait(lambda: (self.output_dir / 'reset').exists(), server=True)
        self.next_inspect = 0.
        if self.competition:
            self.check_competition(at_deadline=time.monotonic() >= self.deadline)
        else:
            self.check()
        for slot in self.policy.legacy_slots:
            self.states[slot] = ParticipantState.READY
        self.publish()


def container_memory_peak(pid: int) -> int | None:
    if pid <= 0:
        return None
    try:
        cgroups = Path(f'/proc/{pid}/cgroup').read_text().splitlines()
        group = next(line[3:] for line in cgroups if line.startswith('0::'))
        if group == '/':
            return None
        return int((Path('/sys/fs/cgroup') / group.lstrip('/') / 'memory.peak').read_text())
    except (OSError, StopIteration, ValueError):
        return None


def read_server_result(output_dir, *, competition=False):
    # Only the trusted server has this writable, private output directory.
    output = output_dir / 'result.json'
    info = output.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_size > 1024**2:
        raise RuntimeError('invalid server result file')
    result = json.loads(output.read_text())
    if not isinstance(result, dict):
        raise ValueError('expected a server result object')
    if not competition:
        return result
    if game_completed(result):
        finished_at = result.get('completed_at')
        start = (output_dir / 'start').read_text()
        if not start:
            raise ValueError('legacy start marker has no competition deadline')
        deadline = json.loads(start)['wall_deadline']
        if (type(finished_at) not in (int, float) or not math.isfinite(finished_at)
                or type(deadline) not in (int, float) or not math.isfinite(deadline)):
            raise ValueError('invalid competition completion time or deadline')
        if finished_at > deadline:
            result.update(completed=False, reason='wall_timeout', winner_slot=None)
            result['execution']['game_completed'] = False
    diagnostics = output_dir / 'finish.json'
    try:
        finish = json.loads(diagnostics.read_text())
        if not isinstance(finish, dict):
            raise ValueError('expected Server finish diagnostics')
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as exc:
        result.setdefault('cleanup', {}).setdefault('errors', {})['finish_diagnostics'] = type(exc).__name__
    else:
        for key in ('cleanup', 'resources', 'elapsed_seconds', 'pacing', 'recording', 'reproducibility'):
            if key in finish:
                result[key] = finish[key]
        if not result.get('failure'):
            result['failure'] = finish.get('failure')
        if result.get('competition') is not None and 'pending_action_slots' in finish:
            result['competition']['pending_action_slots'] = finish['pending_action_slots']
        if finish.get('error'):
            result.setdefault('cleanup', {}).setdefault('errors', {})['finish'] = finish['error']
    return result


def game_completed(result):
    return (result.get('execution') or {}).get('game_completed') is True


def checkpoint_competition_result(directory, match, policy):
    """Reconcile the Server's checkpoint with the worker result before resource removal."""
    from vizdoom_battle.results import formal_result

    output = directory / 'resources/results'
    server_path = output / 'result.json'
    worker_path = directory / 'result.json'
    try:
        try:
            previous = json.loads(worker_path.read_text())
        except FileNotFoundError:
            previous = {}
        if not isinstance(previous, dict):
            raise ValueError('expected a worker result object')
        try:
            if not stat.S_ISDIR(output.lstat().st_mode):
                raise ValueError('invalid server results directory')
            server_path.lstat()
        except FileNotFoundError:
            return
        checkpoint = read_server_result(output, competition=True)
        execution = checkpoint.get('execution')
        if execution is None and checkpoint.get('completed') is False:
            return  # The Server can fail before constructing a MatchController.
        if (not isinstance(execution, dict) or type(execution.get('match_started')) is not bool
                or type(execution.get('game_completed')) is not bool
                or not isinstance(execution.get('participant_failures'), list)
                or checkpoint.get('completed') is not execution['game_completed']):
            raise ValueError('invalid competition execution evidence')
        failures = execution['participant_failures']
        if (execution['game_completed'] and (not execution['match_started'] or failures)
                or any(not isinstance(failure, dict) or type(failure.get('slot')) is not int
                       or failure['slot'] not in (0, 1) or failure.get('phase') not in ('prepare', 'startup', 'running')
                       or (failure['phase'] == 'running' and not execution['match_started'])
                       or not isinstance(failure.get('reason'), str) or not failure['reason'] for failure in failures)):
            raise ValueError('invalid competition participant evidence')
        if (checkpoint['match_id'] != match.match_id or checkpoint['seed'] != match.seed
                or checkpoint['profile_id'] != match.game_profile.id
                or checkpoint['profile_version'] != match.game_profile.version
                or checkpoint['participants'] != [p.id for p in match.participants]):
            raise ValueError('server result belongs to a different match')
        if game_completed(previous):
            keys = ('completed', 'reason', 'winner_slot', 'stats', 'game_tics', 'decisions', 'completed_at')
            if any(previous.get(key) != checkpoint.get(key) for key in keys):
                raise ValueError('worker and server completion evidence disagree')
            checkpoint = {**previous, **checkpoint}
        runtime = previous.get('runtime') or {}
        if 'resolved_images' not in runtime:
            try:
                runtime['resolved_images'] = json.loads((output.parent / 'images.json').read_text())
            except FileNotFoundError:
                if game_completed(checkpoint):
                    raise
                # Older aborted runs may predate the image manifest.
                runtime['resolved_images'] = []
        runtime.setdefault('policy', policy.model_dump())
        runtime.setdefault('wall_limit_seconds', policy.wall_limit(resolve_match(match)))
        if not game_completed(checkpoint):
            observed = previous.get('execution') or {}
            failures = {failure['slot']: failure for failure in execution['participant_failures']}
            failures.update({failure['slot']: failure for failure in observed.get('participant_failures', [])})
            checkpoint = {**checkpoint, **previous, 'execution': {
                'match_started': execution['match_started'] or bool(observed.get('match_started')),
                'game_completed': False, 'participant_failures': [failures[slot] for slot in sorted(failures)],
            }}
        checkpoint['runtime'] = runtime
        formal_result(match, checkpoint)
        atomic_json(worker_path, checkpoint)
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise RecoveryUnverified(directory, 'result', [server_path, worker_path]) from exc


def checkpoint_competition_start(directory):
    """Preserve the Server's start marker after final result reconciliation and before deleting resources."""
    path = directory / 'result.json'
    running = directory / 'resources/results/running'
    try:
        try:
            result = json.loads(path.read_text())
        except FileNotFoundError:
            result = {'completed': False, 'reason': 'orchestrator_restart', 'failure_class': 'interrupted'}
        execution = result.get('execution') or {}
        if execution.get('match_started') is True:
            return
        try:
            mode = running.lstat().st_mode
        except FileNotFoundError:
            return
        if not stat.S_ISREG(mode):
            return
        if result.get('completed') or execution.get('game_completed'):
            raise ValueError('inconsistent competition completion evidence')
        result['execution'] = {'match_started': True, 'game_completed': False,
                               'participant_failures': execution.get('participant_failures', [])}
        atomic_json(path, result)
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        raise RecoveryUnverified(directory, 'result', [path, running]) from exc


def checkpoint_prestart_oom(directory, labels, states):
    """Save verified OOM state while the corresponding containers still exist."""
    runtime = labels[RUNTIME]
    slots = [slot for slot, role in enumerate(('a', 'b'))
             if (state := states.get(f'{runtime}-{role}')) and state['OOMKilled'] and not state['Running']]
    running = directory / 'resources/results/running'
    if not slots or running.exists():
        return
    path = directory / 'result.json'
    try:
        try:
            result = json.loads(path.read_text())
        except FileNotFoundError:
            result = {'completed': False, 'reason': 'participant_exited', 'failure_class': 'oom'}
        execution = result.get('execution') or {}
        if game_completed(result) or execution.get('match_started') or execution.get('participant_failures'):
            return
        phase = 'startup' if (directory / 'starting.json').exists() else 'prepare'
        images = directory / 'resources/images.json'
        if not result.get('runtime') and images.is_file():
            result['runtime'] = {'resolved_images': json.loads(images.read_text())}
        result['execution'] = {'match_started': False, 'game_completed': False,
                               'participant_failures': [{'slot': slot, 'phase': phase, 'reason': 'oom'}
                                                        for slot in slots]}
        atomic_json(path, result)
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        raise RecoveryUnverified(directory, 'result', [path]) from exc


def fail_cleanup(result, reason):
    completed = game_completed(result)
    if result.get('execution') and not completed:
        cleanup = result.get('cleanup') or {}
        cleanup.setdefault('errors', {})['runtime'] = reason
        result['cleanup'] = cleanup
        result['failure_class'] = result.get('failure_class') or reason
        return
    result['failure_class'] = reason
    if not completed:
        result.update(completed=False, reason=reason, winner_slot=None)


def run_match(match, assets, server_image, *, policy=None, agent_commands=None, on_started=None,
              state_dir=None, web_human_socket=None, prepared_images=None, preparation: PreparationPolicy | None = None,
              human_launch: HumanLaunch | None = None):
    """Images and Web Human IPC are trusted host inputs. Agent commands are an operator-only test hook."""
    policy = policy or SandboxPolicy()
    profile = resolve_match(match)
    competition = profile == COMPETITION_AI_VS_AI
    if (match.sandbox_policy.id, match.sandbox_policy.version) != (policy.id, policy.version):
        raise ValueError('unknown SandboxPolicy reference')
    wall_limit = policy.wall_limit(profile)
    if policy.wall_buffer_seconds is not None and preparation is None:
        raise ValueError('a calculated wall limit requires separate preparation')
    if profile.pacing == 'realtime' and wall_limit < profile.rules.episode_timeout / profile.rules.ticrate + 60:
        raise ValueError('Realtime wall_seconds requires nominal match duration plus 60 seconds')
    if human_launch is None:
        validate_web_human_socket(match, web_human_socket)
    elif (not match.human_slots or profile.decision_interval != 1 or preparation is None
          or preparation.legacy_slots or prepared_images is None or web_human_socket is not None):
        raise ValueError('container Human requires prepared images and synchronized start')
    if preparation is not None and (state_dir is None or web_human_socket is not None):
        raise ValueError('synchronized start requires an owned job directory and container participants')
    if web_human_socket is not None:
        if profile.decision_interval != 1:
            raise ValueError('Web Human Agent requires K=1')
        from vizdoom_battle.web_human_agent import validate_gateway_endpoint
        validate_gateway_endpoint(Path(web_human_socket))
    info = json.loads(docker('info', '--format', '{{json .}}'))
    if (not info.get('MemoryLimit') or not info.get('PidsLimit') or not info.get('CpuCfsQuota')
            or not any('seccomp' in s and 'unconfined' not in s for s in info['SecurityOptions'])):
        raise RuntimeError('Docker resource limits/default seccomp unavailable')
    # Resolve tags once: an image must not change between verification and execution.
    images = resolve_images(match, server_image) if prepared_images is None else prepared_images
    token = uuid.uuid4().hex
    labels = {RUNTIME: f'vz-{token}-server', MATCH: match.match_id, OWNER: token}
    if state_dir is not None:
        state_dir = Path(state_dir)
        if state_dir.parent.name == 'jobs' or os.path.lexists(state_dir / 'request.json'):
            labels = job_ownership(state_dir)
        else:
            # The standalone validation drivers supply a run-specific runtime name.
            labels.update(json.loads((state_dir / 'ownership.json').read_text())['labels'])
            if set(labels) != {OWNER, MATCH, RUNTIME} or labels[MATCH] != match.match_id or any(
                    not isinstance(label, str) or not label for label in labels.values()):
                raise ValueError('invalid standalone container ownership')
    names = [labels['vizdoom.runtime'], *(labels['vizdoom.runtime'] + '-' + role for role in ('a', 'b'))]
    managed_competition = competition and state_dir is not None and state_dir.parent.name == 'jobs'
    human_slots = match.human_slots if human_launch else ()
    container_participants = [p for p in match.participants if p.kind == 'ai' or human_launch]
    active_names = [names[0], *(names[p.slot + 1] for p in container_participants)]
    owned = []
    human = None
    human_log = None
    telemetry = None
    result = {'completed': False, 'reason': 'runtime_error'}
    evidence = []
    observed_states = {}
    running_oom_slots = set()
    agent_memory_peaks = {}
    prepared_at = running_at = None
    started = time.monotonic()
    def interrupted(signum, frame):
        raise _MatchInterrupted(f'signal {signum}')
    previous = {s: signal.signal(s, interrupted) for s in (signal.SIGTERM, signal.SIGINT)}
    temporary = tempfile.TemporaryDirectory(prefix='vz-', dir='/tmp') if state_dir is None else None
    resource_root = Path(temporary.name) if temporary else state_dir / 'resources'
    creation_state = state_dir if state_dir is not None else resource_root
    output_dir = resource_root / 'results'
    sync = None
    try:
        root = resource_root
        root.mkdir(mode=0o700, exist_ok=True)
        roots = [root / str(i) for i in (0, 1)]
        for path in roots:
            path.mkdir(mode=0o700)
        config = root / 'match.json'
        config.write_text(match.model_dump_json())
        output_dir.mkdir(mode=0o700)
        if competition:
            atomic_json(root / 'images.json', images)
            if preparation is None:
                atomic_json(output_dir / 'start', {'wall_deadline': started + wall_limit})
        if preparation is not None:
            sync = _SynchronizedStart(state_dir, preparation, names, output_dir, competition=competition)
            sync.publish()
        uid = os.getuid()
        if uid == 0:
            raise ValueError('run the host runtime as a non-root user')
        def create(index, flags, mounts, command, user, group, *, container_policy=policy):
            owned.append(names[index])
            args = ['--pull', 'never', '--name', names[index],
                    *[part for key, value in labels.items() for part in ('--label', f'{key}={value}')],
                    *flags]
            if index > 0 and index - 1 in (agent_commands or {}):
                args += ['--entrypoint', 'python']
            for source, target, writable in mounts:
                args += ['--mount', f'type=bind,src={source},dst={target},readonly={str(not writable).lower()}']
            args += [images[index], *command]
            try:
                container_id = create_container(creation_state, names[index], args,
                                                timeout=sync.remaining() if sync else 30)
            except subprocess.TimeoutExpired:
                if sync:
                    sync.remaining()
                raise
            record = json.loads(sync.docker('inspect', container_id))[0] if sync else inspect(container_id)
            if record['Id'] != container_id or record['Name'] != '/' + names[index] or any(
                    (record['Config'].get('Labels') or {}).get(key) != value for key, value in labels.items()):
                raise RuntimeError('created container ownership mismatch')
            verify(record, container_policy, user, group, mounts, server=index == 0)
            evidence.append(record)
            return record['Id']
        mounts = [(str(roots[i]), f'/channels/{i}', True) for i in (0, 1)]
        mounts += [(str(config), '/config/match.json', False), (str(assets.resolve()), '/assets', False),
                   (str(output_dir), '/results', True)]
        def create_server():
            command = ['-m', 'vizdoom_battle.container_entry', '--startup-timeout',
                       str(policy.startup_seconds if sync else min(policy.startup_seconds, wall_limit))]
            if policy.action_seconds is not None:
                command.extend(['--action-timeout', str(policy.action_seconds)])
            if sync:
                command.append('--synchronized-start')
            return create(0, policy.flags(uid, os.getgid(), server=True) +
                          ['--group-add', '22001', '--group-add', '22002'], mounts, command, uid, os.getgid())

        if not sync:
            server_id = create_server()

        def configure_ai(slot):
            client_timeout = policy.startup_seconds + 40
            if competition and preparation:
                client_timeout = max(client_timeout, preparation.seconds)
            command = (agent_commands or {}).get(slot, [
                '--socket', '/run/vizdoom/uds/agent.sock',
                '--match-id', match.match_id, '--slot', str(slot), '--seed', str(match.seed + slot),
                '--profile', match.game_profile.id, '--profile-version', match.game_profile.version,
                # Clientの受信待ちは相手の準備とEngine起動も含む。
                # Serverの接続と行動の期限はそれぞれ独立している。
                '--timeout', str(client_timeout)])
            return policy, command, []

        def configure_human(slot):
            directory = human_directory(root, slot)
            directory.mkdir(mode=0o700)
            agent_mounts = []
            for part in ('web', 'join'):
                path = directory / part
                path.mkdir()
                path.chmod(0o777)  # Private host parent and a mount dedicated to this container.
                agent_mounts.append((str(path), f'/{part}', True))
            command = ['--socket', '/run/vizdoom/uds/agent.sock', '--web-socket', '/web/web.sock',
                       '--join-socket', '/join/join.sock', '--match-id', match.match_id, '--slot', str(slot),
                       '--origin', human_launch.origin, '--trusted-uid', str(uid),
                       '--profile', profile.id, '--profile-version', profile.version, '--timeout', '60',
                       '--prepare-seconds', str(human_launch.prepare_seconds),
                       '--startup-seconds', str(policy.startup_seconds),
                       '--invite-seconds', str(human_launch.prepare_seconds),
                       '--session-seconds', str(human_launch.session_seconds), '--owned-web']
            return SandboxPolicy(memory=512 * 1024**2, pids=64), command, agent_mounts

        launchers = {'ai': configure_ai, 'human': configure_human}
        container_ids = {}
        for participant in container_participants:
            slot = participant.slot
            user, group = 21001 + slot, 22001 + slot
            control_mounts, env = sync.mounts(slot, root) if sync else ([], [])
            agent_policy, command, extra_mounts = launchers[participant.kind](slot)
            agent_mounts = [(str(roots[slot]), '/run/vizdoom', False), *control_mounts, *extra_mounts]
            container_ids[slot] = create(slot + 1, agent_policy.flags(user, group) + env,
                                         agent_mounts, command, user, group, container_policy=agent_policy)
        if sync:
            if competition:
                # Docker creation has a separate setup limit. All Agent work after
                # the first start uses this one shared preparation budget.
                sync.deadline = time.monotonic() + preparation.seconds
            for slot in sync.controls:
                sync.docker('start', container_ids[slot])
                sync.started_slots.append(slot)
            prepared_endpoints = None
            if human_launch:
                sync.wait(lambda: sockets_ready(state_dir, human_slots))
                prepared_endpoints = {'human_containers': {slot: container_ids[slot] for slot in human_slots}}
            sync.await_run(policy.startup_seconds, prepared_endpoints)
            prepared_at = time.monotonic()
            server_id = create_server()
            sync.check()
            sync.docker('start', server_id)
            sync.await_reset(container_ids)
        else:
            docker('start', server_id)
            deadline = started + wall_limit
            while not docker('exec', names[0], 'python', '-c',
                             "from pathlib import Path; print(Path('/tmp/ready').exists())") == 'True':
                if time.monotonic() >= deadline:
                    raise TimeoutError('server startup deadline')
                if not inspect(names[0])['State']['Running']:
                    raise RuntimeError('server exited before ready')
                time.sleep(.05)
            for container_id in container_ids.values():
                docker('start', container_id)
        if web_human_socket is not None:
            telemetry = root / 'human.json'
            human_log = (root / 'human.log').open('w+')
            human = subprocess.Popen([
                sys.executable, '-m', 'vizdoom_battle.web_human_agent',
                '--parent-pid', str(os.getpid()), '--gateway-socket', str(web_human_socket),
                '--gateway-timeout', str(min(policy.startup_seconds, wall_limit)),
                '--socket', str(roots[1] / 'uds/agent.sock'),
                '--match-id', match.match_id, '--profile', profile.id,
                '--profile-version', profile.version, '--slot', '1',
                '--telemetry', str(telemetry), '--timeout', str(policy.startup_seconds + 40)],
                stdout=human_log, stderr=human_log)
            if state_dir is not None:
                atomic_json(state_dir / 'human-process.json', process_identity(human.pid))
        if on_started:
            on_started(active_names)
        if sync:
            if competition:
                sync.check_competition(at_deadline=time.monotonic() >= sync.deadline, inspect_now=True)
            running_at = time.monotonic()
            deadline = running_at + wall_limit
            if competition:
                atomic_json(output_dir / 'start', {'wall_deadline': deadline})
            else:
                (output_dir / 'start').touch()
        while True:
            remaining = deadline - time.monotonic()
            if sync and remaining <= 0:
                raise TimeoutError('match wall deadline')
            try:
                if human_launch or competition or policy.action_seconds is not None:
                    records = json.loads(docker('inspect', *active_names,
                                                timeout=min(30., remaining) if sync else 30.))
                    state, *agents = records
                    observed_states = {record['Name'].lstrip('/'): record['State'] for record in records}
                    if competition and not (output_dir / 'result.json').exists():
                        for slot, name in enumerate(names[1:]):
                            if observed_states[name]['OOMKilled'] and not observed_states[name]['Running']:
                                if sync and not (output_dir / 'running').exists():
                                    sync.record_failure(slot, 'oom')
                                else:
                                    running_oom_slots.add(slot)
                    if policy.action_seconds is not None:
                        for participant, record in zip(container_participants, agents):
                            peak = container_memory_peak(record['State']['Pid'])
                            if peak is not None:
                                slot = str(participant.slot)
                                agent_memory_peaks[slot] = max(peak, agent_memory_peaks.get(slot, 0))
                else:
                    state = inspect(names[0], timeout=min(30., remaining)) if sync else inspect(names[0])
            except subprocess.TimeoutExpired as exc:
                if sync and time.monotonic() >= deadline:
                    raise TimeoutError('match wall deadline') from exc
                raise
            if not state['State']['Running']:
                break
            if human_launch:
                failures = [(slot, record['State']) for slot, record in enumerate(agents)
                            if not record['State']['Running'] and record['State']['ExitCode'] != 0]
                if failures:
                    # A killed Agent can cause its peer to exit on Game I/O EOF in the same poll.
                    slot, _ = max(failures, key=lambda item: (item[1]['OOMKilled'], item[1]['ExitCode']))
                    raise PreparationError('agent_crash', slot)
            if time.monotonic() >= deadline:
                raise TimeoutError('match wall deadline')
            time.sleep(.1)
        # Allow normal Agent shutdown after MATCH_END before examining exit status.
        agent_deadline = min(deadline, time.monotonic() + 2)

        human_finished_files = {
            names[slot + 1]: human_directory(root, slot) / 'join/complete' for slot in human_slots
        }

        def human_finished(name):
            return name in human_finished_files and human_finished_files[name].is_file()

        def agents_finishing():
            return any(not human_finished(name) and inspect(name)['State']['Running'] for name in active_names[1:])

        while time.monotonic() < agent_deadline and agents_finishing():
            time.sleep(.05)
        if human_launch and not (output_dir / 'result.json').exists() and state['State']['ExitCode'] != 0:
            raise PreparationError('server_crash')
        result = read_server_result(output_dir, competition=competition)
        pending_slots = (result.get('competition') or {}).get('pending_action_slots', [])
        finish_failure = result.get('failure') or {}
        # A healthy Agent may still be computing an expired action when the game ends.
        # It is eligible for normal cleanup if the server could send MATCH_END.
        finishing_expired = {names[slot + 1] for slot in pending_slots if slot != finish_failure.get('slot')}
        for name in active_names:
            state = inspect(name)['State']
            observed_states[name] = state
            if (state['OOMKilled'] or state['ExitCode'] != 0
                    or (state['Running'] and not human_finished(name) and name not in finishing_expired)):
                if not game_completed(result):
                    result.update(completed=False, winner_slot=None)
                    if result['reason'] in ('time_limit', 'frag_limit', 'episode_end'):
                        result['reason'] = 'container_error'
                else:
                    result['container_finish_error'] = True
    except PreparationError as exc:
        if exc.slot is not None:
            sync.states[exc.slot] = ParticipantState.FAILED
        result = {'completed': False, 'reason': exc.reason,
                  'failure': {'phase': 'running' if exc.reason in ('agent_crash', 'server_crash') else
                              ('prepare' if sync.timeout_reason == 'prepare_timeout' else 'startup'),
                              'slot': exc.slot, 'type': exc.reason}}
        if (exc.reason == 'startup_failed' or competition) and (output_dir / 'result.json').exists():
            try:
                startup = read_server_result(output_dir, competition=competition)
            except (OSError, RuntimeError, ValueError, KeyError, TypeError, AttributeError) as read_error:
                if not competition:
                    raise
                result['monitoring_error'] = type(read_error).__name__
            else:
                result['cleanup'] = startup.get('cleanup')
                if competition:
                    result['execution'] = startup.get('execution')
                elif startup.get('reason') == 'cleanup_error':
                    result['reason'] = 'cleanup_error'
                if startup.get('failure') and (not competition or exc.slot is None):
                    result['failure'].update(startup['failure'], phase='startup')
                    slot = result['failure'].get('slot')
                    if slot is not None:
                        sync.states[slot] = ParticipantState.FAILED
    except Exception as exc:
        diagnostic = {'error': 'InterruptedError' if isinstance(exc, _MatchInterrupted)
                      else type(exc).__name__, 'detail': str(exc)[:1000]}
        checkpoint_recovered = False
        if competition and (output_dir / 'result.json').exists():
            try:
                checkpoint = read_server_result(output_dir, competition=True)
            except (OSError, RuntimeError, ValueError, KeyError, TypeError, AttributeError):
                pass
            else:
                if not result.get('failure') or game_completed(checkpoint):
                    result = checkpoint
                checkpoint_recovered = True
        for key, value in diagnostic.items():
            result.setdefault(key, value)
        if competition:
            result['monitoring_error'] = diagnostic['error']
        if game_completed(result):
            result['container_finish_error'] = True
        elif not checkpoint_recovered:
            result.update(completed=False, winner_slot=None,
                          reason='wall_timeout' if isinstance(exc, TimeoutError) else 'runtime_error')
    finally:
        # Ignore a second termination signal during bounded cleanup.
        for s in previous:
            signal.signal(s, signal.SIG_IGN)
        if competition:
            if sync and sync.started_slots and not (output_dir / 'running').exists():
                try:
                    # Teardown can confirm OOM, but readiness polled now cannot
                    # establish which peers met the preparation deadline.
                    sync.check_competition(inspect_now=True, stopping=True)
                except PreparationError:
                    pass  # Keep the primary failure while collecting pre-start OOM evidence.
                except OSError as exc:
                    result['participant_state_error'] = type(exc).__name__
            execution = result.get('execution') or {
                'match_started': (output_dir / 'running').exists(),
                'game_completed': False, 'participant_failures': []}
            if not execution['game_completed']:
                failures = {failure['slot']: failure for failure in execution['participant_failures']}
                if sync:
                    failures.update(sync.failures)
                for slot in running_oom_slots:
                    failures.setdefault(slot, {'slot': slot, 'phase': 'running', 'reason': 'oom'})
                # Later Docker state can corroborate the slot that already failed.
                # A bare exit or OOM after teardown began does not add a second slot.
                for slot, failure in failures.items():
                    if observed_states.get(names[slot + 1], {}).get('OOMKilled'):
                        failure['reason'] = 'oom'
                execution['participant_failures'] = [failures[slot] for slot in sorted(failures)]
            result['execution'] = execution
            if sync and sync.container_state_error:
                result['container_state_error'] = sync.container_state_error
        if sync:
            try:
                sync.close()
            except OSError as exc:
                result['participant_state_error'] = type(exc).__name__
        if human is not None:
            try:
                human.wait(timeout=2)
            except subprocess.TimeoutExpired:
                human.terminate()
                try:
                    human.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    human.kill()
                    human.wait(timeout=2)
            human_result = {'pid': human.pid, 'alive': human.poll() is None, 'exitcode': human.returncode}
            if telemetry.exists():
                try:
                    human_result.update(json.loads(telemetry.read_text()))
                except (OSError, ValueError):
                    human_result['telemetry_error'] = True
            if human_log is not None:
                human_log.seek(0)
                human_result['log_tail'] = human_log.read()[-3000:]
                human_log.close()
            result['human'] = human_result
            if human.returncode != 0 and result.get('completed'):
                result.update(completed=False, reason='human_error', winner_slot=None)
        states, logs, remaining = {}, {}, []
        filesystem_remaining = []
        # The parent revokes Human ingress and fences the competition worker
        # before recovering the Server's final checkpoint and removing files.
        if human_launch is None and not managed_competition:
            try:
                with creation_lock(creation_state):
                    confirm_creation(creation_state, labels)
                    states, logs, remaining = cleanup_containers(labels)
            except RecoveryUnverified as exc:
                remaining = ['unverified']
                result['cleanup_detail'] = str(exc)
            except Exception as exc:
                remaining = list(owned) or ['unverified']
                result['cleanup_detail'] = str(exc)[:1000]
            history_error = result_error = False
            if competition and not remaining:
                try:
                    (output_dir / 'result.json').lstat()
                except FileNotFoundError:
                    pass
                except OSError as exc:
                    result_error = True
                    result['cleanup_detail'] = str(exc)[:1000]
                else:
                    try:
                        checkpoint = read_server_result(output_dir, competition=True)
                        if game_completed(checkpoint) and not game_completed(result):
                            result.update(checkpoint)
                    except (OSError, RuntimeError, ValueError, KeyError, TypeError, AttributeError) as exc:
                        result_error = True
                        result['cleanup_detail'] = str(exc)[:1000]
            try:
                recovered = recover_history(resource_root / 'results/recordings/history.jsonl',
                    (Path(state_dir) / 'recordings' if state_dir else Path.cwd()) / match.recording.directory /
                    match.match_id / 'history.jsonl', match.recording.max_bytes) if not remaining else None
                if recovered:
                    if state_dir is not None:
                        checkpoint_recording(state_dir, recovered, states=states, logs=logs)
                    result.setdefault('recording', {}).update(**recovered, partial=not result.get('completed', False))
            except (OSError, ValueError) as exc:
                history_error = True
                result.setdefault('recording', {}).update(recovery_error=type(exc).__name__,
                                                          recovery_detail=str(exc)[:1000])
                fail_cleanup(result, 'recording_error')
            if remaining or history_error or result_error:
                filesystem_remaining.append(str(resource_root))
                if temporary:
                    temporary._finalizer.detach()
            else:
                try:
                    if temporary:
                        temporary.cleanup()
                    else:
                        shutil.rmtree(resource_root)
                except OSError as exc:
                    filesystem_remaining.append(str(resource_root))
                    result.setdefault('cleanup_detail', str(exc)[:1000])
        for s, handler in previous.items():
            signal.signal(s, handler)
        result['runtime'] = {'elapsed_seconds': round(time.monotonic() - started, 3),
                             'policy': policy.model_dump(), 'states': {**observed_states, **states},
                             'wall_limit_seconds': wall_limit,
                             'preparation_seconds': round(prepared_at - started, 3) if prepared_at else None,
                             'startup_seconds': round(running_at - prepared_at, 3) if running_at and prepared_at else None,
                             'agent_memory_peak_bytes': agent_memory_peaks,
                             'resolved_images': images,
                             'logs': logs,
                             'containers_remaining': remaining,
                             'filesystem_remaining': filesystem_remaining,
                             'configuration': [{
                                 'user': r['Config']['User'],
                                 'limits': {key: r['HostConfig'][key] for key in (
                                     'NetworkMode', 'IpcMode', 'ReadonlyRootfs', 'PidsLimit', 'Memory',
                                     'MemorySwap', 'NanoCpus', 'ShmSize', 'CapDrop', 'SecurityOpt', 'Tmpfs')},
                                 'mounts': [{'destination': m['Destination'], 'writable': m['RW']}
                                            for m in r['Mounts'] if m['Type'] == 'bind']
                             } for r in evidence],
                             'verified_containers': [r['Name'] for r in evidence],
                             'container_ids': [r['Id'] for r in evidence]}
        result['failure_class'] = (result.get('failure_class') or classify_failure(result, states or observed_states))
        if game_completed(result) and not result['failure_class']:
            engine_cleanup = result.get('cleanup') or {}
            if any(engine_cleanup.get(key) for key in ('errors', 'workers_alive', 'engines_alive', 'owned_ipc_remaining')):
                result['failure_class'] = 'cleanup_error'
            elif result.get('container_finish_error'):
                result['failure_class'] = 'container_error'
        if remaining or filesystem_remaining:
            fail_cleanup(result, 'cleanup_error')
    return result


def classify_failure(result, states):
    if result.get('reason') in ('participant_prepare_failed', 'participant_exited', 'participant_disconnected',
                               'participant_protocol_error', 'prepare_timeout', 'start_not_requested',
                               'startup_timeout', 'startup_failed', 'cleanup_error'):
        return result['reason']
    if any(state.get('OOMKilled') for state in states.values()):
        return 'oom'
    if any(name.endswith('-server') and not state.get('Running') and state.get('ExitCode', 0) != 0
           for name, state in states.items()):
        return 'server_crash'
    if result.get('reason') == 'wall_timeout':
        return 'wall_timeout'
    if result.get('error') == 'InterruptedError':
        return 'interrupted'
    # A healthy peer commonly exits with code 1 after the server closes on timeout.
    if result.get('reason') == 'setup_error' and result.get('error') == 'TimeoutError':
        return 'startup_timeout'
    if result.get('reason') == 'agent_timeout':
        return 'agent_timeout'
    if any(not name.endswith('-server') and state.get('ExitCode', 0) != 0 for name, state in states.items()):
        return 'agent_crash'
    if result.get('reason') == 'worker_timeout':
        return 'server_timeout'
    return None if result.get('completed') else result.get('reason', 'runtime_error')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--match', type=Path, required=True)
    parser.add_argument('--assets', type=Path, required=True)
    parser.add_argument('--server-image', required=True)
    parser.add_argument('--policy', type=Path)
    parser.add_argument('--web-human-socket', type=Path, help='deprecated Gateway socket for Human slot 1')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    policy = SandboxPolicy.model_validate_json(args.policy.read_text()) if args.policy else SandboxPolicy()
    result = run_match(MatchConfig.model_validate_json(args.match.read_text()), args.assets, args.server_image,
                       policy=policy, web_human_socket=args.web_human_socket)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2) + '\n')
    raise SystemExit(0 if result['completed'] else 1)


if __name__ == '__main__':
    main()

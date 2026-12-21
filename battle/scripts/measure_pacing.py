"""Issue #9: loopback-only containerで実Engine/公開UDSの固定行列を測定。

Human slotは自動入力fixture。GUI・キーボード入力は対象外。
"""

import argparse
from contextlib import ExitStack
from datetime import datetime, timezone
from hashlib import sha256
import json
import math
import multiprocessing as mp
from pathlib import Path
import platform
import tempfile
import time

from vizdoom_battle.agent_runner import AgentRunner, RandomAgent
from vizdoom_battle.agent_session import ServerSession
from vizdoom_battle.engine_workers import EngineWorkers
from vizdoom_battle.match_config import MatchConfig
from vizdoom_battle.match_controller import MatchController
from vizdoom_battle.pacing import Pacer
from vizdoom_battle.profiles import AI_VS_AI, HUMAN_VS_AI, AgentRequirements, GameProfile
from vizdoom_battle.protocol import HEADER
from vizdoom_battle.transport import AgentListener, Connection, connect


def atomic_json(path, value):
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value, indent=2) + '\n')
    temporary.replace(path)


def summary(values):
    ordered = sorted(values)
    return {'count': len(values), 'mean_ms': 1000 * sum(values) / len(values) if values else 0.,
            'p95_ms': 1000 * ordered[math.ceil(.95 * len(values)) - 1] if values else 0.,
            'max_ms': 1000 * max(values, default=0.)}


def cpu_seconds():
    fields = dict(line.split() for line in Path('/sys/fs/cgroup/cpu.stat').read_text().splitlines())
    return int(fields['usage_usec']) / 1e6


class MeasuredPacer(Pacer):
    def start(self):
        self.cpu_start = cpu_seconds()
        super().start()

    def snapshot(self):
        result = super().snapshot()
        cpu = cpu_seconds() - self.cpu_start if self.started is not None else 0.
        result['cpu_seconds'] = cpu
        result['cpu_percent_one_core'] = 100 * cpu / result['elapsed_seconds'] if result['elapsed_seconds'] else 0.
        return result


class CountedConnection(Connection):
    sent = 0
    received = 0

    def send(self, message):
        super().send(message)
        self.sent += HEADER.size + len(message.payload)

    def receive(self):
        message = super().receive()
        self.received += HEADER.size + len(message.payload)
        return message


class MeasuredSession(ServerSession):
    def __init__(self, *args):
        super().__init__(*args)
        self.exchange_times, self.apply_times = [], []
        self.sent = self.received = 0
        self.exchange_started = None
        self.pending = False

    def exchange(self, observation):
        connection = self.connection
        before = connection.sent, connection.received
        self.exchange_started = time.monotonic()
        result = super().exchange(observation)
        self.exchange_times.append(time.monotonic() - self.exchange_started)
        self.sent += connection.sent - before[0]
        self.received += connection.received - before[1]
        self.pending = True
        return result


class MeasuredEngines(EngineWorkers):
    def advance(self, *args):
        result = super().advance(*args)
        now = time.monotonic()
        for session in self.sessions:
            if session.pending:
                session.apply_times.append(now - session.exchange_started)
                session.pending = False
        return result


class FixtureAgent(RandomAgent):
    def __init__(self, seed, delay):
        super().__init__(seed)
        self.delay = delay

    def act(self, observation):
        if self.delay:
            time.sleep(self.delay)
        return super().act(observation)


def fixture(path, match_id, io, seed, delay):
    requirements = AgentRequirements(agent_profile_id='pacing-fixture', agent_profile_version='1.0.0', required_io=io)
    AgentRunner(connect(path, 30), match_id, requirements, FixtureAgent(seed, delay)).run()


def case_profile(layout, mode, interval, ticks):
    base = HUMAN_VS_AI if layout == 'mixed' else AI_VS_AI
    data = base.model_dump(mode='json')
    data.update(id=f'measure-{layout}-{mode}-k{interval}', pacing=mode, decision_interval=interval)
    data['rules']['episode_timeout'] = ticks
    if layout == 'high':
        for player in data['players']:
            player['rendering']['image'].update(width=640, height=480)
    return GameProfile.model_validate(data)


def measure(profile, assets, delay=0., agent_timeout=2.):
    match = MatchConfig.model_validate({
        'match_id': profile.id, 'game_profile': {'id': profile.id, 'version': profile.version}, 'seed': 42,
        'participants': [{'slot': p.slot, 'id': f'fixture-{p.slot}', 'kind': p.kind,
                          'image': 'fixture/random:1' if p.kind == 'ai' else None} for p in profile.players],
        'sandbox_policy': {'id': 'measurement-only', 'version': '1.0.0'}})
    processes, sessions = [], []
    engines = MeasuredEngines(profile, assets, 42)
    try:
        with tempfile.TemporaryDirectory(prefix='vz-pacing-') as root, ExitStack() as stack:
            listeners = [stack.enter_context(AgentListener(Path(root) / str(slot), max(5., agent_timeout))) for slot in (0, 1)]
            for slot, listener in enumerate(listeners):
                process = mp.get_context('spawn').Process(target=fixture, args=(
                    listener.path, match.match_id, profile.io_for(slot), 42 + slot, delay if slot == 1 else 0.))
                process.start()
                processes.append(process)
            for slot, listener in enumerate(listeners):
                connection = listener.accept()
                counted = CountedConnection(connection.socket, agent_timeout)
                sessions.append(MeasuredSession(counted, match.match_id, profile, slot))
            engines.sessions = sessions
            result = MatchController(match, profile, tuple(sessions), engines,
                                     MeasuredPacer(profile.pacing, 35)).run().to_payload()
    finally:
        for session in sessions:
            session.close()
        engines.close()
        for process in processes:
            process.join(2)
            if process.is_alive():
                process.terminate()
                process.join(1)
            if process.is_alive():
                process.kill()
                process.join(1)
    result['cleanup']['agents_alive'] = [p.pid for p in processes if p.is_alive()]
    result['cleanup']['agent_exitcodes'] = [p.exitcode for p in processes]
    result['profile'] = profile.model_dump(mode='json')
    result['profile_sha256'] = sha256(profile.model_dump_json().encode()).hexdigest()
    result['io_fingerprints'] = [profile.io_for(slot).fingerprint for slot in (0, 1)]
    result['fixture_delay_seconds'] = delay
    result['agent_timeout_seconds'] = agent_timeout
    elapsed = result['pacing']['elapsed_seconds']
    result['connections'] = [{'slot': s.slot, 'observation_bytes': s.sent, 'action_bytes': s.received,
                              'bytes_per_second': (s.sent + s.received) / elapsed,
                              'exchange': summary(s.exchange_times), 'observation_to_applied': summary(s.apply_times)}
                             for s in sessions]
    assert not any(result['cleanup'][k] for k in ('workers_alive', 'engines_alive', 'owned_ipc_remaining', 'agents_alive')), result
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--assets', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--ticks', type=int, default=350)
    parser.add_argument('--repeats', type=int, default=3)
    parser.add_argument('--smoke', action='store_true')
    args = parser.parse_args()
    if args.ticks < 4 or args.repeats < 1:
        parser.error('ticks >= 4 and repeats >= 1 required')
    args.output.mkdir(parents=True, exist_ok=True)
    cases = [(layout, mode, k, repeat) for repeat in range(args.repeats)
             for layout in ('low', 'mixed', 'high') for k in (1, 4) for mode in ('fast', 'realtime')]
    if args.smoke:
        cases = [('mixed', 'realtime', 1, 0)]
    report = {'schema_version': 1, 'created_at': datetime.now(timezone.utc).isoformat(),
              'environment': {'platform': platform.platform(), 'python': platform.python_version(),
                              'cpu_model': next(line.split(':', 1)[1].strip() for line in Path('/proc/cpuinfo').read_text().splitlines() if line.startswith('model name')),
                              'cpu_max': Path('/sys/fs/cgroup/cpu.max').read_text().strip()},
              'source_sha256': {str(p.resolve().relative_to(Path.cwd())): sha256(p.read_bytes()).hexdigest()
                                for p in sorted([*Path('src').rglob('*.py'), Path(__file__).resolve()])},
              'ticks': args.ticks, 'repeats': args.repeats, 'runs': []}
    def save(name, row):
        atomic_json(args.output / f'{name}.json', row)
        report['runs'].append({'name': name, **row})
        atomic_json(args.output / 'summary.json', report)
        atomic_json(args.output / 'status.json', {'completed': len(report['runs']), 'phase': name, 'updated_at': datetime.now(timezone.utc).isoformat()})
        print(name, row['reason'], round(row['pacing']['game_tics_per_second'], 2), flush=True)
    for layout, mode, k, repeat in cases:
        profile = case_profile(layout, mode, k, args.ticks)
        if layout != 'high':
            assert profile.io_for(0) == case_profile('low', 'fast', k, args.ticks).io_for(0)
        row = measure(profile, args.assets)
        save(f'{layout}-{mode}-k{k}-r{repeat}', row)
        assert row['completed'] and row['game_tics'] == args.ticks and row['invalid_actions'] == [0, 0], row
        assert row['decisions'] == math.ceil(args.ticks / k), row
        assert row['cleanup']['agent_exitcodes'] == [0, 0], row
        if mode == 'realtime':
            assert row['pacing']['elapsed_seconds'] >= args.ticks / 35, row
        else:
            assert row['pacing']['sleep_seconds'] == 0, row
    for name, delay, deadline, reason in [('overload', .05, 2., 'time_limit'), ('timeout', .2, .05, 'agent_timeout')]:
        row = measure(case_profile('mixed', 'realtime', 1, 35), args.assets, delay, deadline)
        save(name, row)
        assert row['reason'] == reason, row
        assert row['game_tics'] == (35 if name == 'overload' else 0), row
        if name == 'overload':
            assert row['pacing']['game_tics_per_second'] < 35 and row['pacing']['late_tics'] == 35, row
    report['ok'] = True
    atomic_json(args.output / 'summary.json', report)


if __name__ == '__main__':
    main()

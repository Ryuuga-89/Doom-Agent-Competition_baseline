"""Real Docker acceptance checks; run on the host, never inside a container."""

import argparse
import json
from pathlib import Path
import time
import socket
import os
import signal
from unittest.mock import patch

from vizdoom_battle.match_config import MatchConfig
from vizdoom_battle.sandbox import SandboxPolicy, docker, inspect, run_match


PROBE = r'''
import errno, json, os, socket
from pathlib import Path
report = {'uid': os.getuid(), 'gid': os.getgid(), 'interfaces': socket.if_nameindex()}
report['namespaces'] = {name: os.readlink('/proc/self/ns/' + name) for name in ('net', 'pid', 'ipc', 'mnt')}
assert os.getuid() in (21001, 21002)
assert [v for k, v in socket.if_nameindex()] == ['lo']
for address in ('1.1.1.1', '172.17.0.1', '127.0.0.1'):
    s = socket.socket()
    s.settimeout(.2)
    try:
        s.connect((address, 443))
    except OSError as exc:
        report[address] = exc.errno
    else:
        raise AssertionError('network reachable')
    finally:
        s.close()
for path in ('/var/run/docker.sock', '/channels', '/config', '/assets', '/root/.ssh', '/dev/nvidia0'):
    try:
        assert not Path(path).exists(), path
    except PermissionError:
        pass
for path in ('/rootfs-write', '/run/vizdoom/inject', '/run/vizdoom/uds/inject'):
    try:
        Path(path).touch()
    except OSError:
        pass
    else:
        raise AssertionError('write allowed: ' + path)
status = Path('/proc/self/status').read_text()
for value in ('NoNewPrivs:\t1', 'Seccomp:\t2', 'CapEff:\t0000000000000000'):
    assert value in status, value
report['cgroup'] = {p: Path('/sys/fs/cgroup', p).read_text().strip()
                    for p in ('memory.max', 'memory.swap.max', 'pids.max', 'cpu.max')}
assert report['cgroup'] == {'memory.max': '268435456', 'memory.swap.max': '0',
                           'pids.max': '32', 'cpu.max': '100000 100000'}
assert Path('/dev/shm').stat().st_dev != Path('/tmp').stat().st_dev
report['socket_gid'] = Path('/run/vizdoom/uds/agent.sock').stat().st_gid
assert report['socket_gid'] == os.getgid()
# Exhaust only this container's cgroup and reap every owned child.
import subprocess
children = []
try:
    for i in range(40):
        try:
            children.append(subprocess.Popen(['sleep', '30']))
        except OSError as exc:
            assert exc.errno == errno.EAGAIN
            report['pid_limit_enforced'] = True
            break
    else:
        raise AssertionError('pids limit not applied')
finally:
    for child in children:
        child.kill()
    for child in children:
        child.wait()
report['status'] = 'passed'
print(json.dumps(report))
'''


def fault_command(mode, match):
    body = {
        'exit': "import os, subprocess; subprocess.Popen(['sleep', '600']); os._exit(23)",
        'timeout': 'import time; time.sleep(60)',
        'hold': "Path('/tmp/acting').touch(); import time; time.sleep(60)",
        'oom': 'chunks = []\n        while True: chunks.append(bytearray(16 * 1024**2))',
        'invalid': 'return SafeAction((1,) * 7, 999., 99)',
    }[mode]
    code = f'''
from vizdoom_battle.agent_runner import RandomAgent, AgentRunner
from vizdoom_battle.game_io import SafeAction
from vizdoom_battle.profiles import STANDARD_PROFILES, AgentRequirements
from vizdoom_battle.transport import connect
from pathlib import Path
class Fault(RandomAgent):
    def act(self, obs):
        {body}
io = STANDARD_PROFILES.resolve('duel-ai-vs-ai', '1.0.0').io_for(1)
req = AgentRequirements(agent_profile_id='fixture', agent_profile_version='1.0.0', required_io=io)
AgentRunner(connect(Path('/run/vizdoom/uds/agent.sock'), 40), {match.match_id!r}, req, Fault()).run()
'''
    return ['-c', code]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--assets', type=Path, required=True)
    parser.add_argument('--image', default='vizdoom-battle:issue7')
    parser.add_argument('--agent-image', default='vizdoom-random-agent:issue7')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    match = MatchConfig.model_validate({
        'match_id': 'docker-validation', 'game_profile': {'id': 'duel-ai-vs-ai', 'version': '1.0.0'},
        'seed': 42, 'participants': [{'slot': s, 'id': f'random-{s}', 'kind': 'ai', 'image': args.agent_image}
                                  for s in (0, 1)],
        'sandbox_policy': {'id': 'default-cpu', 'version': '1.0.0'}})
    results = {}
    def check_isolation(names):
        results['isolation'] = [json.loads(docker('exec', name, 'python', '-c', PROBE)) for name in names[1:]]
        for namespace in ('net', 'pid', 'ipc', 'mnt'):
            agent_namespaces = [p['namespaces'][namespace] for p in results['isolation']]
            server_namespace = docker('exec', names[0], 'readlink', '/proc/self/ns/' + namespace)
            assert len(set(agent_namespaces + [server_namespace, os.readlink('/proc/self/ns/' + namespace)])) == 4
        # The wrong Agent's UID/GID must not connect even if it guesses the local path.
        denied = "import socket; s=socket.socket(socket.AF_UNIX);\ntry: s.connect('/run/vizdoom/uds/agent.sock')\nexcept PermissionError: print('denied')\nelse: raise AssertionError('cross-GID connection allowed')"
        for slot, name in enumerate(names[1:]):
            other = 1 - slot
            assert docker('exec', '--user', f'{21001 + other}:{22001 + other}', name,
                          'python', '-c', denied) == 'denied'
        # Probe real listening TCP services in the peer and host namespaces.
        listener = socket.socket()
        listener.bind(('127.0.0.1', 0))
        listener.listen()
        try:
            port = listener.getsockname()[1]
            for slot in (0, 1):
                peer = names[2 - slot]
                docker('exec', '-d', peer, 'python', '-c',
                       "import socket,time; s=socket.socket(); s.bind(('127.0.0.1',32123)); s.listen(); time.sleep(3)")
                time.sleep(.1)
                source = names[1 + slot]
                ports = [port, 32123 if slot == 0 else 32124]
                # Different ports avoid an earlier probe's listener in the source namespace.
                if slot == 1:
                    docker('exec', '-d', peer, 'python', '-c',
                           "import socket,time; s=socket.socket(); s.bind(('127.0.0.1',32124)); s.listen(); time.sleep(3)")
                    time.sleep(.1)
                code = f"import socket\nfor port in {ports!r}:\n s=socket.socket(); s.settimeout(.2)\n try: s.connect(('127.0.0.1',port))\n except OSError: pass\n else: raise AssertionError('host/peer reachable')\n finally: s.close()"
                docker('exec', source, 'python', '-c', code)
        finally:
            listener.close()
        results['real_host_and_peer_listeners_unreachable'] = True
        records = [inspect(name) for name in names]
        assert len({r['State']['Pid'] for r in records}) == 3
        results['isolation_namespaces'] = [
            {k: r[k] for k in ('Name', 'NetworkSettings')} for r in records]
    try:
        for mode in ('normal', 'invalid', 'timeout', 'exit', 'oom', 'kill', 'pause', 'wall_timeout', 'server_kill', 'interrupt'):
            print('validating', mode, flush=True)
            commands = {1: fault_command(mode, match)} if mode in ('invalid', 'timeout', 'exit', 'oom') else None
            if mode in ('kill', 'pause', 'server_kill', 'interrupt'):
                commands = {1: fault_command('hold', match)}
            def callback(names):
                if mode in ('kill', 'pause', 'server_kill', 'interrupt'):
                    deadline = time.monotonic() + 10
                    while docker('exec', names[2], 'python', '-c',
                                 "from pathlib import Path; print(Path('/tmp/acting').exists())") != 'True':
                        assert time.monotonic() < deadline, 'Agent never reached first observation'
                        time.sleep(.05)
                if mode == 'normal':
                    check_isolation(names)
                elif mode == 'kill':
                    docker('kill', names[2])
                elif mode == 'pause':
                    docker('pause', names[2])
                elif mode == 'server_kill':
                    docker('kill', names[0])
                elif mode == 'interrupt':
                    os.kill(os.getpid(), signal.SIGTERM)
            policy = SandboxPolicy(wall_seconds=2) if mode == 'wall_timeout' else SandboxPolicy()
            result = run_match(match, args.assets, args.image, policy=policy,
                               agent_commands=commands, on_started=callback)
            results[mode] = result
            assert not result['runtime']['containers_remaining'], result
            assert not result['runtime']['filesystem_remaining'], result
            assert len(result['runtime']['verified_containers']) == 3, result
            if mode in ('normal', 'invalid'):
                assert result['completed'] and result['game_tics'] == 8400, result
                assert result['invalid_actions'] == ([0, 8400] if mode == 'invalid' else [0, 0]), result
                assert result['cleanup']['workers_alive'] == [], result
                assert result['cleanup']['engines_alive'] == {}, result
                assert result['cleanup']['owned_ipc_remaining'] == [], result
            else:
                assert not result['completed'], result
            if mode == 'oom':
                assert any(s['OOMKilled'] for s in result['runtime']['states'].values()), result
        original_flags = SandboxPolicy.flags
        def missing_limit(self, *values, **kwargs):
            flags = original_flags(self, *values, **kwargs)
            flags[flags.index('--pids-limit') + 1] = '0'
            return flags
        with patch.object(SandboxPolicy, 'flags', missing_limit):
            refused = run_match(match, args.assets, args.image)
        results['constraints_rejected'] = refused
        assert not refused['completed'] and not refused['runtime']['containers_remaining'], refused
        assert all(s['Status'] == 'created' for s in refused['runtime']['states'].values()), refused
        assert refused['runtime']['verified_containers'] == [], refused
        owned_names = {name.lstrip('/') for item in results.values() if isinstance(item, dict)
                       for name in item.get('runtime', {}).get('verified_containers', [])}
        assert not owned_names.intersection(docker('ps', '-a', '--format', '{{.Names}}').splitlines()), 'owned containers leaked'
        results['ok'] = True
    finally:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(results, indent=2) + '\n')


if __name__ == '__main__':
    main()

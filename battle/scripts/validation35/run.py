"""Bounded Issue #35 measurements; one job per subprocess, results survive failure."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from vizdoom_battle.match_config import MatchConfig
from vizdoom_battle.sandbox import SandboxPolicy, docker, run_match
from vizdoom_battle import sandbox

HERE = Path(__file__).resolve().parent


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--server', required=True)
    p.add_argument('--label', required=True)
    p.add_argument('--slot', type=int, default=0)
    p.add_argument('--fault', choices=['never', 'silent_init', 'timeout', 'exit', 'server_kill', 'wall'])
    p.add_argument('--startup', type=float)
    p.add_argument('--delay', type=float, default=0.)
    a = p.parse_args()
    a.output.mkdir(parents=True, exist_ok=False)
    data = dict(match_id='v35-' + a.label, seed=42,
        game_profile={'id': 'duel-ai-vs-ai', 'version': '1.0.0'},
        participants=[dict(slot=i, id=f'agent-{i}', kind='ai',
            image='vizdoom-sf-checkpoint:issue8' if i == a.slot and not a.fault else
                  'vizdoom-random-agent:issue26') for i in (0, 1)],
        sandbox_policy={'id': 'default-cpu', 'version': '1.0.0'})
    match = MatchConfig.model_validate(data)
    commands = {}
    if not a.fault:
        code = (HERE/'probe.py').read_text().split("if __name__ == '__main__':")[0]
        code += f"\nprint('V35 ' + json.dumps(dict(event='injected_delay', unix=time.time(), seconds={a.delay})), flush=True)\ntime.sleep({a.delay})\nprobe('sf')\n"
        commands[a.slot] = ['-c', code, '--socket', '/run/vizdoom/uds/agent.sock',
            '--match-id', match.match_id, '--slot', str(a.slot), '--timeout', '40']
    elif a.fault in ('never', 'silent_init'):
        code = 'import time; time.sleep(600)'
        if a.fault == 'silent_init':
            code = "import socket,time; s=socket.socket(socket.AF_UNIX); s.connect('/run/vizdoom/uds/agent.sock'); time.sleep(600)"
        commands[1] = ['-c', code]
    elif a.fault in ('timeout', 'exit', 'server_kill'):
        sys.path.insert(0, str(HERE.parent))
        from validate_sandbox import fault_command
        commands[1] = fault_command('hold' if a.fault == 'server_kill' else a.fault, match)
    # Keep UDS paths short and avoid the /tmp quota observed in #32.
    root = a.output.resolve()/'state'
    root.mkdir(mode=0o700)
    link = Path('/tmp')/('v35-' + a.label)
    link.symlink_to(root, target_is_directory=True)
    labels = {'vizdoom.runtime': 'vz-v35-' + a.label + '-server', 'vizdoom.match': match.match_id}
    (root/'ownership.json').write_text(json.dumps({'labels': labels}))
    def started(names):
        (a.output/'started.json').write_text(json.dumps({n: json.loads(docker('inspect', n))[0]['State'] for n in names}))
        if a.fault == 'server_kill':
            end = time.monotonic()+20
            while docker('exec', names[2], 'python', '-c', "from pathlib import Path; print(Path('/tmp/acting').exists())") != 'True':
                if time.monotonic() > end:
                    raise TimeoutError('fault marker')
                time.sleep(.1)
            docker('kill', names[0])
    policy_args = dict(memory=512*1024**2, wall_seconds=15 if a.fault=='wall' else 360)
    if a.startup is not None:
        policy_args['startup_seconds'] = a.startup
    before = sorted(p.name for p in Path('/dev/shm').glob('*vizdoom*'))
    original_cleanup = sandbox.cleanup_containers
    full_logs = {}
    def capture_cleanup(labels):
        try:
            for name in docker('ps', '-a', '--filter', 'label=vizdoom.runtime='+labels['vizdoom.runtime'],
                               '--format', '{{.Names}}').splitlines():
                full_logs[name] = docker('logs', name)
                (a.output/(name+'.log')).write_text(full_logs[name])
        except Exception as exc:
            (a.output/'capture-error.json').write_text(json.dumps({'error': type(exc).__name__}))
        return original_cleanup(labels)
    sandbox.cleanup_containers = capture_cleanup
    try:
        result = run_match(match, Path('artifacts/scenario'), a.server,
            policy=SandboxPolicy(**policy_args), agent_commands=commands, on_started=started, state_dir=link)
        (a.output/'raw.json').write_text(json.dumps(result, indent=2)+'\n')
        events = {}
        for name, log in full_logs.items():
            events[name] = [json.loads(line[4:]) for line in log.splitlines() if line.startswith('V35 ')]
        (a.output/'events.json').write_text(json.dumps(events, indent=2)+'\n')
        audit = dict(containers=result['runtime']['containers_remaining'],
            filesystem=result['runtime']['filesystem_remaining'], resources_exist=(root/'resources').exists(),
            new_host_ipc=sorted(set(p.name for p in Path('/dev/shm').glob('*vizdoom*'))-set(before)))
        (a.output/'audit.json').write_text(json.dumps(audit, indent=2)+'\n')
        print(json.dumps(dict(label=a.label, completed=result['completed'], reason=result['reason'],
            failure_class=result['failure_class'], tics=result.get('game_tics'),
            seconds=result['runtime']['elapsed_seconds'], audit=audit)), flush=True)
    finally:
        link.unlink()


if __name__ == '__main__':
    main()

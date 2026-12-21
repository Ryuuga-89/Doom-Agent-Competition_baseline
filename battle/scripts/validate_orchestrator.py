"""Real Docker gates; absent Docker or permission failures never count as success."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import signal
import subprocess
import sys
import tempfile
import time
import uuid

from vizdoom_battle.orchestrator import Job, Limits
from vizdoom_battle.ownership import atomic_json
from vizdoom_battle.sandbox import SandboxPolicy, docker, inspect
from validate_sandbox import fault_command


def wait_for(predicate, seconds=90):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(.1)
    raise TimeoutError('acceptance gate deadline')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--assets', type=Path, required=True)
    parser.add_argument('--server-image', default='vizdoom-battle:issue11')
    parser.add_argument('--agent-image', default='vizdoom-random-agent:issue11')
    parser.add_argument('--sf-image')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--modes', nargs='+', choices=['normal', 'budget_cpu', 'budget_memory', 'parent_restart', 'oom', 'timeout', 'exit', 'pause', 'server_kill',
                        'interrupt', 'restart'], default=['normal', 'oom', 'timeout', 'exit', 'pause',
                        'server_kill', 'interrupt', 'parent_restart', 'restart', 'budget_cpu', 'budget_memory'])
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    daemon = json.loads(docker('info', '--format', '{{json .}}'))
    report = {'ok': False, 'environment': {'platform': platform.platform(), 'python': platform.python_version(),
              'docker': daemon['ServerVersion']},
              'source_sha256': {str(p): hashlib.sha256(p.read_bytes()).hexdigest()
                               for p in Path('src/vizdoom_battle').glob('*.py')},
              'assets_sha256': {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                               for p in args.assets.iterdir() if p.is_file()},
              'images': {image: json.loads(docker('image', 'inspect', image))[0]['Id']
                         for image in [args.server_image, args.agent_image, *([args.sf_image] if args.sf_image else [])]},
              'sf_tested': bool(args.sf_image),
              'verifier_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(), 'cases': {}}
    token = uuid.uuid4().hex
    sentinel = docker('create', '--name', f'vz11-unowned-{token}', '--label', 'vizdoom.owner=foreign',
                      *SandboxPolicy().flags(os.getuid(), os.getgid()), '--entrypoint', 'python',
                      args.server_image, '-c', 'import time; time.sleep(600)')
    fault_images = []
    docker('start', sentinel)
    def make_job(index, image=None, *, heavy=False):
        return Job.model_validate({'match': {'match_id': f'parallel-{index}',
            'game_profile': {'id': 'duel-ai-vs-ai', 'version': '1.0.0'}, 'seed': 101 + index * 103,
            'participants': [{'slot': 0, 'id': f'left-{index}', 'kind': 'ai', 'image': args.agent_image},
                             {'slot': 1, 'id': f'right-{index}', 'kind': 'ai', 'image': image or args.agent_image}],
            'sandbox_policy': {'id': 'default-cpu', 'version': '1.0.0'}},
            'policy': {'memory': 1024**3} if heavy else {}})
    def fault_image(mode, match):
        image = f'vizdoom-fault:{token}-{mode}'
        fault_images.append(image)
        content = f'FROM {args.agent_image}\nENTRYPOINT {json.dumps(["python", *fault_command(mode, match)])}\n'
        subprocess.run(['docker', 'build', '-t', image, '-'], input=content, text=True,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True, timeout=90)
        return image
    try:
        with tempfile.TemporaryDirectory(prefix='v11-') as temporary:
            base = Path(temporary)
            for mode in args.modes:
                print('validating', mode, flush=True)
                atomic_json(args.output / 'status.json', {'phase': mode, 'completed': list(report['cases'])})
                state = base / mode
                jobs = [make_job(1), make_job(2)]
                if mode in ('normal', 'budget_cpu', 'budget_memory'):
                    jobs = [make_job(1), make_job(2, args.sf_image, heavy=bool(args.sf_image)), make_job(3)]
                    if mode != 'normal':
                        jobs = [make_job(1), make_job(2), make_job(3)]
                    if mode == 'budget_cpu':
                        jobs[1] = jobs[1].model_copy(update={'policy': SandboxPolicy(cpus=2)})
                    elif mode == 'budget_memory':
                        jobs[1] = jobs[1].model_copy(update={'policy': SandboxPolicy(memory=1024**3)})
                elif mode in ('oom', 'timeout', 'exit'):
                    jobs[0] = make_job(1, fault_image(mode, jobs[0].match))
                else:
                    jobs[0] = make_job(1, fault_image('hold', jobs[0].match))
                batch = base / f'{mode}.json'
                atomic_json(batch, [job.model_dump(mode='json') for job in jobs])
                limits = base / 'limits.json'
                selected_limits = Limits(memory=(3 if mode == 'budget_memory' else 6) * 1024**3)
                atomic_json(limits, selected_limits.model_dump())
                command = [sys.executable, '-m', 'vizdoom_battle.orchestrator', '--state-dir', str(state),
                           '--batch', str(batch), '--assets', str(args.assets.resolve()),
                           '--server-image', args.server_image, '--limits', str(limits)]
                with (args.output / f'{mode}.log').open('w') as log:
                    process = subprocess.Popen(command, stdout=log, stderr=log)
                    try:
                        evidence = {}
                        if mode in ('pause', 'server_kill', 'interrupt', 'parent_restart', 'restart'):
                            def ready():
                                if process.poll() is not None:
                                    raise RuntimeError('orchestrator exited before injection')
                                paths = list((state / 'jobs').glob('*/ready.json'))
                                return paths if len(paths) == 2 else None
                            paths = wait_for(ready)
                            metadata = {json.loads((p.parent / 'request.json').read_text())['job']['match']['match_id']:
                                        (p.parent, json.loads(p.read_text())['containers']) for p in paths}
                            directory, containers = metadata[jobs[0].match.match_id]
                            wait_for(lambda: docker('exec', containers[2], 'python', '-c',
                                     "from pathlib import Path; print(Path('/tmp/acting').exists())") == 'True', 20)
                            records = [inspect(names[0]) for _, names in metadata.values()]
                            assert all(r['State']['Running'] for r in records)
                            assert len({r['State']['Pid'] for r in records}) == 2
                            assert len({next(m['Source'] for m in r['Mounts'] if m['Destination'] == '/channels/0')
                                        for r in records}) == 2
                            evidence['simultaneous_servers'] = [r['Id'] for r in records]
                            evidence['private_ipc'] = [r['HostConfig']['IpcMode'] for r in records]
                            if mode == 'pause':
                                docker('pause', containers[2])
                            elif mode == 'server_kill':
                                docker('kill', containers[0])
                            elif mode == 'interrupt':
                                process.terminate()
                            else:
                                process.kill()
                                process.wait(timeout=5)
                                for parent, names in metadata.values():
                                    if mode == 'parent_restart':
                                        continue
                                    identity = json.loads((parent / 'worker.json').read_text())
                                    os.kill(identity['pid'], signal.SIGKILL)
                                evidence['remaining_before_recovery'] = docker('ps', '-aq', '--filter',
                                    f"label=vizdoom.owner={json.loads((state / 'owner.json').read_text())['id']}").splitlines()
                                assert evidence['remaining_before_recovery']
                                for attempt in range(2):
                                    completed = subprocess.run([sys.executable, '-m', 'vizdoom_battle.orchestrator',
                                        '--state-dir', str(state), '--recover'], text=True, capture_output=True, timeout=60)
                                    assert completed.returncode == 0, completed.stderr
                                    evidence[f'recovery_{attempt}'] = json.loads(completed.stdout)
                        code = process.wait(timeout=200)
                        if mode in ('parent_restart', 'restart'):
                            outcome = {json.loads((p.parent / 'request.json').read_text())['job']['match']['match_id']:
                                       json.loads(p.read_text()) for p in (state / 'jobs').glob('*/result.json')}
                        else:
                            summary = json.loads((state / 'batch.json').read_text())
                            outcome = summary['results']
                            evidence['events'] = summary['events']
                            assert code == (0 if mode in ('normal', 'budget_cpu', 'budget_memory') else 1)
                        report['cases'][mode] = {'results': outcome, 'evidence': evidence, 'passed': False}
                        atomic_json(args.output / 'results.json', report)
                        assert set(outcome) == {j.match.match_id for j in jobs}
                        if mode in ('normal', 'budget_cpu', 'budget_memory'):
                            assert all(r['completed'] and r['game_tics'] == 8400 for r in outcome.values()), outcome
                            events = evidence['events']
                            starts = [e for e in events if e['state'] == 'starting']
                            assert [e['match_id'] for e in starts] == [j.match.match_id for j in jobs]
                            ends = [e for e in events if e['state'] in ('succeeded', 'failed')]
                            if mode == 'normal':
                                assert starts[1]['at'] < min(e['at'] for e in ends)
                                assert starts[2]['at'] >= min(e['at'] for e in ends)
                                evidence['overlap_seconds'] = min(e['at'] for e in ends) - starts[1]['at']
                            else:
                                for index in (1, 2):
                                    previous = next(e for e in ends if e['match_id'] == starts[index - 1]['match_id'])
                                    assert starts[index]['at'] >= previous['at'], 'budget or FIFO bypassed'
                        elif mode not in ('interrupt', 'parent_restart', 'restart'):
                            assert not outcome[jobs[0].match.match_id]['completed']
                            assert outcome[jobs[1].match.match_id]['completed'], outcome
                            expected = {'oom': 'oom', 'timeout': 'agent_timeout', 'exit': 'agent_crash',
                                        'pause': 'agent_timeout', 'server_kill': 'server_crash'}[mode]
                            assert outcome[jobs[0].match.match_id]['failure_class'] == expected, outcome
                        else:
                            assert not outcome[jobs[0].match.match_id]['completed']
                        if 'events' in evidence:
                            active = {}
                            for event in evidence['events']:
                                if event['state'] == 'starting':
                                    active[event['match_id']] = event['reservation']
                                elif event['state'] in ('succeeded', 'failed'):
                                    active.pop(event['match_id'], None)
                                assert len(active) <= selected_limits.max_concurrent
                                assert sum(r[0] for r in active.values()) <= selected_limits.cpus
                                assert sum(r[1] for r in active.values()) <= selected_limits.memory
                        owner = json.loads((state / 'owner.json').read_text())['id']
                        assert docker('ps', '-aq', '--filter', f'label=vizdoom.owner={owner}') == ''
                        assert not list((state / 'jobs').glob('*/resources'))
                        assert inspect(sentinel)['State']['Running'], 'unowned container was affected'
                        for value in outcome.values():
                            for source in ('runtime', 'recovery'):
                                if source in value:
                                    assert not value[source]['containers_remaining']
                                    assert not value[source]['filesystem_remaining']
                            if value['completed']:
                                assert not value['cleanup']['owned_ipc_remaining']
                                assert not value['cleanup']['workers_alive']
                                assert not value['cleanup']['engines_alive']
                        report['cases'][mode] = {'results': outcome, 'evidence': evidence, 'passed': True, 'cleanup_verified': True,
                                                 'unowned_container_running': True}
                        atomic_json(args.output / 'results.json', report)
                    finally:
                        if process.poll() is None:
                            process.terminate()
                            try:
                                process.wait(timeout=20)
                            except subprocess.TimeoutExpired:
                                process.kill()
                                process.wait(timeout=5)
                        subprocess.run([sys.executable, '-m', 'vizdoom_battle.orchestrator', '--state-dir', str(state),
                                        '--recover'], stdout=subprocess.DEVNULL, timeout=60, check=True)
        report['ok'] = True
    finally:
        assert inspect(sentinel)['Config']['Labels']['vizdoom.owner'] == 'foreign'
        docker('rm', '-f', sentinel)
        for image in set(fault_images):
            docker('image', 'rm', image)
        atomic_json(args.output / 'results.json', report)
        atomic_json(args.output / 'status.json', {'phase': 'finished', 'ok': report['ok']})


if __name__ == '__main__':
    main()

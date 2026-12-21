"""Wrap a validation command and sample cgroup-v2 counters for explicitly named images.

Counters are lower bounds at the last live sample, never Docker configuration limits.
No docker exec and no changes to the measured containers. Failed commands stay failed.
"""
import argparse
import json
from pathlib import Path
import subprocess
import time


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--image', action='append', required=True)
    parser.add_argument('command', nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.command[1:] if args.command[:1] == ['--'] else args.command
    assert command
    args.output.parent.mkdir(parents=True, exist_ok=True)
    started = time.time()
    process = subprocess.Popen(command)
    records, samples, errors = {}, 0, []
    while process.poll() is None:
        listing = subprocess.run(['docker', 'ps', '--no-trunc', '--format', '{{.ID}}',
                                  *[v for image in args.image for v in ('--filter', 'ancestor=' + image)]],
                                 text=True, capture_output=True, timeout=10)
        if listing.returncode:
            errors.append(listing.stderr[:200])
        for cid in listing.stdout.splitlines():
            if cid not in records:
                inspected = subprocess.run(['docker', 'inspect', cid], capture_output=True, text=True, timeout=10)
                if inspected.returncode:
                    continue
                item = json.loads(inspected.stdout)[0]
                labels = item['Config'].get('Labels') or {}
                if not labels.get('vizdoom.match'):
                    continue
                records[cid] = {'name': item['Name'], 'match_id': labels['vizdoom.match'],
                    'image': item['Image'], 'first_sample_unix': time.time(), 'samples': 0,
                    'cpu_seconds_lower_bound': 0, 'memory_current_sampled_max_bytes': 0,
                    'memory_peak_observed_bytes': 0}
            row = records[cid]
            root = Path('/sys/fs/cgroup/system.slice') / f'docker-{cid}.scope'
            try:
                cpu = dict(line.split() for line in (root / 'cpu.stat').read_text().splitlines())
                memory = int((root / 'memory.current').read_text())
                peak = int((root / 'memory.peak').read_text())
                row.update(last_sample_unix=time.time(), cpu_seconds_lower_bound=int(cpu['usage_usec']) / 1e6,
                           memory_current_sampled_max_bytes=max(row['memory_current_sampled_max_bytes'], memory),
                           memory_peak_observed_bytes=max(row['memory_peak_observed_bytes'], peak))
                row['samples'] += 1
            except FileNotFoundError:
                pass  # Removal can race the final sample.
            except (OSError, ValueError) as exc:
                errors.append(f'{cid}: {type(exc).__name__}')
        samples += 1
        time.sleep(.5)
    result = {'command': command, 'exit_code': process.wait(), 'started_unix': started,
              'elapsed_seconds': time.time() - started, 'polls': samples, 'errors': errors,
              'method': 'host cgroup v2 cpu.stat usage_usec, memory.current and memory.peak; nominal 0.5s polling plus Docker discovery overhead; CPU includes exec probes; final lifetime CPU may be missed',
              'containers': records}
    args.output.write_text(json.dumps(result, indent=2) + '\n')
    raise SystemExit(result['exit_code'] or (1 if errors else 0))


if __name__ == '__main__':
    main()

"""Repeat existing exit/timeout fixtures with prepared images; no host faults."""
import argparse
from pathlib import Path
import sys
import time
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from validate_sandbox import fault_command
from run import config, IMAGES
from vizdoom_battle.ownership import atomic_json
from vizdoom_battle.results import formal_result
from vizdoom_battle.sandbox import run_match


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--state', type=Path, required=True)
    p.add_argument('--output', type=Path, required=True)
    a = p.parse_args()
    a.state.mkdir(mode=0o700, parents=True, exist_ok=False)
    results = {}
    for index, mode in enumerate(['exit', 'timeout']):
        match = config(index, 'random', 42).model_copy(update={'match_id': 'v32-fault-'+mode})
        state = a.state/mode
        state.mkdir(mode=0o700)
        token = uuid.uuid4().hex
        atomic_json(state/'ownership.json', {'labels': {'vizdoom.owner': 'v32-fault-'+token,
            'vizdoom.match': match.match_id, 'vizdoom.runtime': 'vz-'+token+'-server'}})
        started = time.time()
        raw = run_match(match, Path('artifacts/scenario').resolve(), IMAGES['server'],
                        state_dir=state, agent_commands={1: fault_command(mode, match)})
        result = formal_result(match, raw).model_dump(mode='json')
        results[mode] = {'started_unix': started, 'ended_unix': time.time(), 'result': result, 'raw': raw}
        atomic_json(a.output, results)
        assert not result['completed'] and result['outcome']=='aborted'
        assert result['winner_slot'] is None
        assert result['cleanup']['runtime']['containers_remaining']==[]
        assert result['cleanup']['runtime']['filesystem_remaining']==[]
        assert result['failure_class'] == ('agent_crash' if mode=='exit' else 'agent_timeout')
    results['ok'] = True
    atomic_json(a.output, results)


if __name__ == '__main__':
    main()

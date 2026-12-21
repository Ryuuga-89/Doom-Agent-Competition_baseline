"""Independent audit of result rules, isolation, FIFO and final owned resources."""
import argparse
from collections import Counter
import json
from pathlib import Path

from jsonschema import Draft202012Validator
from vizdoom_battle.ownership import atomic_json, process_identity
from vizdoom_battle.sandbox import docker


def verify(source):
    report = json.loads((source/'results.json').read_text())
    environment = json.loads((source/'environment.json').read_text())
    isolation = json.loads((source/'isolation.json').read_text())
    schema = json.loads(Path('../docs/schemas/match-result.schema.json').read_text())
    validator = Draft202012Validator(schema)
    errors, mid_cids = [], {}
    counts = Counter(m['mode'] for m in report['matches'])
    if counts != {'random': 100, 'sf': 2, 'visual': 30}:
        errors.append(['coverage', dict(counts)])
    visual_seeds = Counter(m['seed'] for m in report['matches'] if m['mode']=='visual')
    if visual_seeds != {42: 10, 123: 10, 2026: 10}:
        errors.append(['statistics_seed_coverage', dict(visual_seeds)])
    for cid, info in isolation.items():
        labels = info.get('labels', info.get('Config', {}).get('Labels', {}))
        mid_cids.setdefault(labels.get('vizdoom.match'), []).append(cid)
        h = info['HostConfig']
        for key, expected in [('NetworkMode', 'none'), ('IpcMode', 'private'), ('ReadonlyRootfs', True), ('MemorySwap', h['Memory'])]:
            if h[key] != expected:
                errors.append([cid, key, h[key]])
        if h['CapDrop'] != ['ALL'] or 'no-new-privileges' not in h['SecurityOpt'] or h['DeviceRequests']:
            errors.append([cid, 'cap/security/gpu'])
        # Check every Agent mount: only its own dedicated channel is mounted.
        if not info['Name'].endswith('-server'):
            if len(info['Mounts']) != 1 or info['Mounts'][0]['Destination'] != '/run/vizdoom' or info['Mounts'][0]['RW']:
                errors.append([cid, 'agent_mounts'])
        if any(m['Source']=='/var/run/docker.sock' for m in info['Mounts']):
            errors.append([cid, 'docker_socket'])
    for item in report['matches']:
        r = item['result']
        if not r:
            errors.append([item['match_id'], 'missing_public_result'])
            continue
        validator.validate(r)
        if r['completed'] and (r['game_tics'] != 8400 or r['invalid_actions'] != [0, 0]):
            errors.append([r['match_id'], 'completion_tics_actions'])
        c = r['cleanup']
        if not c['engine'] or c['engine']['workers_alive'] or c['engine']['engines_alive'] or c['engine']['owned_ipc_remaining'] or c['runtime']['containers_remaining'] or c['runtime']['filesystem_remaining']:
            errors.append([r['match_id'], 'per_match_cleanup'])
        if r['completed']:
            scores = {s['slot']: s['frags'] for s in r['stats']}
            expected = None if scores[0]==scores[1] else max(scores, key=scores.get)
            if r['winner_slot'] != expected or r['outcome'] != ('draw' if expected is None else 'win'):
                errors.append([r['match_id'], 'winner_rule'])
        if len(mid_cids.get(r['match_id'], [])) != 3:
            errors.append([r['match_id'], 'sampled_container_count'])
        if any(s['kills'] is not None for s in r['stats']):
            errors.append([r['match_id'], 'invented_kills'])
    final_owned, resources, workers, ipc = [], [], [], []
    for batch in report['batches']:
        events = json.loads((source/(batch['label']+'-events.json')).read_text())
        if [e['match_id'] for e in events if e['state']=='queued'] != [e['match_id'] for e in events if e['state']=='starting']:
            errors.append([batch['label'], 'fifo'])
        active = {}
        for e in events:
            if e['state']=='starting':
                active[e['match_id']] = e['reservation']
            elif e['state'] in ('succeeded', 'failed'):
                active.pop(e['match_id'], None)
            if len(active)>2 or sum(x[0] for x in active.values())>8 or sum(x[1] for x in active.values())>4*1024**3:
                errors.append([batch['label'], 'admission_budget'])
        state = Path(batch['state'])
        owner = json.loads((state/'owner.json').read_text())['id']
        final_owned += docker('ps', '-aq', '--no-trunc', '--filter', 'label=vizdoom.owner='+owner).splitlines()
        resources += [str(p) for p in (state/'jobs').glob('*/resources')]
        for path in (state/'jobs').glob('*/worker.json'):
            identity = json.loads(path.read_text())
            if identity and identity == process_identity(identity['pid']):
                workers.append(identity)
    ipc = sorted(set(p.name for p in Path('/dev/shm').glob('*vizdoom*'))-set(environment['baseline']['ipc']))
    if final_owned or resources or workers or ipc:
        errors.append(['final_cleanup'])
    result = {'ok': not errors, 'results_verified': len(report['matches']), 'containers_verified': len(isolation),
              'operational_failures': [m['match_id'] for m in report['matches'] if not (m['result'] or {}).get('completed')],
              'gates': {'random_100_completed': sum(m['mode']=='random' and (m['result'] or {}).get('completed', False) for m in report['matches'])==100,
                        'visual_30_completed': sum(m['mode']=='visual' and (m['result'] or {}).get('completed', False) for m in report['matches'])==30,
                        'sf_2_completed': sum(m['mode']=='sf' and (m['result'] or {}).get('completed', False) for m in report['matches'])==2,
                        'all_planned_results_obtained': len(report['matches'])==132 and all(m['result'] is not None for m in report['matches'])},
              'errors': errors, 'final_owned_containers': final_owned, 'final_resources': resources,
              'final_workers': workers, 'new_host_vizdoom_ipc': ipc,
              'scope': 'live Docker owner-label queries; process PID/start/UID/boot checks; engine per-result cleanup; private IPC removed with containers'}
    atomic_json(source/'verification.json', result)
    return result


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--source', type=Path, required=True)
    a = p.parse_args()
    result = verify(a.source)
    print(json.dumps(result))
    raise SystemExit(not result['ok'])

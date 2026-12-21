"""Uninstrumented images through evaluate/run_batch, with independent schema/audit gates."""
import json
from pathlib import Path
import time

from jsonschema import Draft202012Validator
from vizdoom_battle.evaluation import evaluate, MatchConfig, Limits, SandboxPolicy
from vizdoom_battle.ownership import process_identity
from vizdoom_battle.sandbox import docker


def main():
    root = Path('artifacts/issue35/public').resolve()
    root.mkdir(mode=0o700, exist_ok=False)
    state = root/'state'
    state.mkdir(mode=0o700)
    link = Path('/tmp/v35public')
    link.symlink_to(state, target_is_directory=True)
    before = docker('ps', '-aq').splitlines()
    ipc = sorted(p.name for p in Path('/dev/shm').glob('*vizdoom*'))
    schema = Draft202012Validator(json.loads(Path('../docs/schemas/match-result.schema.json').read_text()))
    all_results, audits = {}, {}
    try:
        metadata = docker('run', '--rm', '--label', 'vizdoom.validation=issue35-provenance',
            *SandboxPolicy(memory=512*1024**2).flags(21001, 22001), '--entrypoint', 'python',
            'vizdoom-sf-checkpoint:issue8', '-c', """
import hashlib, importlib.metadata, json
from pathlib import Path
paths = [*Path('/model').glob('*'), *Path('/app/.venv/lib/python3.12/site-packages/vizdoom_training').glob('*.py')]
print(json.dumps(dict(versions={name: importlib.metadata.version(name) for name in ('torch', 'sample-factory', 'vizdoom')},
    files={str(p): {'bytes': p.stat().st_size, 'sha256': hashlib.sha256(p.read_bytes()).hexdigest()} for p in paths if p.is_file()})))
""")
        (root/'environment.json').write_text(json.dumps(dict(sf=json.loads(metadata), images={
            tag: json.loads(docker('image', 'inspect', tag))[0]['Id'] for tag in (
                'vizdoom-battle:issue35', 'vizdoom-sf-checkpoint:issue8',
                'vizdoom-random-agent:issue26', 'vizdoom-custom-agent:issue26')}), indent=2)+'\n')
        for phase in ('sf', 'other'):
            configs = []
            for index in range(2):
                images = ['vizdoom-random-agent:issue26']*2
                images[index] = 'vizdoom-sf-checkpoint:issue8' if phase == 'sf' else 'vizdoom-custom-agent:issue26'
                configs.append(MatchConfig.model_validate(dict(match_id=f'v35-public-{phase}-{index}', seed=42+index,
                    game_profile={'id': 'duel-ai-vs-ai', 'version': '1.0.0'},
                    participants=[dict(slot=i, id=f'{phase}-{i}', kind='ai', image=images[i]) for i in (0, 1)],
                    sandbox_policy={'id': 'default-cpu', 'version': '1.0.0'})))
            results = evaluate(configs, assets=Path('artifacts/scenario').resolve(), server_image='vizdoom-battle:issue35',
                state_dir=link/phase, limits=Limits(max_concurrent=2, cpus=8, memory=4*1024**3),
                policy=SandboxPolicy(memory=512*1024**2))
            payload = {key: value.model_dump(mode='json') for key, value in results.items()}
            all_results.update(payload)
            (root/'results.json').write_text(json.dumps(all_results, indent=2)+'\n')
            for key, r in payload.items():
                schema.validate(r)
                assert r['completed'] and r['game_tics'] == 8400 and r['invalid_actions'] == [0, 0], r
                c = r['cleanup']
                assert c['runtime']['containers_remaining'] == c['runtime']['filesystem_remaining'] == [], r
                assert c['engine']['workers_alive'] == [] and c['engine']['engines_alive'] == {}, r
                assert c['engine']['owned_ipc_remaining'] == [], r
            events = (link/phase/'events.jsonl').read_text()
            (root/(phase+'-events.jsonl')).write_text(events)
            workers = [json.loads(p.read_text()) for p in (link/phase/'jobs').glob('*/worker.json')]
            audit = dict(resources_remaining=[str(p) for p in (link/phase/'jobs').glob('*/resources')],
                workers_remaining=[w for w in workers if w and process_identity(w['pid']) == w],
                new_containers=sorted(set(docker('ps', '-aq').splitlines())-set(before)),
                new_host_ipc=sorted(set(p.name for p in Path('/dev/shm').glob('*vizdoom*'))-set(ipc)))
            audits[phase] = audit
            (root/'audit.json').write_text(json.dumps(audits, indent=2)+'\n')
            assert not any(audit.values()), audit
            print(json.dumps(dict(phase=phase, passed=len(payload), tics=8400, audit=audit)), flush=True)
    finally:
        link.unlink()


if __name__ == '__main__':
    main()

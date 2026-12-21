import json
from pathlib import Path
import subprocess
import tempfile
from vizdoom_battle.match_config import MatchConfig
from vizdoom_battle.match_runtime import MatchRuntime
from vizdoom_battle.sandbox import docker

root = Path.cwd()
data = json.loads((root / 'docs/examples/match-docker-random.json').read_text())
for participant in data['participants']:
    participant['image'] = 'vizdoom-random-agent:issue63'
match = MatchConfig.model_validate(data)
with tempfile.TemporaryDirectory(prefix='v63ai-', dir='/tmp') as state:
    runtime = MatchRuntime(match, assets=root / 'battle/artifacts/scenario', server_image='vizdoom-battle:issue63', state_dir=Path(state))
    try:
        runtime.prepare()
        result = runtime.run()
        report = {'git_sha': subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip(), 'result': result.model_dump(mode='json')}
        (root / 'artifacts/issue63/ai-regression.json').write_text(json.dumps(report, indent=2) + '\n')
        assert result.completed and result.game_tics == 8400, result.reason
        assert all(not result.cleanup[source]['containers_remaining'] and not result.cleanup[source]['filesystem_remaining'] for source in ('runtime', 'recovery'))
        print('PASS: AI vs AI, 8400 tics, cleanup verified')
    finally:
        runtime.stop()

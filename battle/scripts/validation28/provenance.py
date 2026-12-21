"""Capture environment and source manifests without inspecting credentials."""
import hashlib
import json
from pathlib import Path
import platform
import subprocess
import sys

from vizdoom_battle.profiles import AI_VS_AI
import vizdoom


def command(*args):
    return subprocess.check_output(args, text=True).strip()


def file(path):
    return {'path': str(path.resolve()), 'bytes': path.stat().st_size,
            'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}


report = {'base_revision': command('git', 'rev-parse', 'HEAD'),
          'platform': platform.platform(), 'machine': platform.machine(),
          'python': sys.version, 'vizdoom': vizdoom.__version__, 'uv': command('uv', '--version'),
          'docker': command('docker', 'version', '--format', '{{.Server.Version}}'),
          'cpu': command('lscpu'), 'profile': AI_VS_AI.model_dump(mode='json'),
          'assets': [file(p) for p in sorted(Path('artifacts/scenario').glob('ssl2.*'))],
          'probe_source': [file(p) for p in sorted(Path('scripts/validation28').glob('*')) if p.is_file() and (p.suffix in ('.py', '.sh') or p.name == 'Dockerfile')],
          'product_source': [file(p) for p in sorted(Path('src').rglob('*.py'))],
          'images': json.loads(command('docker', 'image', 'inspect', 'vizdoom-battle:issue26', 'vizdoom-probe:issue28',
                                      'vizdoom-probe-world:issue28', 'vizdoom-probe-world-no-prediction:issue28')),
          'cost': {'paid_resources_created': 0, 'gpu_used': False, 'public_service_started': False},
          'notion': 'No Notion MCP tools available in this session; no update performed.'}
# Keep image IDs/configuration, excluding redundant filesystem and build detail.
report['images'] = [{k: image[k] for k in ('Id', 'RepoTags', 'Created', 'Architecture', 'Os', 'Size', 'Config')}
                    for image in report['images']]
Path('../docs/validation/issue28/environment.json').write_text(json.dumps(report, indent=2) + '\n')

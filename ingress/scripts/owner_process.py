"""Test-only owner process used to verify SIGKILL and lease expiry. No credentials."""
import json
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from vizdoom_ingress import Ingress

request = json.loads(sys.stdin.readline())
with Ingress(Path(request['state']), request['origin'], Path(request['cert']), Path(request['key'])) as owner:
    owner.register(request['match'], 1, Path(request['web']), request['human'])
    print('READY', flush=True)
    sys.stdin.readline()

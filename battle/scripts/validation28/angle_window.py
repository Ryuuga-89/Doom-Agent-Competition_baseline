"""Extract no-prediction rotation evidence; no inference about unavailable ticcmds."""
import json
import math
from pathlib import Path

campaign = json.loads(Path('artifacts/issue28-interventions/results.json').read_text())
report = {'condition': 'no-prediction seed42, slot1, tics1..14',
          'note': 'angle response is observable; applied ticcmd is unavailable. Quantized yaw uses floor in VIZ_AxisFilter.',
          'runs': []}
for item in campaign['attempts']:
    if item['mode'] != 'no-prediction' or item['seed'] != 42:
        continue
    rows = [json.loads(line) for line in Path(item['result']['recording']['path']).read_text().splitlines()]
    data = {(r['kind'], r.get('tic'), r.get('slot')): r for r in rows}
    samples = []
    for tic in range(1, 15):
        obs = data['observations', tic, 1]
        delta = data['actions', tic, 1]['action']['turn_delta']
        angle = obs['diagnostic']['ANGLE']
        previous = data.get(('observations', tic-1, 1))
        samples.append({'tic': tic, 'submitted_turn': delta,
                        'quantized_negative_yaw_degrees': -math.floor(delta / 180 * 32768) * 180 / 32768,
                        'angle': angle, 'angle_change': ((angle - previous['diagnostic']['ANGLE'] + 180) % 360 - 180) if previous else None,
                        'native_static_seed': obs['diagnostic']['static_seed']})
    report['runs'].append({'case': item['case'], 'samples': samples})
Path('../docs/validation/issue28/angle-window.json').write_text(json.dumps(report, indent=2) + '\n')

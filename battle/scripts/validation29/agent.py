"""RGB/public-measurement-only diagnostic policy; no Engine or Referee imports."""
import argparse
from pathlib import Path
import random

import numpy as np

from vizdoom_battle.agent_runner import AgentRunner
from vizdoom_battle.game_io import SafeAction
from vizdoom_battle.profiles import AgentRequirements, STANDARD_PROFILES
from vizdoom_battle.transport import connect


class VisualAgent:
    def __init__(self, seed=0, mode='visual'):
        self.seed, self.mode = seed, mode

    def reset(self, io):
        self.io = io
        self.random = random.Random(self.seed)
        self.previous = None
        self.stuck = self.escape = self.age = 0
        self.direction = self.random.choice((-1, 1))
        self.last = {}

    def features(self, image):
        # Marine torso colours: green / indigo. Texture/pickup false positives are
        # possible: these are candidates, never ground-truth enemy labels.
        r, g, b = image.astype(np.int16)
        mask = ((g > 35) & (g > 1.35*r) & (g > 1.2*b)) | ((b > 40) & (b > 1.3*r) & (b > 1.15*g))
        mask[:20] = False
        mask[88:] = False  # exclude HUD and own weapon
        candidates = []
        # Connected components on coloured pixels, with bounded 160x120 work.
        visited = np.zeros(mask.shape, dtype=bool)
        for y, x in zip(*np.where(mask)):
            if visited[y, x]:
                continue
            stack, points = [(int(y), int(x))], []
            visited[y, x] = True
            while stack:
                cy, cx = stack.pop()
                points.append((cy, cx))
                for ny, nx in ((cy-1, cx), (cy+1, cx), (cy, cx-1), (cy, cx+1)):
                    if 0 <= ny < 88 and 0 <= nx < 160 and mask[ny, nx] and not visited[ny, nx]:
                        visited[ny, nx] = True
                        stack.append((ny, nx))
            ys, xs = zip(*points)
            height, width = max(ys)-min(ys)+1, max(xs)-min(xs)+1
            if len(points) >= 4 and 2 <= width <= 45 and 3 <= height <= 55 and height >= width*.6:
                candidates.append({'x': sum(xs)/len(xs), 'y': sum(ys)/len(ys),
                                   'pixels': len(points), 'width': width, 'height': height})
        target = max(candidates, key=lambda c: c['pixels'], default=None)
        # Low texture/change while commanding forward is a wall/stall cue,
        # not a metric distance estimate.
        view = image[:, 25:85:3, 35:125:3].astype(np.int16)
        change = None if self.previous is None else float(np.abs(view-self.previous).mean())
        self.previous = view
        return target, change

    def act(self, obs):
        self.age += 1
        m = dict(obs.measurements)
        image = np.frombuffer(obs.image, np.uint8).reshape(3, 120, 160)
        target, change = self.features(image)
        if self.mode != 'visual':
            target = None
        self.stuck = self.stuck + 1 if change is not None and change < 1.4 else 0
        if self.mode in ('wall', 'visual') and self.stuck >= 10:
            self.escape, self.stuck = 22, 0
            self.direction = self.random.choice((-1, 1))
        forward, back, left, right, fire, turn = 1, 0, 0, 0, 0, 0.
        state = 'explore'
        if self.mode == 'fire':
            forward, fire, state = 0, 1, 'fixed-fire'
        elif self.escape:
            self.escape -= 1
            forward, back, turn, state = 0, 1, self.direction*7., 'escape'
        elif target:
            # ViZDoom positive delta turns right. Horizontal FOV is 90 degrees.
            error = target['x'] - 79.5
            turn = float(np.clip(error*.55, -12., 12.))
            fire = int(abs(error) < max(7, target['width']*.7))
            forward = int(target['height'] < 26)
            state = 'aim'
        else:
            # Long straight segments plus seed-deterministic turns; no map plan.
            phase = self.age % 110
            if phase < 18:
                turn = self.direction*5.
            if phase == 0:
                self.direction = self.random.choice((-1, 1))
            fire = int(self.mode != 'visual')
        # Use public inventory only. Never select rockets/BFG (self/splash damage).
        weapon = next((w for w, ammo in ((6, 6), (4, 2), (3, 3), (2, 2))
                       if m.get(f'weapon{w}', 0) and m.get(f'ammo{ammo}', 0) > 0), 2)
        if self.mode == 'visual' and not m['ammo']:
            fire = 0
        if m['dead']:
            forward = back = left = right = fire = 0
            turn, state = 0., 'dead'
        self.last = {'state': state, 'candidate': target, 'image_change': change,
                     'stuck_samples': self.stuck, 'escape_remaining': self.escape}
        return SafeAction((forward, back, left, right, fire, 0, 0), turn, weapon)

    def close(self):
        pass


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--socket', type=Path, required=True)
    p.add_argument('--match-id', required=True)
    p.add_argument('--profile', default='duel-ai-vs-ai')
    p.add_argument('--profile-version', default='1.0.0')
    p.add_argument('--slot', type=int, required=True)
    p.add_argument('--seed', type=int, default=0)
    p.add_argument('--timeout', type=float, default=40)
    a = p.parse_args()
    # Distinct immutable image variants use a tiny mode file, not extra I/O.
    import os
    mode = os.environ['VALIDATION_MODE']
    io = STANDARD_PROFILES.resolve(a.profile, a.profile_version).io_for(a.slot)
    req = AgentRequirements(agent_profile_id='v29-'+mode, agent_profile_version='1.0.0', required_io=io)
    AgentRunner(connect(a.socket, a.timeout), a.match_id, req, VisualAgent(a.seed, mode)).run()


if __name__ == '__main__':
    main()

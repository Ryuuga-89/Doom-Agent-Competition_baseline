"""SF 2.1.1 doom_duel Agent Profile. Inputs are public Game I/O only."""

from importlib.resources import files
import json

import cv2
import numpy as np


ACTION_SIZES = (3, 3, 8, 2, 2, 2, 21)
BUTTONS = ('move_forward', 'move_backward', 'move_left', 'move_right', 'attack', 'speed', 'use')


def requirements(*, competition=False):
    profile = json.loads(files('vizdoom_training').joinpath('profiles/sf-doom-duel-1.0.0.json').read_text())
    if competition:
        profile['agent_profile_id'] = 'sf-doom-duel-competition'
        profile['required_io']['decision_interval'] = 4
    return profile


def policy_observation(image: bytes, measurements: dict) -> dict:
    """160x120 RGB8 CHW -> 128x72 RGB8 CHW, plus SF's float32 vector.

    Input normalization belongs to the checkpoint's SF model, not this adapter.
    """
    rgb = np.frombuffer(image, dtype=np.uint8).reshape(3, 120, 160).transpose(1, 2, 0)
    resized = cv2.resize(rgb, (128, 72), interpolation=cv2.INTER_NEAREST)
    m = measurements
    scaled_ammo = lambda value: min(max(0., value) / 15., 5.)
    values = [round(max(0, m['selected_weapon'])), scaled_ammo(m['ammo']),
              max(0., m['health']) / 30., m['armor'] / 30., m['user2'] / 10.,
              m['attack_ready'], m['player_count'] / 5.,
              *(max(0., m[f'weapon{i}']) for i in range(8)),
              *(scaled_ammo(m[f'ammo{i}']) for i in range(8))]
    return {'obs': np.ascontiguousarray(resized.transpose(2, 0, 1)),
            'measurements': np.array(values, dtype=np.float32)}


def validate_sf_action(action) -> tuple[int, ...]:
    """Validate and normalize an action in SF's discrete doom_duel space."""
    try:
        values = tuple(action)
    except TypeError as exc:
        raise ValueError('expected seven integer SF actions') from exc
    if (len(values) != 7
            or any(not isinstance(a, (int, np.integer)) or isinstance(a, (bool, np.bool_)) for a in values)
            or any(not 0 <= int(a) < n for a, n in zip(values, ACTION_SIZES))):
        raise ValueError('expected seven integer SF actions in range (3,3,8,2,2,2,21)')
    return tuple(map(int, values))


def game_action(action) -> dict:
    forward, strafe, weapon, attack, speed, use, turn = validate_sf_action(action)
    return {'buttons': [int(forward == 1), int(forward == 2), int(strafe == 2), int(strafe == 1),
                        attack, speed, use], 'weapon': weapon, 'turn_delta': -12.5 + 1.25 * turn}


class RepeatedPolicy:
    """Hold the entire action (including turn delta) for training env_frameskip tics.

    Death is not an SF episode boundary.
    """

    def __init__(self, policy, frameskip=4, *, decision_interval=1, allow_observation_gaps=False):
        if type(frameskip) is not int or frameskip < 1:
            raise ValueError('frameskip must be a positive integer')
        if type(decision_interval) is not int or decision_interval < 1 or frameskip % decision_interval:
            raise ValueError('checkpoint frameskip must be a multiple of the Game I/O decision interval')
        self.policy, self.frameskip = policy, frameskip
        self.decision_interval = decision_interval
        self.allow_observation_gaps = allow_observation_gaps
        self.reset()

    def reset(self):
        self.next_tic = None
        self.last_tic = None
        self.action = None
        self.policy.reset()

    def act(self, tic, image, measurements):
        if self.last_tic is not None:
            delta = tic - self.last_tic
            interval = self.decision_interval
            if not self.allow_observation_gaps and delta != interval:
                raise ValueError(f'expected consecutive K={interval} observations')
            if delta < interval or delta % interval:
                raise ValueError(f'invalid tic sequence for K={interval}')
        self.last_tic = tic
        if self.next_tic is None or tic >= self.next_tic:
            self.action = game_action(self.policy(policy_observation(image, measurements)))
            self.next_tic = tic + self.frameskip
        return self.action

"""Run ORIGINAL SF doom_duel engines with fixed actions, compare public adapters.

Run in a loopback-only Docker container, with an external wall timeout.
No Battle modules are used.
"""

import argparse
from hashlib import sha256
import json
from pathlib import Path

import numpy as np
import vizdoom as vzd
from sample_factory.utils.attr_dict import AttrDict
from sf_examples.vizdoom.doom.doom_params import default_doom_cfg
from sf_examples.vizdoom.doom.doom_utils import doom_env_by_name, make_doom_env_impl
from sf_examples.vizdoom.doom.multiplayer.doom_multiagent_wrapper import MultiAgentEnv

from vizdoom_training.sf_adapter import game_action, policy_observation, requirements


def validate(output):
    cfg = default_doom_cfg(env='doom_duel')
    cfg.pixel_format = 'CHW'
    spec = doom_env_by_name('doom_duel')
    envs = {}
    def make_env(player_id):
        env = make_doom_env_impl(spec, cfg, player_id=player_id, num_agents=2,
                                 max_num_players=2, num_bots=0, skip_frames=1)
        envs[player_id] = env
        return env
    env = MultiAgentEnv(2, make_env, AttrDict(worker_index=0, vector_index=0), 4, None)
    trace = []
    action_list = [
        [0,0,0,0,0,0,10], [1,1,1,1,1,1,0], [2,2,7,0,0,0,20],
        [1,2,2,1,0,0,9], [2,1,3,0,1,1,11], [0,0,4,1,0,1,5],
        [1,0,5,1,1,0,15], [0,2,6,0,1,1,10]]
    try:
        obs, _ = env.reset()
        starts = [envs[s].unwrapped.game.get_episode_time() for s in (0, 1)]
        for step in range(65):
            if step:
                actions = [action_list[(step - 1 + s) % len(action_list)] for s in (0, 1)]
                obs, _, terminated, truncated, _ = env.step(actions)
                assert not any(terminated) and not any(truncated)
            ticks = []
            for slot in (0, 1):
                game = envs[slot].unwrapped.game
                ticks.append(game.get_episode_time())
                m = {}
                for field in requirements()['required_io']['observation']['measurements']:
                    name = field['name']
                    variable = 'SELECTED_WEAPON_AMMO' if name == 'ammo' else name.upper()
                    m[name] = game.get_game_variable(getattr(vzd.GameVariable, variable))
                actual = policy_observation(game.get_state().screen_buffer.tobytes(), m)
                for key in ('obs', 'measurements'):
                    np.testing.assert_array_equal(actual[key], obs[slot][key])
                assert ticks[slot] - starts[slot] == step * 4
            trace.append({'step': step, 'ticks': ticks,
                          'image_sha256': [sha256(o['obs'].tobytes()).hexdigest() for o in obs],
                          'measurements': [o['measurements'].tolist() for o in obs]})
        result = {'original_sf': '2.1.1', 'vizdoom': vzd.__version__,
                  'fixed_action_sequence': action_list, 'decisions': 64, 'game_tics': 256,
                  'frameskip': 4, 'exact_image_and_measurements_comparisons': 130,
                  'trace': trace, 'passed': True}
    finally:
        env.close()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, indent=2) + '\n')
    print(json.dumps({k: v for k, v in result.items() if k != 'trace'}))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', required=True, type=Path)
    validate(parser.parse_args().output)

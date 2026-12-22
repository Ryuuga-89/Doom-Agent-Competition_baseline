"""Run with full Training dependencies; lightweight CI skips this module."""

import itertools
import json
from pathlib import Path

import pytest

np = pytest.importorskip('numpy')
pytest.importorskip('sample_factory')
import gymnasium as gym
from sample_factory.envs.env_wrappers import ResizeWrapper, PixelFormatChwWrapper
from sf_examples.vizdoom.doom.doom_gym import VizdoomEnv
from sf_examples.vizdoom.doom.action_space import doom_action_space_full_discretized
from sf_examples.vizdoom.doom.wrappers.additional_input import DoomAdditionalInput

from vizdoom_training.sf_adapter import ACTION_SIZES, game_action, policy_observation, requirements, RepeatedPolicy

ROOT = Path(__file__).resolve().parents[2]


class ImageEnv(gym.Env):
    observation_space = gym.spaces.Box(0, 255, (120, 160, 3), np.uint8)
    action_space = doom_action_space_full_discretized(with_use=True)


def sf_observation(image, info):
    env = ResizeWrapper(ImageEnv(), 128, 72, grayscale=False)
    resized = env._convert_obs(image.transpose(1, 2, 0))
    chw = PixelFormatChwWrapper(env).observation(resized)
    return DoomAdditionalInput(PixelFormatChwWrapper(env))._parse_info(chw, info.copy())


def sf_info(m):
    return {('SELECTED_WEAPON_AMMO' if key == 'ammo' else key.upper()): value
            for key, value in m.items()}


def test_every_action_matches_original():
    env = VizdoomEnv(doom_action_space_full_discretized(with_use=True), 'ssl2.cfg')
    for action in itertools.product(*(range(n) for n in ACTION_SIZES)):
        actual = game_action(action)
        # ssl2.cfg button order differs from Battle's public order.
        b = actual['buttons']
        engine = [b[0], b[1], b[3], b[2],
                  *(int(actual['weapon'] == i) for i in range(1, 8)),
                  b[4], b[5], b[6], actual['turn_delta']]
        assert engine == env._convert_actions(action)
    env.close()


@pytest.mark.parametrize('action', [[], [0]*6, [0]*8, [0,0,8,0,0,0,10],
                                   [0,0,0,0,0,0,-1], [0.]*7, [True]*7,
                                   [True,0,0,0,0,0,10], None])
def test_invalid_actions(action):
    with pytest.raises(ValueError):
        game_action(action)


@pytest.mark.parametrize('seed', range(10))
def test_observations_exact(seed):
    rng = np.random.default_rng(seed)
    image = rng.integers(0, 256, (3, 120, 160), dtype=np.uint8)
    m = {f['name']: (False if f['dtype'] == 'bool' else int(rng.integers(
        max(-1000, f['minimum']), min(10000, f['maximum']) + 1)))
         for f in requirements()['required_io']['observation']['measurements']}
    actual = policy_observation(image.tobytes(), m)
    expected = sf_observation(image, sf_info(m))
    for key in actual:
        np.testing.assert_array_equal(actual[key], expected[key])
        assert actual[key].dtype == expected[key].dtype
    assert actual['obs'].shape == (3, 72, 128)
    assert actual['obs'].min() == 0 and actual['obs'].max() == 255
    assert actual['measurements'].shape == (23,)


def test_exact_limits_and_order():
    m = {f['name']: 0 for f in requirements()['required_io']['observation']['measurements']}
    m.update(selected_weapon=-1, ammo=-1, health=-999, armor=200, user2=-123,
             attack_ready=1, player_count=2)
    m.update({f'weapon{i}': i for i in range(8)})
    m.update({f'ammo{i}': 15 * i for i in range(8)})
    obs = policy_observation(bytes(57600), m)
    np.testing.assert_array_equal(obs['measurements'], np.array([
        0, 0, 0, 200/30, -12.3, 1, .4, *range(8), 0, 1, 2, 3, 4, 5, 5, 5], dtype=np.float32))


def test_requirements_both_opponents():
    io = requirements()['required_io']
    for filename in ('duel-ai-vs-ai-1.0.0.json', 'duel-human-vs-ai-1.0.0.json'):
        profile = json.loads((ROOT / 'docs/examples' / filename).read_text())
        assert io['observation']['image'] == profile['players'][0]['rendering']['image']
        assert io['observation']['measurements'] == profile['players'][0]['measurements']
        assert io['action'] == profile['action']
        assert io['decision_interval'] == profile['decision_interval'] == 1
        assert io['ticrate'] == profile['rules']['ticrate'] == 35
    assert io == json.loads((ROOT / 'docs/examples/agent-requirements.json').read_text())['required_io']


def test_repetition_and_reset_without_death_reset():
    class Policy:
        def reset(self):
            self.calls = 0
        def __call__(self, observation):
            self.calls += 1
            return [0, 1, 7, 1, 1, 1, 20]
    policy = Policy()
    adapter = RepeatedPolicy(policy, 4)
    m = {f['name']: 0 for f in requirements()['required_io']['observation']['measurements']}
    for tic in range(7, 16):
        m['dead'] = tic == 10
        assert adapter.act(tic, bytes(57600), m)['turn_delta'] == 12.5
        assert policy.calls == (tic - 7) // 4 + 1
    adapter.reset()
    assert adapter.last_tic is None and policy.calls == 0
    adapter.act(1, bytes(57600), m)
    with pytest.raises(ValueError):
        adapter.act(3, bytes(57600), m)


def test_original_scenario_and_rules(monkeypatch):
    from hashlib import sha256
    import sf_examples.vizdoom.doom.doom_utils as utils
    import sf_examples.vizdoom.doom.multiplayer.doom_multiagent as multi
    from sf_examples.vizdoom.doom.doom_params import default_doom_cfg
    cfg = default_doom_cfg(env='doom_duel')
    assert (cfg.res_w, cfg.res_h, cfg.wide_aspect_ratio) == (128, 72, False)
    assert (cfg.env_frameskip, cfg.eval_env_frameskip, cfg.fps) == (4, 1, 35)
    spec = utils.doom_env_by_name('doom_duel')
    assert (spec.num_agents, spec.num_bots, spec.respawn_delay, spec.timelimit) == (2, 0, 2, 4.)
    profile = json.loads((ROOT / 'docs/examples/duel-ai-vs-ai-1.0.0.json').read_text())
    scenario_dir = Path(utils.__file__).parent / 'scenarios'
    for key in ('config', 'wad'):
        assert sha256((scenario_dir / profile['scenario'][key]).read_bytes()).hexdigest() == profile['scenario'][key + '_sha256']
    class Game:
        def __init__(self):
            self.args = []
        def add_game_args(self, value):
            self.args.extend(value.split())
        def get_ticrate(self):
            return 35
        def set_episode_timeout(self, value):
            self.timeout = value
    env = multi.VizdoomEnvMultiplayer(spec.action_space, 'ssl2.cfg', 0, 2, 2, 0, 1,
                                    respawn_delay=spec.respawn_delay, timelimit=spec.timelimit)
    game = Game()
    monkeypatch.setattr(env, '_create_doom_game', lambda mode: setattr(env, 'game', game))
    monkeypatch.setattr(env, '_game_init', lambda **kw: None)
    monkeypatch.setattr(multi, 'is_udp_port_available', lambda port: True)
    env._ensure_initialized()
    rules = profile['rules']
    expected = {'sv_forcerespawn': int(rules['force_respawn']),
                'sv_spawnfarthest': int(rules['spawn_farthest']),
                'sv_respawnprotect': int(rules['respawn_protect']),
                'sv_noautoaim': int(not rules['autoaim']), 'sv_nocrouch': int(not rules['crouch']),
                'sv_nojump': int(not rules['jump']), 'sv_nofreelook': int(not rules['freelook']),
                'sv_noexit': int(not rules['level_exit']),
                'viz_respawn_delay': rules['respawn_delay_tics'] // 35}
    for key, value in expected.items():
        assert game.args[game.args.index('+' + key) + 1] == str(value)
    assert '-deathmatch' in game.args
    assert game.args[game.args.index('-host') + 1] == '2'
    assert game.timeout == rules['episode_timeout'] == 8400
    # Fake game is not a DoomGame; do not call VizdoomEnv.close().
    env.game = None


def test_competition_profile_infers_at_every_four_tic_observation():
    competition = requirements(competition=True)
    game = json.loads((ROOT / 'docs/examples/competition-ai-vs-ai-1.0.0.json').read_text())
    assert competition['required_io']['decision_interval'] == game['decision_interval'] == 4

    class Policy:
        def reset(self):
            self.calls = 0

        def __call__(self, observation):
            self.calls += 1
            return [0, 0, 0, 0, 0, 0, 10]

    policy = Policy()
    adapter = RepeatedPolicy(policy, frameskip=4, decision_interval=4)
    measurements = {field['name']: 0 for field in competition['required_io']['observation']['measurements']}
    for tic in (1, 5, 9, 13):
        adapter.act(tic, bytes(57600), measurements)
    assert policy.calls == 4
    with pytest.raises(ValueError, match='consecutive K=4'):
        adapter.act(14, bytes(57600), measurements)
    with pytest.raises(ValueError, match='multiple'):
        RepeatedPolicy(policy, frameskip=2, decision_interval=4)

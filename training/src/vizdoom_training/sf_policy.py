"""Trusted SF checkpoint inference, CPU only. Never imported by Battle."""

import json
from pathlib import Path

import gymnasium as gym
import numpy as np
import torch

from sample_factory.algo.utils.action_distributions import argmax_actions
from sample_factory.algo.utils.rl_utils import prepare_and_normalize_obs
from sample_factory.model.actor_critic import create_actor_critic
from sample_factory.model.model_utils import get_rnn_size
from sample_factory.utils.attr_dict import AttrDict
from sf_examples.vizdoom.doom.action_space import doom_action_space_full_discretized
from sf_examples.vizdoom.doom.wrappers.additional_input import DoomAdditionalInput
from sf_examples.vizdoom.train_vizdoom import register_vizdoom_components


def policy_spaces():
    # Construct only the original wrapper's spaces; no Doom engine is started.
    env = gym.Env()
    env.observation_space = gym.spaces.Box(0, 255, (3, 72, 128), np.uint8)
    env.action_space = doom_action_space_full_discretized(with_use=True)
    wrapped = DoomAdditionalInput(env)
    return wrapped.observation_space, env.action_space


def make_sf_model(cfg):
    register_vizdoom_components()
    return create_actor_critic(cfg, *policy_spaces())


class CheckpointPolicy:
    def __init__(self, config: Path, checkpoint: Path, deterministic=False):
        self.cfg = AttrDict(json.loads(config.read_text()))
        cfg = self.cfg
        framestack = cfg.get('env_framestack', 1)
        if (cfg.env != 'doom_duel'
                or type(cfg.res_w) is not int or cfg.res_w != 128
                or type(cfg.res_h) is not int or cfg.res_h != 72
                or cfg.pixel_format != 'CHW'
                or type(cfg.wide_aspect_ratio) is not bool or cfg.wide_aspect_ratio
                or type(framestack) is not int or framestack != 1):
            raise ValueError('checkpoint does not match sf-doom-duel@1.0.0')
        if type(cfg.env_frameskip) is not int or cfg.env_frameskip < 1:
            raise ValueError('invalid checkpoint env_frameskip')
        cfg.device = 'cpu'
        torch.set_num_threads(1)
        self.model = make_sf_model(cfg)
        self.model.eval()
        self.model.model_to_device(torch.device('cpu'))
        # Only operator-prepared trusted SF checkpoints are supported.
        state = torch.load(checkpoint, map_location='cpu', weights_only=False)
        self.model.load_state_dict(state['model'], strict=True)
        self.deterministic = deterministic
        self.reset()

    def reset(self):
        self.rnn = torch.zeros((1, get_rnn_size(self.cfg)), dtype=torch.float32)

    @torch.no_grad()
    def __call__(self, observation):
        obs = {key: torch.from_numpy(value).unsqueeze(0) for key, value in observation.items()}
        normalized = prepare_and_normalize_obs(self.model, obs)
        output = self.model(normalized, self.rnn)
        actions = (argmax_actions(self.model.action_distribution()) if self.deterministic
                   else output['actions'])
        self.rnn = output['new_rnn_states']
        return actions[0].cpu().numpy().astype(np.int64)

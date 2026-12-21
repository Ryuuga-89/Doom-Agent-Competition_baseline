"""Create an UNTRAINED trusted SF checkpoint to test loading/inference plumbing."""

import argparse
import json
from pathlib import Path
import torch

from sample_factory.model.actor_critic import create_actor_critic
from sf_examples.vizdoom.doom.doom_params import default_doom_cfg
from sf_examples.vizdoom.train_vizdoom import register_vizdoom_components
from vizdoom_training.sf_policy import policy_spaces


def make_fixture(destination):
    torch.manual_seed(8)
    torch.set_num_threads(1)
    cfg = default_doom_cfg(env='doom_duel', experiment='issue8-untrained-fixture')
    cfg.device = 'cpu'
    cfg.pixel_format = 'CHW'
    cfg.use_rnn = True
    register_vizdoom_components()
    model = create_actor_critic(cfg, *policy_spaces())
    destination.mkdir(parents=True, exist_ok=True)
    (destination / 'config.json').write_text(json.dumps(vars(cfg), indent=2) + '\n')
    torch.save({'model': model.state_dict()}, destination / 'checkpoint.pth')
    print('UNTRAINED fixture:', destination)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('destination', type=Path)
    make_fixture(parser.parse_args().destination)

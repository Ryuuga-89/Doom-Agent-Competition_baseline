"""Run a standard Sample Factory doom_duel checkpoint through the competition Agent API."""

from pathlib import Path

import torch

from vizdoom_battle.game_io import SafeAction
from vizdoom_training.sf_adapter import RepeatedPolicy
from vizdoom_training.sf_policy import CheckpointPolicy


_WARMUP_MEASUREMENTS = {
    "health": 100,
    "armor": 0,
    "ammo": 0,
    "dead": False,
    "selected_weapon": 2,
    "user2": 0,
    "attack_ready": 1,
    "player_count": 2,
    **{f"weapon{i}": 0 for i in range(8)},
    **{f"ammo{i}": 0 for i in range(8)},
}


class SampleFactoryAgent:
    def __init__(self, seed):
        torch.manual_seed(seed)
        model_dir = Path(__file__).resolve().parent / "model"
        policy = CheckpointPolicy(model_dir / "config.json", model_dir / "checkpoint.pth")
        if policy.cfg.env_frameskip != 4:
            raise ValueError("competition requires a checkpoint trained with env_frameskip=4")
        self.policy = RepeatedPolicy(policy, frameskip=4, decision_interval=4, allow_observation_gaps=True)
        # Warm up OpenCV and PyTorch during PREPARE so the first match decision avoids cold-init latency.
        self.policy.act(0, bytes(3 * 120 * 160), _WARMUP_MEASUREMENTS)
        self.policy.reset()
        torch.manual_seed(seed)

    def reset(self, io):
        if io.decision_interval != 4:
            raise ValueError("expected a K=4 game profile")
        self.policy.reset()

    def act(self, observation):
        action = self.policy.act(observation.tic, observation.image, dict(observation.measurements))
        return SafeAction(tuple(action["buttons"]), action["turn_delta"], action["weapon"])

    def close(self):
        pass


def create_agent(seed):
    return SampleFactoryAgent(seed)

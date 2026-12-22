"""Example competition submission with no extra inference dependencies."""

from vizdoom_battle.agent_runner import RandomAgent


def create_agent(seed):
    """Construct the agent once during PREPARE. Replace this with your policy."""
    return RandomAgent(seed)

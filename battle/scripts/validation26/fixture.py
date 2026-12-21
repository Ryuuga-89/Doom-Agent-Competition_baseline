"""Issue #26 only: derived profiles, hash-only recorder, fixed-action agents.

Never installed into the production image. No engine/rule/transport code is copied.
"""
import hashlib
import json
from pathlib import Path

from vizdoom_battle.profiles import AI_VS_AI, HUMAN_VS_AI, GameProfile, ProfileRegistry


def profiles():
    result = [AI_VS_AI, HUMAN_VS_AI]
    for name, changes in {
        'v26-combat': {'ticks': 1050, 'combat': True},
        'v26-frag': {'ticks': 1050, 'combat': True, 'frag': 2},
        'v26-suicide': {'ticks': 1050},
        'v26-k2': {'ticks': 350, 'k': 2},
        'v26-k4': {'ticks': 350, 'k': 4},
        'v26-high': {'ticks': 350, 'high': True},
    }.items():
        data = AI_VS_AI.model_dump(mode='json')
        data['id'] = name
        data['rules']['episode_timeout'] = changes['ticks']
        data['decision_interval'] = changes.get('k', 1)
        if changes.get('high'):
            for player in data['players']:
                player['rendering']['image'].update(width=640, height=480)
        if changes.get('combat'):
            data['scenario']['wad_sha256'] = 'c5492477eb8d287ea72c334d1e82572e16901a78fd0af6effc02122f83157685'
            data['rules']['respawn_protect'] = False
            data['rules']['frag_limit'] = changes.get('frag', 0)
        result.append(GameProfile.model_validate(data))
    return tuple(result)


def install():
    # resolve_match's default is bound at definition time; patch that default,
    # leaving the real validation and all its imported aliases intact.
    from vizdoom_battle import match_config, profiles as module
    registry = ProfileRegistry(profiles())
    module.STANDARD_PROFILES = registry
    match_config.resolve_match.__defaults__ = (registry,)
    return registry


def server():
    install()
    from vizdoom_battle import container_entry, recording
    from vizdoom_battle.transport import Connection
    from vizdoom_battle.protocol import HEADER
    from vizdoom_battle.engine_workers import EngineWorkers
    wire = {'sent_bytes': 0, 'received_bytes': 0, 'sent_messages': 0, 'received_messages': 0}
    original_send, original_receive = Connection.send, Connection.receive
    def send(self, message):
        original_send(self, message)
        wire['sent_bytes'] += HEADER.size + len(message.payload)
        wire['sent_messages'] += 1
    def receive(self):
        message = original_receive(self)
        wire['received_bytes'] += HEADER.size + len(message.payload)
        wire['received_messages'] += 1
        return message
    Connection.send, Connection.receive = send, receive
    class HashRecorder(recording.Recorder):
        def observations(self, frames, initial=False):
            for slot, frame in enumerate(frames):
                obs = frame.observation
                if obs is not None:
                    self.write('observations', slot=slot, tic=obs.tic, initial=initial,
                               measurements=dict(obs.measurements),
                               image_sha256=hashlib.sha256(obs.image).hexdigest())
        def close(self):
            result = super().close()
            result['format'] = 'issue26-hash-jsonl-v1'
            result['wire'] = wire
            return result
    container_entry.Recorder = HashRecorder
    # A dedicated fault case exercises a real Engine worker SIGKILL, at first step.
    if json.loads(Path('/config/match.json').read_text())['match_id'] == 'v26-worker-kill':
        advance = EngineWorkers.advance
        def broken(self, *args, **kwargs):
            self.processes[1].kill()
            return advance(self, *args, **kwargs)
        EngineWorkers.advance = broken
    container_entry.main()


def agent():
    import argparse
    from vizdoom_battle.agent_runner import AgentRunner, RandomAgent
    from vizdoom_battle.game_io import SafeAction
    from vizdoom_battle.profiles import AgentRequirements
    from vizdoom_battle.transport import connect
    registry = install()
    parser = argparse.ArgumentParser()
    parser.add_argument('--socket', type=Path, required=True)
    parser.add_argument('--match-id', required=True)
    parser.add_argument('--profile', required=True)
    parser.add_argument('--profile-version', default='1.0.0')
    parser.add_argument('--slot', type=int, required=True)
    parser.add_argument('--seed', type=int, default=0)
    parser.add_argument('--timeout', type=float, default=40)
    parser.add_argument('--behavior', choices=['random', 'fire', 'suicide', 'sweep'], default='random')
    args = parser.parse_args()
    io = registry.resolve(args.profile, args.profile_version).io_for(args.slot)
    class Fixed(RandomAgent):
        def act(self, obs):
            if args.behavior == 'random':
                return super().act(obs)
            if args.behavior == 'suicide' and args.slot == 0:
                # Stand still and fire rockets after selecting slot 5; only public I/O.
                return SafeAction((0, 0, 0, 0, 1, 0, 0), 0., 5)
            if args.behavior == 'sweep':
                return SafeAction((1, 0, 0, 0, 1, 1, 0), 3., 0)
            return SafeAction((0, 0, 0, 0, 1, 0, 0), 0., 0)
    req = AgentRequirements(agent_profile_id='v26-' + args.behavior,
                            agent_profile_version='1.0.0', required_io=io)
    AgentRunner(connect(args.socket, args.timeout), args.match_id, req, Fixed(args.seed)).run()


if __name__ == '__main__':
    import sys
    if sys.argv[1:2] == ['server']:
        server()
    else:
        agent()

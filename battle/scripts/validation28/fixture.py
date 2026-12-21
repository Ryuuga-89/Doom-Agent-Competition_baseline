"""Trusted diagnostic fixture only; never changes the public Observation."""
import hashlib
import os
from pathlib import Path
import time

from vizdoom_battle import engine_workers as ew

PRIVATE_NAMES = ('POSITION_X', 'POSITION_Y', 'POSITION_Z', 'ANGLE', 'PITCH', 'ROLL',
                 'VELOCITY_X', 'VELOCITY_Y', 'VELOCITY_Z', 'PLAYER_NUMBER',
                 'FRAGCOUNT', 'DEATHCOUNT', 'HITCOUNT', 'DAMAGECOUNT')
_original_frame = ew._frame
_original_configure = ew.configure_game


def configure(game, profile, slot, assets, seed, port):
    _original_configure(game, profile, slot, assets, seed, port)
    mode = os.environ.get('V28_MODE', 'baseline')
    if mode in ('no-prediction', 'world-no-prediction'):
        game.add_game_args('+cl_noprediction 1')
    if mode.startswith('world'):
        game.set_objects_info_enabled(True)
    if mode == 'no-weapon-render':
        game.set_render_weapon(False)
    if mode == 'single':
        # Deliberate non-network control, not the production Game Profile.
        game.clear_game_args()
        game.add_game_args(f'+name P{slot}')


def frame(game, profile, slot, update):
    started = time.monotonic()
    result = _original_frame(game, profile, slot, update)
    if os.environ.get('V28_MODE') == 'hash-only':
        return result
    values = {name: game.get_game_variable(getattr(ew.vzd.GameVariable, name))
              for name in PRIVATE_NAMES}
    # Read only; unconfigured variables are available from shared game state.
    values['last_action'] = game.get_last_action()
    if os.environ.get('V28_MODE') in ('world', 'world-no-prediction', 'cmd', 'no-prediction', 'no-weapon-render', 'single', 'random-no-select', 'select-only', 'noop', 'move', 'turn', 'fire'):
        from native import read_native
        values.update(read_native(game.get_instance_id()))
    state = game.get_state()
    if os.environ.get('V28_MODE', '').startswith('world') and state is not None:
        values['players'] = sorted([o.position_x, o.position_y, o.position_z, o.angle, o.velocity_x, o.velocity_y, o.velocity_z]
                                   for o in state.objects if o.name == 'DoomPlayer')
    values['state_number'] = state.number if state is not None else None
    values['state_tic'] = state.tic if state is not None else None
    values['repeat_read_equal'] = values['POSITION_X'] == game.get_game_variable(ew.vzd.GameVariable.POSITION_X)
    object.__setattr__(result, 'diagnostic', values)
    object.__setattr__(result, 'probe_seconds', time.monotonic() - started)
    return result


# Executed on import in spawned workers as well as in the server.
ew.configure_game = configure
ew._frame = frame


def server():
    from vizdoom_battle import container_entry, recording

    class DiagnosticRecorder(recording.Recorder):
        def observations(self, frames, initial=False):
            for slot, item in enumerate(frames):
                obs = item.observation
                if obs is not None:
                    self.write('observations', slot=slot, tic=obs.tic, initial=initial,
                               measurements=dict(obs.measurements),
                               image_sha256=hashlib.sha256(obs.image).hexdigest(),
                               diagnostic=getattr(item, 'diagnostic', None),
                               probe_seconds=getattr(item, 'probe_seconds', None))
    container_entry.Recorder = DiagnosticRecorder
    container_entry.main()


def agent():
    import argparse
    import json
    from vizdoom_battle.agent_runner import AgentRunner, RandomAgent
    from vizdoom_battle.game_io import SafeAction
    from vizdoom_battle.profiles import AgentRequirements, AI_VS_AI
    from vizdoom_battle.transport import connect
    parser = argparse.ArgumentParser()
    parser.add_argument('--socket', type=Path, required=True)
    parser.add_argument('--match-id', required=True)
    parser.add_argument('--slot', type=int, required=True)
    parser.add_argument('--seed', type=int, required=True)
    parser.add_argument('--behavior', required=True)
    args = parser.parse_args()
    io = AI_VS_AI.io_for(args.slot)
    class Replay(RandomAgent):
        def reset(self, io):
            super().reset(io)
            path = Path(f'/app/actions-{args.seed - args.slot}.json')
            self.actions = json.loads(path.read_text())[str(args.slot)]
        def act(self, obs):
            if args.behavior == 'replay':
                data = self.actions[str(obs.tic)]
                return SafeAction(tuple(data['buttons']), data['turn_delta'], data['weapon'])
            if args.behavior == 'random-no-select':
                a = super().act(obs)
                return SafeAction(a.buttons, a.turn_delta, 0)
            if args.behavior == 'select-only':
                a = super().act(obs)
                return SafeAction((0,) * 7, 0., a.weapon)
            if args.behavior == 'move':
                return SafeAction((1, 0, 0, 0, 0, 0, 0), 0., 0)
            if args.behavior == 'turn':
                return SafeAction((0,) * 7, 3., 0)
            if args.behavior == 'fire':
                return SafeAction((0, 0, 0, 0, 1, 0, 0), 0., 0)
            return SafeAction((0,) * 7, 0., 0)
    req = AgentRequirements(agent_profile_id='v28-fixture', agent_profile_version='1.0.0', required_io=io)
    AgentRunner(connect(args.socket, 40.), args.match_id, req, Replay(args.seed)).run()


if __name__ == '__main__':
    import sys
    if sys.argv[1:2] == ['server']:
        server()
    else:
        agent()

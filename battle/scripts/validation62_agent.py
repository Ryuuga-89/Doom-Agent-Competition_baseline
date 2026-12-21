"""Docker verification Agent with controllable failures in preparation or RESET."""

import argparse
from contextlib import contextmanager
import os
from pathlib import Path
import socket
import sys
import time

from vizdoom_battle import agent_runner
from vizdoom_battle.participant_control import CONTROL_ENV, PREPARE, READY, START


def await_release():
    while not Path('/tmp/proceed').exists():
        time.sleep(.05)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--fixture', required=True, choices=('delay', 'fail', 'disconnect', 'reset'))
    options, sys.argv[1:] = parser.parse_known_args()
    if options.fixture == 'disconnect':
        with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as control:
            control.connect(os.environ[CONTROL_ENV])
            assert control.recv(32) == PREPARE
            control.sendall(READY)
            await_release()
        time.sleep(60)
        return

    control = None

    @contextmanager
    def hold_control():
        nonlocal control
        with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as control:
            control.connect(os.environ[CONTROL_ENV])
            assert control.recv(32) == PREPARE

            def ready():
                control.sendall(READY)
                assert control.recv(32) == START

            yield ready

    class FixtureAgent(agent_runner.RandomAgent):
        def __init__(self, seed):
            super().__init__(seed)
            if options.fixture in ('delay', 'fail'):
                await_release()
            if options.fixture == 'fail':
                raise RuntimeError('test preparation failure')

        def reset(self, io):
            if options.fixture == 'reset':
                Path('/tmp/reset-entered').touch()
                await_release()
                control.close()
                time.sleep(60)
            super().reset(io)

    if options.fixture == 'reset':
        agent_runner.agent_preparation = hold_control
    agent_runner.RandomAgent = FixtureAgent
    agent_runner.main()


if __name__ == '__main__':
    main()

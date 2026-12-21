"""Validation-only first-event profiling. No protocol or policy behavior changes."""
import json
import runpy
import sys
import threading
import time


def probe(mode):
    if mode == 'server' and sys.argv[1:3] == ['-m', 'vizdoom_battle.container_entry']:
        del sys.argv[1:3]  # Docker's normal Python command, consumed by this wrapper.
    seen = set()
    def emit(event):
        print('V35 ' + json.dumps({'event': event, 'unix': time.time(),
                                  'monotonic': time.monotonic()}), flush=True)
    emit('python_start')
    def profile(frame, event, arg):
        if 'server_exchange:return:0' in seen and 'server_exchange:return:1' in seen:
            sys.setprofile(None)
            return
        filename, name = frame.f_code.co_filename, frame.f_code.co_name
        label = None
        if event in ('call', 'return'):
            if name == '<module>':
                for module in ('torch/__init__.py', 'sample_factory/__init__.py',
                               'vizdoom_training/sf_adapter.py', 'vizdoom_training/sf_policy.py'):
                    if filename.endswith('/' + module):
                        label = module + ':' + event
            elif name == '__init__' and filename.endswith('/vizdoom_training/sf_policy.py'):
                label = 'checkpoint_policy:' + event
            elif name == 'load' and filename.endswith('/torch/serialization.py'):
                label = 'torch_load:' + event
            elif filename.endswith('/vizdoom_battle/transport.py') and name == 'accept':
                label = 'server_accept:' + event + ':' + str(frame.f_locals['self'].path)
            elif filename.endswith('/vizdoom_battle/agent_session.py') and name in ('initialize', 'reset', 'exchange'):
                label = 'server_' + name + ':' + event + ':' + str(frame.f_locals['self'].slot)
            elif filename.endswith('/vizdoom_training/sf_agent.py') and name in ('receive', 'send'):
                kind = frame.f_locals.get('kind', 'receive')
                label = 'client_' + name + ':' + str(kind) + ':' + event
            elif filename.endswith('/vizdoom_training/sf_agent.py') and name == 'decode_observation':
                label = 'first_observation:' + event
        elif event in ('c_call', 'c_return') and getattr(arg, '__name__', '') == 'connect':
            label = 'uds_connect:' + event
        if label and label not in seen:
            seen.add(label)
            emit(label)
            if label == 'client_send:4:return' or (
                    'server_exchange:return:0' in seen and 'server_exchange:return:1' in seen):
                sys.setprofile(None)
    sys.setprofile(profile)
    if mode == 'server':
        threading.setprofile(profile)
    try:
        runpy.run_module('vizdoom_training.sf_agent' if mode == 'sf' else
                         'vizdoom_battle.container_entry', run_name='__main__')
    finally:
        sys.setprofile(None)
        threading.setprofile(None)
        emit('python_end')


if __name__ == '__main__':
    mode = sys.argv.pop(1)
    probe(mode)

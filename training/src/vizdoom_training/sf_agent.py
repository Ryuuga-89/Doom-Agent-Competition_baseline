"""Independent Agent implementing docs/uds-protocol.md, protocol v1."""

import argparse
from contextlib import contextmanager, suppress
from hashlib import sha256
import json
import os
from pathlib import Path
import random
import socket
import struct
import time

from vizdoom_training.sf_adapter import ACTION_SIZES, RepeatedPolicy, requirements

HEADER = struct.Struct('!4sHH16sQI')


class Client:
    def __init__(self, sock, match_id, timeout):
        self.sock, self.key, self.timeout = sock, sha256(match_id.encode()).digest()[:16], timeout

    def exact(self, size, deadline):
        data = bytearray()
        while len(data) < size:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError('message deadline')
            self.sock.settimeout(remaining)
            part = self.sock.recv(size - len(data))
            if not part:
                raise EOFError('server disconnected')
            data.extend(part)
        return bytes(data)

    def receive(self, step):
        deadline = time.monotonic() + self.timeout
        magic, version, kind, key, sequence, size = HEADER.unpack(self.exact(HEADER.size, deadline))
        if (magic != b'VZBP' or version != 1 or key != self.key or sequence != step
                or kind not in range(1, 7) or size > (4 * 1024**2 if kind == 3 else 65536)):
            raise ValueError('invalid protocol header')
        return kind, self.exact(size, deadline)

    def send(self, kind, step, value):
        payload = json.dumps(value, allow_nan=False, separators=(',', ':')).encode()
        if len(payload) > 65536:
            raise ValueError('control payload too large')
        self.sock.settimeout(self.timeout)
        self.sock.sendall(HEADER.pack(b'VZBP', 1, kind, self.key, step, len(payload)) + payload)


def decode_observation(payload, io):
    fields = io['observation']['measurements']
    size = 8 + sum(1 if f['dtype'] == 'bool' else 8 for f in fields) + 3 * 120 * 160
    if len(payload) != size:
        raise ValueError('incorrect observation length')
    tic, = struct.unpack_from('!Q', payload)
    offset, measurements = 8, {}
    for field in fields:
        boolean = field['dtype'] == 'bool'
        value, = struct.unpack_from('!B' if boolean else '!q', payload, offset)
        offset += 1 if boolean else 8
        if boolean:
            if value not in (0, 1):
                raise ValueError('invalid boolean')
            value = bool(value)
        elif not field['minimum'] <= value <= field['maximum']:
            raise ValueError('measurement outside public range')
        measurements[field['name']] = value
    return tic, payload[offset:], measurements


def run(sock, match_id, slot, policy, timeout=40., *, competition=False):
    client = Client(sock, match_id, timeout)
    req = requirements(competition=competition)
    kind, payload = client.receive(0)
    offer = json.loads(payload)
    fingerprint = sha256(json.dumps(req['required_io'], sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    if (kind != 1 or not isinstance(offer, dict) or set(offer) != {
            'match_id', 'slot', 'profile_id', 'profile_version', 'io', 'fingerprint'}
            or offer['match_id'] != match_id or type(offer['slot']) is not int or offer['slot'] != slot
            or offer['io'] != req['required_io'] or offer['fingerprint'] != fingerprint):
        raise ValueError('incompatible INIT offer')
    client.send(1, 0, req)
    step, active = 0, False
    end_only = False
    while True:
        kind, payload = client.receive(step)
        if end_only and kind != 5:
            raise ValueError('expected MATCH_END after interrupted ACTION send')
        if kind == 2 and not active and step == 0 and json.loads(payload) == {}:
            policy.reset()
            client.send(2, 0, {})
            active = True
        elif kind == 3 and active:
            action = policy.act(*decode_observation(payload, req['required_io']))
            try:
                client.send(4, step, action)
            except (BrokenPipeError, ConnectionResetError):
                if not competition:
                    raise
                end_only = True
            step += 1
        elif kind == 5:
            end = json.loads(payload)
            if not isinstance(end, dict) or set(end) != {'reason'} or type(end['reason']) is not str:
                raise ValueError('invalid MATCH_END')
            return end['reason']
        else:
            raise ValueError('unexpected server message')


class RandomPolicy:
    """Adapter smoke test only; not a learned policy."""

    def __init__(self, seed):
        self.random = random.Random(seed)

    def reset(self):
        pass

    def __call__(self, observation):
        return [self.random.randrange(n) for n in ACTION_SIZES]


def load_policy(args):
    competition = args.profile == 'competition-ai-vs-ai'
    options = {'decision_interval': 4, 'allow_observation_gaps': True} if competition else {}
    if args.random:
        return RepeatedPolicy(RandomPolicy(args.seed), 4, **options)
    from vizdoom_training.sf_policy import CheckpointPolicy
    policy = CheckpointPolicy(args.config, args.checkpoint, args.deterministic)
    if competition and policy.cfg.env_frameskip != 4:
        raise ValueError('the competition Sample Factory adapter requires a frameskip=4 checkpoint')
    return RepeatedPolicy(policy, policy.cfg.env_frameskip, **options)


@contextmanager
def prepared_policy(args):
    path = os.environ.get('VIZDOOM_PREPARE_SOCKET')
    if path is None:
        yield load_policy(args)
        return

    # MatchRuntime owns the preparation and startup deadlines for this connection.
    with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as control:
        control.connect(path)
        if control.recv(32) != b'PREPARE 1':
            raise RuntimeError('invalid PREPARE message')
        try:
            policy = load_policy(args)
        except Exception:
            with suppress(OSError):
                control.sendall(b'FAILED 1')
            raise
        control.sendall(b'READY 1')
        if control.recv(32) != b'START 1':
            raise RuntimeError('invalid START message')
        yield policy


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--socket', type=Path, required=True)
    parser.add_argument('--match-id', required=True)
    parser.add_argument('--slot', type=int, choices=(0, 1), required=True)
    parser.add_argument('--profile')
    parser.add_argument('--profile-version')
    parser.add_argument('--seed', type=int, default=0)
    parser.add_argument('--timeout', type=float, default=40.)
    parser.add_argument('--config', type=Path, default=Path('/model/config.json'))
    parser.add_argument('--checkpoint', type=Path, default=Path('/model/checkpoint.pth'))
    parser.add_argument('--random', action='store_true')
    parser.add_argument('--deterministic', action='store_true')
    args = parser.parse_args()
    if args.timeout <= 0 or not args.timeout < float('inf'):
        parser.error('timeout must be finite and positive')
    with prepared_policy(args) as policy, socket.socket(socket.AF_UNIX) as sock:
        deadline = time.monotonic() + args.timeout
        while True:
            try:
                sock.connect(str(args.socket))
                break
            except (FileNotFoundError, ConnectionRefusedError):
                if time.monotonic() >= deadline:
                    raise TimeoutError('socket startup deadline')
                time.sleep(.01)
        options = {'competition': True} if args.profile == 'competition-ai-vs-ai' else {}
        print(json.dumps({'reason': run(sock, args.match_id, args.slot, policy, args.timeout, **options)}))


if __name__ == '__main__':
    main()

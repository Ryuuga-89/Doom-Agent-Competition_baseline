"""Public wire compatibility without importing Battle implementation."""

from concurrent.futures import ThreadPoolExecutor
import json
import socket
import struct
import sys
import threading
from hashlib import sha256
from types import SimpleNamespace

import pytest
pytest.importorskip('numpy')
pytest.importorskip('cv2')
from vizdoom_training.sf_adapter import RepeatedPolicy, requirements
from vizdoom_training import sf_agent
from vizdoom_training.sf_agent import Client, HEADER, RandomPolicy, decode_observation, run


def observation(tic=1):
    io = requirements()['required_io']
    m = [struct.pack('!B' if f['dtype'] == 'bool' else '!q',
                     2 if f['name'] == 'player_count' else 0)
         for f in io['observation']['measurements']]
    return struct.pack('!Q', tic) + b''.join(m) + bytes(57600)


def test_lifecycle():
    server, agent = socket.socketpair()
    errors = []
    def target():
        try:
            assert run(agent, 'test', 0, RepeatedPolicy(RandomPolicy(42)), 1.) == 'time_limit'
        except BaseException as exc:
            errors.append(exc)
        finally:
            agent.close()
    worker = threading.Thread(target=target)
    worker.start()
    try:
        wire = Client(server, 'test', 1.)
        io = requirements()['required_io']
        fingerprint = sha256(json.dumps(io, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        wire.send(1, 0, {'match_id': 'test', 'slot': 0, 'profile_id': 'duel-human-vs-ai',
                         'profile_version': '1.0.0', 'io': io, 'fingerprint': fingerprint})
        kind, payload = wire.receive(0)
        assert kind == 1 and json.loads(payload) == requirements()
        wire.send(2, 0, {})
        assert wire.receive(0) == (2, b'{}')
        for step in range(8):
            data = observation(step + 1)
            server.sendall(HEADER.pack(b'VZBP', 1, 3, wire.key, step, len(data)) + data)
            kind, payload = wire.receive(step)
            assert kind == 4 and len(json.loads(payload)['buttons']) == 7
        wire.send(5, 8, {'reason': 'time_limit'})
        worker.join(2.)
        assert not worker.is_alive() and not errors
    finally:
        server.close()
        worker.join(2.)


def test_competition_skipped_observations_and_end_during_inference():
    server, agent = socket.socketpair()
    policy = sf_agent.load_policy(SimpleNamespace(profile='competition-ai-vs-ai', random=True, seed=42))
    entered, release = threading.Event(), threading.Event()
    infer = policy.act

    def act(tic, image, measurements):
        if tic == 20:
            entered.set()
            assert release.wait(2.)
        return infer(tic, image, measurements)

    policy.act = act
    with agent, server, ThreadPoolExecutor(max_workers=1) as pool:
        game = pool.submit(run, agent, 'competition', 0, policy, 2., competition=True)
        try:
            wire = Client(server, 'competition', 2.)
            req = requirements(competition=True)
            io = req['required_io']
            fingerprint = sha256(json.dumps(io, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
            wire.send(1, 0, {'match_id': 'competition', 'slot': 0, 'profile_id': 'competition-ai-vs-ai',
                             'profile_version': '1.0.0', 'io': io, 'fingerprint': fingerprint})
            kind, payload = wire.receive(0)
            assert kind == 1 and json.loads(payload) == req
            wire.send(2, 0, {})
            assert wire.receive(0) == (2, b'{}')
            for step, tic in enumerate((0, 12, 20)):
                data = observation(tic)
                server.sendall(HEADER.pack(b'VZBP', 1, 3, wire.key, step, len(data)) + data)
                if tic != 20:
                    kind, payload = wire.receive(step)
                    assert kind == 4 and len(json.loads(payload)['buttons']) == 7
            assert entered.wait(2.)
            wire.send(5, 3, {'reason': 'time_limit'})
        finally:
            server.shutdown(socket.SHUT_RDWR)
            release.set()
        assert game.result() == 'time_limit'


@pytest.mark.parametrize('data', [b'', observation()[:-1], observation() + b'x'])
def test_bad_observation_length(data):
    with pytest.raises(ValueError):
        decode_observation(data, requirements()['required_io'])


@pytest.mark.parametrize('magic,version,kind,step,size', [
    (b'FAIL', 1, 1, 0, 0), (b'VZBP', 2, 1, 0, 0), (b'VZBP', 1, 9, 0, 0),
    (b'VZBP', 1, 1, 1, 0), (b'VZBP', 1, 1, 0, 65537)])
def test_bad_header(magic, version, kind, step, size):
    a, b = socket.socketpair()
    try:
        client = Client(a, 'test', .1)
        b.sendall(HEADER.pack(magic, version, kind, client.key, step, size))
        with pytest.raises(ValueError):
            client.receive(0)
    finally:
        a.close()
        b.close()


def test_disconnected_and_timeout():
    a, b = socket.socketpair()
    try:
        client = Client(a, 'test', .01)
        with pytest.raises(TimeoutError):
            client.receive(0)
        b.close()
        with pytest.raises(EOFError):
            client.receive(0)
    finally:
        a.close()
        b.close()


@pytest.mark.parametrize('case', ['start', 'load_failed', 'disconnected'])
def test_entrypoint_preparation(socket_dir, monkeypatch, case):
    control_path, game_path = socket_dir / 'control.sock', socket_dir / 'game.sock'
    monkeypatch.setattr(sys, 'argv', ['sf_agent', '--socket', str(game_path), '--match-id', 'test', '--slot', '0'])
    monkeypatch.setenv('VIZDOOM_PREPARE_SOCKET', str(control_path))
    loading, loaded = threading.Event(), threading.Event()

    def load(*args):
        loading.set()
        assert loaded.wait(3)
        if case == 'load_failed':
            raise ValueError('model load failed')
        return SimpleNamespace(cfg=SimpleNamespace(env_frameskip=4), reset=lambda: None)

    monkeypatch.setitem(sys.modules, 'vizdoom_training.sf_policy', SimpleNamespace(CheckpointPolicy=load))

    def play(sock, match_id, slot, policy, timeout):
        assert loaded.is_set() and policy.frameskip == 4
        sock.settimeout(3)
        assert sock.recv(1) == b'x'
        return 'time_limit'

    monkeypatch.setattr(sf_agent, 'run', play)
    with (socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as listener,
          socket.socket(socket.AF_UNIX) as game,
          ThreadPoolExecutor(max_workers=1) as executor):
        listener.bind(str(control_path))
        listener.listen()
        listener.settimeout(3)
        game.bind(str(game_path))
        game.listen()
        agent = executor.submit(sf_agent.main)
        peer, _ = listener.accept()
        with peer:
            assert not loading.is_set()
            peer.sendall(b'PREPARE 1')
            assert loading.wait(3)
            peer.settimeout(.05)
            with pytest.raises(TimeoutError):
                peer.recv(32)
            loaded.set()
            peer.settimeout(3)
            if case == 'load_failed':
                assert peer.recv(32) == b'FAILED 1'
                assert peer.recv(32) == b''
                with pytest.raises(ValueError, match='model load failed'):
                    agent.result(timeout=3)
                return
            assert peer.recv(32) == b'READY 1'
            game.settimeout(.05)
            with pytest.raises(TimeoutError):
                game.accept()
            if case == 'disconnected':
                peer.shutdown(socket.SHUT_RDWR)
                with pytest.raises(RuntimeError, match='invalid START'):
                    agent.result(timeout=3)
                return
            peer.sendall(b'START 1')
            game.settimeout(3)
            conn, _ = game.accept()
            with conn:
                peer.settimeout(.05)
                with pytest.raises(TimeoutError):
                    peer.recv(32)
                conn.sendall(b'x')
                agent.result(timeout=3)

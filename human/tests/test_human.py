import asyncio
from collections import deque
from contextlib import contextmanager
import json
from pathlib import Path
import tempfile
from time import monotonic, monotonic_ns

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from vizdoom_battle.game_io import PublicObservation, SafeAction
from vizdoom_battle.profiles import HUMAN_VS_AI

from vizdoom_human import server
from vizdoom_human.controller import HumanController
from vizdoom_human.server import COOKIE, HumanService, create_app, serve_join_info

IO = HUMAN_VS_AI.io_for(1)
ORIGIN = 'https://human.test'
DIST = Path(__file__).resolve().parents[1] / 'dist'


def observation(tic=0):
    return PublicObservation(tic, bytes(640 * 480 * 3),
                             tuple((f.name, False if f.dtype == 'bool' else max(f.minimum, 0))
                                   for f in IO.observation.measurements))


def state(**kwargs):
    return dict(active=True, keys=[], attack=False, dx=0., weapon=0) | kwargs


@contextmanager
def client(*, auth=True, **kwargs):
    service = HumanService('match1', 1, ORIGIN, **kwargs)
    with TestClient(create_app(service, DIST), base_url=ORIGIN) as test:
        test.headers['origin'] = ORIGIN
        secret = service.invite
        if auth:
            assert test.post(service.base + '/api/session', headers={'authorization': f'Bearer {secret}'}).status_code == 201
        yield service, test, secret


def ws(test, service, endpoint='control', **kwargs):
    return test.websocket_connect('wss://human.test' + service.base + '/ws/' + endpoint,
                                  headers={'origin': ORIGIN} | kwargs)


def send(control, generation, seq, **kwargs):
    control.send_json(dict(generation=generation, seq=seq) | state(**kwargs))
    return control.receive_json()


def test_safe_unauthenticated_ui_and_no_frame_or_control():
    with client(auth=False) as (service, test, _):
        response = test.get(service.base + '/')
        assert response.status_code == 200
        assert response.headers['cache-control'] == 'no-store'
        assert response.headers['referrer-policy'] == 'no-referrer'
        assert response.headers['x-content-type-options'] == 'nosniff'
        assert "frame-ancestors 'none'" in response.headers['content-security-policy']
        assert test.get(service.base + '/api/status').status_code == 401
        for endpoint in ('frames', 'control'):
            with pytest.raises(WebSocketDisconnect):
                with ws(test, service, endpoint):
                    pass


def test_control_rate_budget_recovers_after_one_second(monkeypatch):
    now = 10.
    monkeypatch.setattr(server, 'monotonic', lambda: now)
    messages = deque()
    assert all(server.rate_limit(messages, 120) for _ in range(120))
    now += .99
    assert not server.rate_limit(messages, 120)
    now = 11.
    assert server.rate_limit(messages, 120)
    assert list(messages) == [11.]


def test_scoped_single_use_invite_cookie_and_expiry():
    with client(auth=False) as (service, test, secret):
        auth = {'authorization': f'Bearer {secret}'}
        for base in ('/matches/other/slots/1', '/matches/match1/slots/0'):
            assert test.post(base + '/api/session', headers=auth).status_code == 404
        assert test.post(service.base + '/api/session', headers={'authorization': 'Bearer invalid'}).status_code == 401
        response = test.post(service.base + '/api/session', headers=auth)
        assert response.status_code == 201
        cookie = response.headers['set-cookie']
        assert all(value in cookie for value in ('Secure', 'HttpOnly', 'SameSite=strict', f'Path={service.base}/'))
        assert secret not in response.text and secret not in cookie
        assert service.join_info() == {'available': False}
        assert test.post(service.base + '/api/session', headers=auth).status_code == 401
        service.session_expires = monotonic() - 1
        assert test.get(service.base + '/api/status').status_code == 401
        with pytest.raises(WebSocketDisconnect):
            with ws(test, service):
                pass
    with client(auth=False) as (service, test, secret):
        service.invite_expires = monotonic() - 1
        assert test.post(service.base + '/api/session', headers={'authorization': f'Bearer {secret}'}).status_code == 401


def test_other_service_cannot_use_invite_or_cookie():
    with client() as (one, test1, _), client(auth=False) as (two, test2, secret2):
        assert test2.post(two.base + '/api/session', headers={'authorization': f'Bearer {one.session}'}).status_code == 401
        test2.cookies.set(COOKIE, one.session, domain='human.test', path=two.base + '/')
        assert test2.get(two.base + '/api/status').status_code == 401


@pytest.mark.parametrize('origin', ['', 'https://evil.test', 'http://human.test'])
def test_origin_rejected_for_login_and_ws(origin):
    with client() as (service, test, secret):
        assert test.post(service.base + '/api/session', headers={'origin': origin, 'authorization': f'Bearer {secret}'}).status_code == 403
        with pytest.raises(WebSocketDisconnect):
            with ws(test, service, origin=origin):
                pass


def test_host_query_csrf_and_login_rate_rejected():
    with client(auth=False) as (service, test, secret):
        auth = {'authorization': f'Bearer {secret}'}
        assert test.post(service.base + '/api/session', headers=auth | {'host': 'evil.test'}).status_code == 403
        assert test.post(service.base + '/api/session?invite=redacted', headers=auth).status_code == 403
        assert test.post(service.base + '/api/session', headers={'authorization': f'Bearer {secret}', 'origin': 'null'}).status_code == 403
        for _ in range(10):
            assert test.post(service.base + '/api/session').status_code == 401
        assert test.post(service.base + '/api/session').status_code == 429


def test_one_controller_and_media_and_fresh_generation():
    with client() as (service, test, _):
        service.controller.reset(IO)
        with ws(test, service) as control:
            generation = control.receive_json()['generation']
            assert not service.ready()
            with ws(test, service, 'frames') as media:
                with pytest.raises(WebSocketDisconnect):
                    with ws(test, service):
                        pass
                with pytest.raises(WebSocketDisconnect):
                    with ws(test, service, 'frames'):
                        pass
                send(control, generation, 1, keys=['w'], dx=20., weapon=2)
                assert service.ready()
                assert service.controller.act(observation()).buttons[0] == 1
        assert service.controller.act(observation(1)) == SafeAction((0,) * 7, 0., 0)
        with ws(test, service) as control:
            newer = control.receive_json()['generation']
            assert newer > generation
            send(control, newer, 1)
            assert service.controller.act(observation(2)) == SafeAction((0,) * 7, 0., 0)


@pytest.mark.parametrize('fault', ['generation', 'seq', 'schema', 'duplicate', 'inactive', 'nan', 'large', 'binary', 'flood'])
def test_invalid_messages_disconnect_and_neutralize(fault):
    with client() as (service, test, _):
        service.controller.reset(IO)
        with ws(test, service) as control:
            generation = control.receive_json()['generation']
            send(control, generation, 1, keys=['w'])
            event = dict(generation=generation, seq=2) | state()
            if fault == 'generation': event['generation'] += 1
            if fault == 'seq': event['seq'] = 1
            if fault == 'schema': event['keys'] = ['evil']
            if fault == 'duplicate': event['keys'] = ['w', 'w']
            if fault == 'inactive': event.update(active=False, attack=True)
            if fault == 'nan': event['dx'] = float('nan')
            if fault == 'flood': service.input_times.extend([monotonic()] * 120)
            if fault == 'large': control.send_text('x' * 1025)
            elif fault == 'binary': control.send_bytes(b'bad')
            else: control.send_text(json.dumps(event))
            with pytest.raises(WebSocketDisconnect):
                control.receive_json()
        assert service.controller.act(observation()) == SafeAction((0,) * 7, 0., 0)


def test_active_input_stales_and_session_revokes_connections():
    with client() as (service, test, _):
        with ws(test, service) as control:
            generation = control.receive_json()['generation']
            send(control, generation, 1)
            with pytest.raises(WebSocketDisconnect):
                control.receive_json()  # 250ms with no active heartbeat
        with ws(test, service) as control:
            control.receive_json()
            service.session_expires = 0
            with pytest.raises(WebSocketDisconnect):
                control.receive_json()


def test_only_latest_frame_credit_and_encoding():
    with client() as (service, test, _):
        service.controller.reset(IO)
        with ws(test, service, 'frames') as media:
            service.controller.act(observation(0))
            service.controller.act(observation(1))
            media.send_text('next -1')
            frame = media.receive_bytes()
            assert int.from_bytes(frame[:8]) == 1 and frame[8:10] == b'\xff\xd8'
            assert service.controller.frames_dropped == 1
            media.send_text('next 0')
            with pytest.raises(WebSocketDisconnect):
                media.receive_bytes()


def test_frame_pending_rejects_extra_credits():
    with client() as (service, test, _):
        with ws(test, service, 'frames') as media:
            media.send_text('next -1')
            media.send_text('next -1')
            with pytest.raises(WebSocketDisconnect):
                media.receive_bytes()


def test_video_disconnect_releases_operation_ownership():
    with client() as (service, test, _):
        service.controller.reset(IO)
        with ws(test, service) as control:
            generation = control.receive_json()['generation']
            with ws(test, service, 'frames'):
                send(control, generation, 1, keys=['w'])
                assert service.controller.act(observation()).buttons[0]
            with pytest.raises(WebSocketDisconnect):
                control.receive_json()
        assert service.controller.act(observation(1)) == SafeAction((0,) * 7, 0., 0)


def test_mapping_expiry_deadline_and_reset(monkeypatch):
    import vizdoom_battle.human_input as original
    now = monotonic_ns()
    monkeypatch.setattr(original.time, 'monotonic_ns', lambda: now)
    controller = HumanController()
    controller.receive(state(keys=['w']))  # Preparation input must not leak through RESET.
    controller.reset(IO)
    assert controller.act(observation()) == SafeAction((0,) * 7, 0., 0)
    controller.receive(state(keys=['w', 's', 'a', 'lshift', 'e'], attack=True, dx=200., weapon=7))
    assert controller.act(observation(1)) == SafeAction((0, 0, 1, 0, 1, 1, 1), 15., 7)
    assert controller.act(observation(2)) == SafeAction((0, 0, 1, 0, 1, 1, 1), 0., 0)
    now += 250_000_000
    assert controller.act(observation(3)) == SafeAction((0,) * 7, 0., 0)
    now += 4_750_000_000
    with pytest.raises(TimeoutError): controller.deadline()


def test_shutdown_revokes_all_state():
    service = HumanService('match1', 1, ORIGIN)
    secret = service.invite
    asyncio.run(service.close())
    assert service.invite is service.session is None
    assert service.join_info() == {'available': False} and not service.ready()
    assert service.controller.stopped.is_set() and service.controller.frame is None


@pytest.mark.parametrize('slot', [0, 1])
def test_join_peer_uid_and_scoped_information(slot):
    import os
    async def check():
        with tempfile.TemporaryDirectory(prefix='v63-', dir='/tmp') as directory:
            path = Path(directory) / 'join.sock'
            service = HumanService('match1', slot, ORIGIN)
            for uid, requested, allowed in ((os.getuid() + 1, slot, False),
                                            (os.getuid(), 1 - slot, False), (os.getuid(), slot, True)):
                server = await serve_join_info(service, path, uid)
                try:
                    reader, writer = await asyncio.open_unix_connection(path)
                    writer.write(f'JOIN {requested}\n'.encode('ascii'))
                    await writer.drain()
                    try: raw = await reader.readline()
                    except ConnectionResetError: raw = b''
                    if allowed:
                        data = json.loads(raw)
                        assert data['match_id'] == 'match1' and data['slot'] == slot
                        assert len(data['invite']) >= 43 and '?' not in data['url']
                    else: assert raw == b''
                    writer.close()
                    try: await writer.wait_closed()
                    except ConnectionResetError: pass
                finally:
                    server.close()
                    await server.wait_closed()
                    path.unlink(missing_ok=True)
    asyncio.run(check())

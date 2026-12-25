from dataclasses import replace
from pathlib import Path
import socket

import pytest

from vizdoom_ingress import Ingress, Route
from vizdoom_ingress import config
from vizdoom_ingress.owner import identity


@pytest.fixture
def owner(tmp_path):
    cert = tmp_path / 'cert'
    cert.touch()
    return Ingress(Path('/tmp/v64-unit-state'), 'https://127.0.0.1:18443', cert, cert)


@pytest.mark.parametrize('origin', [
    'http://127.0.0.1:443', 'https://evil.test:443', 'https://127.0.0.1',
    'https://127.0.0.1:443/', 'https://127.0.0.1:443?x=1',
    'https://u:p@127.0.0.1:443', 'https://127.0.0.1:443#x',
])
def test_local_exact_origin_only(tmp_path, origin):
    with pytest.raises(ValueError):
        Ingress(tmp_path, origin, tmp_path, tmp_path)


@pytest.mark.parametrize('match,slot', [('x/other', 1), ('../x', 1), ('x";', 1), ('x' * 65, 1), ('x', 2), ('x', True)])
def test_route_input_rejected(owner, match, slot):
    with pytest.raises(ValueError):
        owner.register(match, slot, Path('/unused'), 'unused')


def test_not_started_cannot_register(owner):
    with pytest.raises(RuntimeError):
        owner.register('match', 1, Path('/unused'), 'unused')


def test_only_real_socket_identity(socket_dir):
    path = socket_dir / 'web.sock'
    path.touch()
    with pytest.raises(ValueError):
        identity(path)
    path.unlink()
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind(str(path))
        assert identity(path) == identity(path)
        link = socket_dir / 'link'
        link.symlink_to(path)
        with pytest.raises(ValueError):
            identity(link)


def test_headers_and_targets_are_fixed_and_logs_disabled():
    edge = config.edge('127.0.0.1:8443')
    gate = config.gate('/matches/match/slots/1', '127.0.0.1:8443')
    for conf in (edge, gate):
        assert 'proxy_set_header Host $http_host;' in conf
        assert 'proxy_set_header Origin $http_origin;' in conf
        assert 'proxy_set_header X-Forwarded-Host "";' in conf
        assert 'access_log off;' in conf and 'error_log /dev/null' in conf
        assert 'proxy_buffering off;' in conf
        assert 'proxy_next_upstream off;' in conf
    assert '/routes/$match-$slot/front.sock' in edge
    assert 'proxy_pass http://unix:/human.sock;' in gate
    assert '$http_host' not in edge.split('proxy_pass')[1].split(';')[0]
    assert 'limit_req_status 429' in edge and 'limit_conn_status 429' in edge


def test_stale_route_is_idempotent(owner):
    route = Route('match', 1, 'gone', 'https://127.0.0.1:18443/matches/match/slots/1/')
    owner.unregister(route)
    assert owner.routes() == ()
    owner.unregister(replace(route, slot=0))


def test_lease_script_is_one_shot_and_expires():
    assert 'set -C' in config.WATCH
    assert '/lease/started' in config.WATCH
    assert '/lease/deadline' in config.WATCH
    assert 'kill -TERM' in config.WATCH


@pytest.fixture
def registered(socket_dir, monkeypatch):
    from vizdoom_ingress import owner as module
    cert = socket_dir / 'cert'
    cert.touch()
    state = socket_dir / 'ingress'
    state.mkdir()
    for part in ('used', 'routes', 'configs', 'leases'):
        (state / part).mkdir()
    service = Ingress(state, 'https://127.0.0.1:18443', cert, cert)
    service.file = (state / 'owner.lock').open('a')
    service.edge_started = 'start'
    human = socket_dir / 'human'
    human.mkdir()
    web = human / 'web.sock'
    listener = socket.socket(socket.AF_UNIX)
    listener.bind(str(web))
    record = {'Id': 'human-id', 'State': {'Running': True, 'StartedAt': 'start'},
              'Config': {'Cmd': ['--match-id', 'match', '--slot', '1', '--origin', service.origin, '--web-socket', '/web/web.sock']},
              'HostConfig': {'NetworkMode': 'none'},
              'Mounts': [{'Type': 'bind', 'Source': str(human), 'Destination': '/web'}]}
    sockets = []
    def fake_docker(*args, lock=None):
        if args[0] == 'create':
            assert lock is service.file
            mount = next(arg for arg in args if ',dst=/front,' in arg)
            directory = Path(mount.split(',src=', 1)[1].split(',dst=', 1)[0])
            front = socket.socket(socket.AF_UNIX)
            front.bind(str(directory / 'front.sock'))
            sockets.append(front)
            return 'relay-id'
        if args[0] == 'start':
            assert lock is service.file and args[1] == 'relay-id'
        return ''
    monkeypatch.setattr(module, 'docker', fake_docker)
    monkeypatch.setattr(module, 'inspect', lambda name: record)
    yield service, record, web
    for front in sockets: front.close()
    listener.close()
    service.file.close()


def test_register_tombstone_and_idempotent_unregister(registered):
    service, _, web = registered
    route = service.register('match', 1, web, 'human')
    assert route.url == service.origin + '/matches/match/slots/1/'
    assert service.routes() == (route,)
    assert (service.state / 'used/match').exists()
    service.unregister(route)
    service.unregister(route)
    assert not service.routes()
    assert not (service.state / 'routes/match-1').exists()
    with pytest.raises(FileExistsError):
        service.register('match', 1, web, 'human')


def test_forged_handle_cannot_revoke_live_route(registered):
    service, _, web = registered
    route = service.register('match', 1, web, 'human')
    with pytest.raises(ValueError):
        service.unregister(replace(route, match_id='other'))
    assert service.routes() == (route,)


def test_two_slots_share_only_their_live_group(registered):
    service, record, web = registered
    group = object()
    first = service.register('match', 1, web, 'human1', group=group)
    record['Id'] = 'human0-id'
    record['Config']['Cmd'][record['Config']['Cmd'].index('--slot') + 1] = '0'
    web0 = web.parent / 'other.sock'
    record['Config']['Cmd'][-1] = '/web/other.sock'
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind(str(web0))
        with pytest.raises(FileExistsError):
            service.register('match', 0, web0, 'human0', group=object())
        second = service.register('match', 0, web0, 'human0', group=group)
        assert second.url == service.origin + '/matches/match/slots/0/'
        assert service.routes() == (first, second)
        service.unregister(second)
        assert service.routes() == (first,)
        with pytest.raises(FileExistsError):
            service.register('match', 0, web0, 'human0', group=group)
        service.unregister(first)
        with pytest.raises(FileExistsError):
            service.register('match', 0, web0, 'human0', group=group)


@pytest.mark.parametrize('mismatch', ['origin', 'slot', 'mount', 'network', 'stopped'])
def test_human_contract_must_match_before_publication(registered, mismatch):
    service, record, web = registered
    if mismatch in ('origin', 'slot'):
        index = record['Config']['Cmd'].index('--' + mismatch)
        record['Config']['Cmd'][index + 1] = 'other'
    elif mismatch == 'mount': record['Mounts'] = []
    elif mismatch == 'network': record['HostConfig']['NetworkMode'] = 'bridge'
    else: record['State']['Running'] = False
    with pytest.raises(ValueError): service.register('match', 1, web, 'human')
    assert not service.routes()
    assert not (service.state / 'used/match').exists()


def test_existing_unrelated_directory_is_never_cleaned(tmp_path):
    state = tmp_path.parent / 'unrelated'
    state.mkdir(exist_ok=True, mode=0o700)
    keep = state / 'keep'
    keep.touch()
    service = Ingress(state, 'https://127.0.0.1:18443', tmp_path, tmp_path)
    with pytest.raises(ValueError): service.__enter__()
    assert keep.exists()


def test_offline_recovery_keeps_other_matches_and_retries(socket_dir, monkeypatch):
    from vizdoom_ingress import recovery
    from vizdoom_ingress.owner import LABEL, owner_names

    state = socket_dir / 'ingress'
    state.mkdir(mode=0o700)
    (state / 'ingress-v1').touch()
    match_state = socket_dir / 'match'
    match_state.mkdir()
    web = match_state / 'web.sock'
    listener = socket.socket(socket.AF_UNIX)
    listener.bind(str(web))
    listener.close()
    owner, edge, _ = owner_names(state)
    target, survivor = (state / 'routes' / name for name in ('match-1', 'survivor-0'))
    for directory in (target, survivor):
        directory.mkdir(parents=True)
        (directory / 'active').touch()
        (directory / 'front.sock').touch()
    used = state / 'used/survivor'
    used.mkdir(parents=True)
    (used / '0').touch()
    records = {
        name: {'Id': name, 'Name': '/' + name, 'Config': {'Labels': {LABEL: owner}}, 'Mounts': mounts}
        for name, mounts in (
            (edge, [_mount(state / 'routes', '/routes')]),
            ('relay', [_mount(target, '/front', rw=True), _mount(web, '/human.sock')]),
            ('survivor', [_mount(survivor, '/front', rw=True), _mount(socket_dir / 'other.sock', '/human.sock')]),
        )
    }

    def failing_docker(*args):
        if args[0] == 'ps':
            assert args[-1] == f'label={LABEL}={owner}'
            return '\n'.join(records)
        assert args == ('rm', '-f', 'relay') and not (target / 'active').exists()
        raise RuntimeError('simulated daemon failure')

    monkeypatch.setattr(recovery, 'docker', failing_docker)
    monkeypatch.setattr(recovery, 'inspect', records.__getitem__)
    with pytest.raises(RuntimeError, match='removal unverified: relay'):
        with recovery.revoke_routes(state, match_state, 'match', {1: web}):
            pytest.fail('Battle cleanup must wait for verified relay removal')
    assert (target / 'front.sock').exists() and (survivor / 'active').exists()

    def retry_docker(*args):
        if args[0] == 'ps':
            return '\n'.join(records)
        assert args == ('rm', '-f', 'relay')
        del records['relay']
        return ''

    monkeypatch.setattr(recovery, 'docker', retry_docker)
    for removed in (['relay'], []):
        with recovery.revoke_routes(state, match_state, 'match', {1: web}) as report:
            assert report == {'routes_revoked': ['match-1'], 'containers_removed': removed}
            assert not target.exists()
            assert sorted(records) == sorted([edge, 'survivor'])
            assert (survivor / 'active').exists()


def _mount(source, destination, *, rw=False):
    return {'Type': 'bind', 'Source': str(source), 'Destination': destination, 'RW': rw}


@pytest.mark.parametrize('paired', [False, True])
def test_offline_recovery_leaves_unverified_relay_unchanged(tmp_path, monkeypatch, paired):
    from vizdoom_ingress import recovery
    from vizdoom_ingress.owner import LABEL, Unverified, owner_names

    state = tmp_path / 'ingress'
    state.mkdir(mode=0o700)
    (state / 'ingress-v1').touch()
    match_state = tmp_path / 'match'
    if paired:
        (state / 'match-state').write_text(str(match_state) + '\n')
    route = state / 'routes/match-1'
    route.mkdir(parents=True)
    (route / 'active').touch()
    record = {'Id': 'relay', 'Name': '/relay', 'Config': {'Labels': {LABEL: owner_names(state)[0]}},
              'Mounts': [_mount(route, '/front', rw=True), _mount(tmp_path / 'other.sock', '/human.sock')]}
    monkeypatch.setattr(recovery, 'docker', lambda *args: 'relay' if args[0] == 'ps' else pytest.fail(args))
    monkeypatch.setattr(recovery, 'inspect', lambda _: record)
    expected = None if paired else {1: match_state / 'web.sock'}
    with pytest.raises(Unverified, match='route ownership unverified.*relay'):
        with recovery.revoke_routes(state, match_state, 'match', expected):
            pytest.fail('Battle recovery called with unconfirmed relay')
    assert (route / 'active').is_file()


def test_offline_recovery_rejects_wrong_pair_and_live_owner(tmp_path, monkeypatch):
    from vizdoom_ingress import recovery
    from vizdoom_ingress.owner import lock_state

    state = tmp_path / 'ingress'
    state.mkdir(mode=0o700)
    (state / 'ingress-v1').touch()
    match_state = tmp_path / 'match'
    (state / 'match-state').write_text(str(match_state) + '\n')
    monkeypatch.setattr(recovery, 'docker', lambda *args: pytest.fail('unverified owner touched Docker'))
    with pytest.raises(ValueError, match='different match state'):
        with recovery.revoke_routes(state, tmp_path / 'other'):
            pass
    with lock_state(state), pytest.raises(RuntimeError, match='already has an owner'):
        with recovery.revoke_routes(state, match_state):
            pass


def test_interrupted_creation_requires_the_daemon_event(tmp_path, monkeypatch):
    import json

    from vizdoom_ingress import owner as module

    operation = tmp_path / module.CREATION
    operation.write_text(json.dumps({'kind': 'container', 'name': 'edge', 'token': 'operation'}))
    labels = {module.LABEL: 'owned', module.CREATION_LABEL: 'operation'}
    monkeypatch.setattr(module, 'inspect', lambda _: {
        'Id': 'owned-id', 'Name': '/edge', 'Config': {'Labels': labels}})
    event = {'Type': 'container', 'Action': 'create', 'Actor': {'ID': 'other-id'}}
    monkeypatch.setattr(module, 'docker', lambda *args: 'owned-id' if args[0] == 'ps' else json.dumps(event))
    with pytest.raises(module.Unverified, match='creation unverified: container:edge'):
        module.check_creation(tmp_path, 'owned')
    assert operation.is_file()
    event['Actor']['ID'] = 'owned-id'
    module.check_creation(tmp_path, 'owned')
    assert not operation.exists()


def test_mount_option_injection_rejected():
    with pytest.raises(ValueError): Ingress._mount('/tmp/x,src=/secret', '/human.sock')


def test_missing_human_argument_rejected(registered):
    service, record, web = registered
    record['Config']['Cmd'] = ['--match-id']
    with pytest.raises(ValueError): service.register('match', 1, web, 'human')
    assert not service.routes()


def test_websocket_idle_budget_and_short_http_on_both_hops():
    # Human's CLI permits PREPARE <=600 and Game I/O operation timeout <=60.
    # connect, INIT recv/send, RESET recv/send, first OBS recv: six operations.
    assert config.WEBSOCKET_READ_SECONDS == 600 + 6 * 60 + 60
    edge = config.edge('127.0.0.1:8443')
    gate = config.gate('/matches/match/slots/1', '127.0.0.1:8443')
    for text in (edge, gate):
        assert text.count('proxy_read_timeout 15s;') == 1  # server default, inherited by HTTP
        assert 'proxy_connect_timeout 1s;' in text and 'proxy_send_timeout 2s;' in text
        assert 'client_header_timeout 2s;' in text and 'client_body_timeout 2s;' in text
        server, locations = text.split('        location ', 1)
        assert 'proxy_set_header Host $http_host;' in server
        assert 'proxy_set_header Origin $http_origin;' in server
        assert 'proxy_read_timeout 15s;' in server
        assert 'proxy_read_timeout 15s;' not in locations
    assert '/ws/(control|frames)$"' in edge
    assert edge.count('proxy_read_timeout 1020s;') == 1
    assert gate.count('proxy_read_timeout 1020s;') == 2
    for name in ('control', 'frames'):
        location = gate.split(f'location = /matches/match/slots/1/ws/{name} {{')[1].split('}')[0]
        assert 'proxy_read_timeout 1020s;' in location
        assert 'proxy_pass http://unix:/human.sock;' in location
    ordinary = gate.split('location ^~ /matches/match/slots/1/ {')[1].split('}')[0]
    assert 'proxy_read_timeout' not in ordinary

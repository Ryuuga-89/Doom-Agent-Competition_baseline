"""Both listeners consume one startup budget; partial sessions are always closed."""
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from vizdoom_battle import container_entry as entry


@pytest.mark.parametrize('second_at, completed', [(159., True), (161., False)])
def test_shared_startup_deadline_and_partial_cleanup(monkeypatch, tmp_path, second_at, completed):
    listeners, sessions, engines, controller = prepare_entry(monkeypatch, tmp_path, (100., 101., second_at))
    entry.main()
    listeners[0].accept.assert_called_once_with(timeout=59.)
    assert all(l.timeout == 10. and l.closed for l in listeners)
    if completed:
        listeners[1].accept.assert_called_once_with(timeout=1.)
        controller.run.assert_called_once()
    else:
        listeners[1].accept.assert_not_called()
        controller.run.assert_not_called()
    assert json.loads((tmp_path/'results/result.json').read_text())['completed'] == completed
    for session in sessions:
        session.close.assert_called_once()
    engines.close.assert_called_once()


def prepare_entry(monkeypatch, tmp_path, clock, *, competition=False):
    config = 'match-competition-ai-vs-ai.json' if competition else 'match-duel-ai-vs-ai.json'
    match_text = (Path(__file__).parents[2] / 'docs/examples' / config).read_text()
    for name in ('channels/0', 'channels/1', 'config', 'results', 'tmp'):
        (tmp_path/name).mkdir(parents=True, exist_ok=True)
    (tmp_path/'config/match.json').write_text(match_text)
    monkeypatch.setattr(entry, 'Path', lambda value: tmp_path/value.lstrip('/'))
    monkeypatch.setattr(entry.os, 'chown', lambda *args: None)
    monkeypatch.setattr('sys.argv', ['server', '--startup-timeout', '60'])
    clock = iter(clock)
    monkeypatch.setattr(entry.time, 'monotonic', lambda: next(clock))
    listeners, sessions = [], []
    class Listener:
        def __init__(self, directory, timeout):
            self.directory = directory
            directory.mkdir()
            self.path = directory/'agent.sock'
            self.path.touch()
            self.timeout = timeout
            self.accept = Mock(return_value=object())
            self.closed = False
            listeners.append(self)
        def __enter__(self):
            return self
        def __exit__(self, *args):
            self.closed = True
    def session(*args):
        value = Mock()
        sessions.append(value)
        return value
    engines = SimpleNamespace(cleanup={}, close=Mock())
    controller = Mock()
    controller.run.return_value.to_payload.return_value = {'completed': True}
    monkeypatch.setattr(entry, 'AgentListener', Listener)
    monkeypatch.setattr(entry, 'ServerSession', session)
    monkeypatch.setattr(entry, 'EngineWorkers', lambda *a: engines)
    monkeypatch.setattr(entry, 'MatchController', Mock(return_value=controller))
    monkeypatch.setattr(entry, 'Recorder', lambda *a: None)
    return listeners, sessions, engines, controller


@pytest.mark.parametrize('completed', [True, False])
def test_competition_exit_error_preserves_server_checkpoint(monkeypatch, tmp_path, completed):
    _, _, engines, controller = prepare_entry(monkeypatch, tmp_path, (100., 101., 102.), competition=True)
    primary = None if completed else {'phase': 'agents', 'slot': 1, 'type': 'ProtocolError'}
    payload = {'completed': completed, 'reason': 'time_limit' if completed else 'agent_error',
               'failure': primary, 'execution': {'match_started': True, 'game_completed': completed}}

    def run():
        entry.MatchController.call_args.kwargs['checkpoint'](SimpleNamespace(to_payload=lambda: payload))
        raise OSError('closing the match recorder failed')

    controller.run.side_effect = run
    engines.close.side_effect = RuntimeError('closing the engine failed')
    entry.main()
    assert json.loads((tmp_path / 'results/result.json').read_text()) == payload
    assert json.loads((tmp_path / 'results/finish.json').read_text()) == {
        'error': 'OSError', 'cleanup': {'errors': {'engine': 'RuntimeError'}}}

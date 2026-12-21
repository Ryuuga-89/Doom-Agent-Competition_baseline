"""SIGKILLの送信だけでEngine終了を報告しない。"""

from vizdoom_battle import process_utils


def test_wait_until_owned_engines_disappear(monkeypatch):
    scans = iter([{17: 'owned-instance'}, {17: 'owned-instance'}, {}])
    monkeypatch.setattr(process_utils, 'group_engines', lambda group: next(scans))
    assert process_utils.wait_for_engines([11], timeout=1) == {}


def test_report_engine_when_deadline_expires(monkeypatch):
    monkeypatch.setattr(process_utils, 'group_engines', lambda group: {17: 'owned-instance'})
    assert process_utils.wait_for_engines([11], timeout=.01) == {17: 'owned-instance'}


def test_human_child_dies_with_parent(tmp_path):
    """Exercise Linux parent-death signal without needing a display."""
    import os
    from pathlib import Path
    import signal
    import subprocess
    import sys
    import time
    from vizdoom_battle.ownership import process_identity
    # The wrapped module is replaced only in the test child, before calling the real helper.
    launcher = '''
import os, subprocess, sys, time
child = subprocess.Popen([sys.executable, '-c', "import time; from vizdoom_battle.process_utils import set_parent_death_signal; set_parent_death_signal(int(__import__('sys').argv[1])); time.sleep(60)", str(os.getpid())])
print(child.pid, flush=True)
time.sleep(60)
'''
    parent = subprocess.Popen([sys.executable, '-c', launcher], stdout=subprocess.PIPE, text=True)
    child = int(parent.stdout.readline())
    try:
        time.sleep(.2)
        assert process_identity(child)
        parent.kill()
        parent.wait(timeout=3)
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            path = Path(f'/proc/{child}/stat')
            try:
                state = path.read_text().rsplit(')', 1)[1].split()[0]
            except (FileNotFoundError, ProcessLookupError):
                # The child can disappear between lookup/open and read on procfs.
                break
            if state == 'Z':
                break
            time.sleep(.02)
        else:
            raise AssertionError('Human process survived owning worker SIGKILL')
    finally:
        if parent.poll() is None:
            parent.kill()
            parent.wait(timeout=3)
        try:
            os.kill(child, signal.SIGKILL)
        except ProcessLookupError:
            pass

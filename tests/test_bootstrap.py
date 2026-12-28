"""Owner-first launch checks without accessing real accounts or audio devices."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QApplication
from core import bootstrap


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    app.setQuitOnLastWindowClosed(False)
    return app


def test_script_entry_takes_lightweight_bootstrap_before_runtime_import():
    script = r'''
import runpy, sys, types, json
module=types.ModuleType('core.bootstrap')
module.launch=lambda: 0
sys.modules['core.bootstrap']=module
try:
    runpy.run_path('main.py',run_name='__main__')
except SystemExit as exc:
    assert exc.code==0
print(json.dumps({'runtime_loaded': 'google.genai' in sys.modules,
                  'ui_loaded': 'ui' in sys.modules,'numpy_loaded':'numpy' in sys.modules}))
'''
    result = subprocess.run([sys.executable, "-c", script], cwd=bootstrap.ROOT,
                            capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"runtime_loaded": False,
                                        "ui_loaded": False, "numpy_loaded": False}


def test_runtime_import_keeps_qt_responsive(qapp, monkeypatch):
    worker_threads = []
    runtime = SimpleNamespace(main=lambda **_: None)
    def slow_import(name):
        worker_threads.append(threading.get_ident())
        time.sleep(0.15)
        return runtime
    monkeypatch.setattr(bootstrap.importlib, "import_module", slow_import)
    ticks = []
    timer = QTimer()
    timer.timeout.connect(lambda: ticks.append(threading.get_ident()))
    timer.start(5)
    try:
        loaded, error = bootstrap._load_runtime()
        assert loaded is runtime and error is None
        assert worker_threads != [threading.get_ident()]
        assert len(ticks) >= 5
        assert set(ticks) == {threading.get_ident()}
    finally:
        timer.stop()


def test_cancel_while_runtime_imports_never_starts_it(qapp, monkeypatch):
    completed = threading.Event()
    started = threading.Event()
    def slow_import(name):
        started.set()
        time.sleep(0.1)
        completed.set()
        return SimpleNamespace(main=lambda **_: pytest.fail('runtime started'))
    monkeypatch.setattr(bootstrap.importlib, "import_module", slow_import)
    def cancel_when_started():
        widget = QApplication.activeModalWidget()
        if started.is_set() and widget is not None:
            widget.reject()
        else:
            QTimer.singleShot(5, cancel_when_started)
    QTimer.singleShot(5, cancel_when_started)
    assert bootstrap._load_runtime() == (None, None)
    assert completed.wait(2)
    qapp.processEvents()  # queued late completion is harmless after cancellation


def test_cancel_does_not_load_providers_and_releases_lock(qapp, tmp_path, monkeypatch):
    from core import launcher, owner_auth, owner_dialog
    fd = os.open(tmp_path / "instance", os.O_RDWR | os.O_CREAT, 0o600)
    monkeypatch.setattr(launcher, "acquire_instance_lock", lambda _: fd)
    auth = SimpleNamespace(revoke=lambda _: pytest.fail('no token was issued'))
    monkeypatch.setattr(owner_auth, "OwnerAuth", lambda: auth)
    monkeypatch.setattr(owner_dialog, "authenticate_owner", lambda _: None)
    monkeypatch.setattr(bootstrap, "_load_runtime", lambda: pytest.fail('loaded before unlock'))
    assert bootstrap.launch() == 0
    with pytest.raises(OSError):
        os.fstat(fd)


def test_cancel_loading_revokes_issued_session(qapp, tmp_path, monkeypatch):
    from core import launcher, owner_auth, owner_dialog
    fd = os.open(tmp_path / "instance", os.O_RDWR | os.O_CREAT, 0o600)
    revoked = []
    monkeypatch.setattr(launcher, "acquire_instance_lock", lambda _: fd)
    auth = SimpleNamespace(revoke=lambda token: revoked.append(token))
    monkeypatch.setattr(owner_auth, "OwnerAuth", lambda: auth)
    monkeypatch.setattr(owner_dialog, "authenticate_owner", lambda _: 'issued-token')
    monkeypatch.setattr(bootstrap, "_load_runtime", lambda: (None, None))
    assert bootstrap.launch() == 0
    assert revoked == ['issued-token']


@pytest.mark.parametrize("stage", ["owner_storage", "runtime"])
def test_unexpected_startup_failure_is_visible_and_releases_lock(
        qapp, tmp_path, monkeypatch, stage):
    from PyQt6.QtWidgets import QMessageBox
    from core import launcher, owner_auth, owner_dialog

    fd = os.open(tmp_path / "instance", os.O_RDWR | os.O_CREAT, 0o600)
    monkeypatch.setattr(launcher, "acquire_instance_lock", lambda _: fd)
    recorded, warnings, revoked = [], [], []
    monkeypatch.setattr(bootstrap, "_record_failure", lambda: recorded.append(True))
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args))

    def fail(**_):
        raise RuntimeError("private credential and storage details")

    auth = SimpleNamespace(revoke=lambda token: revoked.append(token))
    monkeypatch.setattr(owner_auth, "OwnerAuth", fail if stage == "owner_storage" else lambda: auth)
    monkeypatch.setattr(owner_dialog, "authenticate_owner", lambda _: "issued-token")
    monkeypatch.setattr(bootstrap, "_load_runtime", lambda: (SimpleNamespace(main=fail), None))

    assert bootstrap.launch() == 1
    assert recorded == [True]
    assert len(warnings) == 1
    assert "logs/startup.log" in warnings[0][2]
    assert "private" not in warnings[0][2]
    assert revoked == (["issued-token"] if stage == "runtime" else [])
    with pytest.raises(OSError):
        os.fstat(fd)


@pytest.mark.parametrize("value", ["", "invalid", "-4", "1", "4243", "１２", "9" * 5000])
def test_host_watch_ignores_missing_or_unrelated_parent(qapp, monkeypatch, value):
    monkeypatch.setenv("ZORVEX_NATIVE_HOST_PID", value)
    monkeypatch.setattr(bootstrap.os, "getppid", lambda: 4242)
    assert bootstrap._watch_native_host(qapp) is None


def test_host_watch_quits_only_after_actual_parent_exits(qapp, monkeypatch):
    parent_pid = [4242]
    quit_app = Mock()
    monkeypatch.setenv("ZORVEX_NATIVE_HOST_PID", "4242")
    monkeypatch.setattr(bootstrap.os, "getppid", lambda: parent_pid[0])
    monkeypatch.setattr(qapp, "quit", quit_app)
    timer = bootstrap._watch_native_host(qapp)
    try:
        assert timer.isActive()
        timer.timeout.emit()
        quit_app.assert_not_called()
        parent_pid[0] = 1
        timer.timeout.emit()
        quit_app.assert_called_once_with()
        assert not timer.isActive()
    finally:
        timer.stop()
        timer.deleteLater()


def test_host_death_unwinds_unlock_modal_before_app_event_loop(qapp, monkeypatch):
    from PyQt6.QtWidgets import QDialog

    parent_pid = [4242]
    monkeypatch.setenv("ZORVEX_NATIVE_HOST_PID", "4242")
    monkeypatch.setattr(bootstrap.os, "getppid", lambda: parent_pid[0])
    timer = bootstrap._watch_native_host(qapp)
    timer.setInterval(5)
    dialog = QDialog()
    fallback = QTimer()
    fallback.setSingleShot(True)
    fallback_used = []
    fallback.timeout.connect(lambda: (fallback_used.append(True), dialog.reject()))
    fallback.start(1000)
    QTimer.singleShot(10, lambda: parent_pid.__setitem__(0, 1))
    try:
        assert dialog.exec() == QDialog.DialogCode.Rejected
        assert not fallback_used
        assert not timer.isActive()
    finally:
        timer.stop()
        timer.deleteLater()
        fallback.stop()


def test_cancelled_unlock_stops_host_watch(qapp, tmp_path, monkeypatch):
    from core import launcher, owner_auth, owner_dialog

    fd = os.open(tmp_path / "instance", os.O_RDWR | os.O_CREAT, 0o600)
    timer = SimpleNamespace(stop=Mock(), deleteLater=Mock())
    monkeypatch.setattr(launcher, "acquire_instance_lock", lambda _: fd)
    monkeypatch.setattr(bootstrap, "_watch_native_host", lambda _: timer)
    monkeypatch.setattr(owner_auth, "OwnerAuth", lambda: SimpleNamespace())
    monkeypatch.setattr(owner_dialog, "authenticate_owner", lambda _: None)

    assert bootstrap.launch() == 0
    timer.stop.assert_called_once_with()
    timer.deleteLater.assert_called_once_with()

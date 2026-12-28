"""Exercise actual Qt log rendering under long entries and producer bursts."""
from __future__ import annotations

import os
import threading
import time
from types import MethodType, SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtWidgets import QApplication
from ui import LogWidget, MainWindow, ZorvexUI


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    app.setQuitOnLastWindowClosed(False)
    return app


def flush(qapp, log, timeout=2):
    deadline = time.monotonic() + timeout
    while log._flush_scheduled:
        qapp.processEvents()
        if time.monotonic() > deadline:
            raise AssertionError("Cosmetic log queue stalled current output")
    qapp.processEvents()


def test_long_entry_does_not_delay_next_result(qapp):
    log = LogWidget()
    try:
        log.append_log("Zorvex: " + "x" * 30_000)
        log.append_log("SYS: newest result is ready")
        flush(qapp, log)
        shown = log.toPlainText()
        assert "newest result is ready" in shown
        assert "[display shortened]" in shown
        assert len(shown) < 12_150
        assert not hasattr(log, "_tmr")  # no permanent typewriter/paint timer
    finally:
        log.deleteLater()


def test_worker_burst_uses_bounded_pending_storage_and_keeps_latest(qapp):
    log = LogWidget()
    try:
        window = SimpleNamespace(_log=log)
        window.write_log = MethodType(MainWindow.write_log, window)
        facade = SimpleNamespace(_win=window)
        worker = threading.Thread(target=lambda: [ZorvexUI.write_log(facade, f"SYS: burst {index:04d}")
                                                  for index in range(2000)])
        worker.start()
        worker.join(timeout=2)
        assert not worker.is_alive()
        assert len(log._pending) <= log._MAX_PENDING
        assert log._dropped > 0
        flush(qapp, log)
        shown = log.toPlainText()
        assert "burst 1999" in shown
        assert "burst 0000" not in shown
        assert "older entries during a burst" in shown
        assert not log._pending
    finally:
        log.deleteLater()


def test_display_scrollback_remains_bounded(qapp):
    log = LogWidget()
    try:
        for index in range(1200):
            log.append_log(f"You: entry {index}")
        flush(qapp, log)
        assert log.document().blockCount() <= 600
        shown = log.toPlainText()
        assert "entry 1199" in shown
        assert "entry 0\n" not in shown
    finally:
        log.deleteLater()

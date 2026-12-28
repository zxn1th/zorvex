"""Lightweight owner-first startup; load media/providers only after unlocking."""
from __future__ import annotations

import importlib
import os
from pathlib import Path
import signal
import sys
import threading
import traceback


ROOT = Path(__file__).resolve().parents[1]


def _record_failure() -> None:
    """Keep startup diagnostics private without turning a failure into another."""
    try:
        directory = ROOT / "logs"
        if directory.is_symlink():
            return
        directory.mkdir(exist_ok=True, mode=0o700)
        path = directory / "startup.log"
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(path, flags, 0o600)
        if os.name == "posix":
            os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "a", encoding="utf-8") as stream:
            traceback.print_exc(file=stream)
    except OSError:
        pass


def _watch_native_host(app):
    """Quit if our desktop host is force-closed, including during unlock.

    Only a matching immediate parent enables this lifecycle check. Direct
    terminal launches and stale or unrelated environment values are ignored.
    """
    value = os.environ.get("ZORVEX_NATIVE_HOST_PID", "")
    if len(value) > 10 or not value.isascii() or not value.isdigit():
        return None
    host_pid = int(value)
    if host_pid <= 1 or host_pid != os.getppid():
        return None
    from PyQt6.QtCore import QTimer
    from PyQt6.QtWidgets import QDialog

    timer = QTimer(app)
    timer.setInterval(1000)

    def check_host():
        # An exited parent reparents us to launchd. Comparing the actual parent
        # also avoids mistaking a reused host PID for the original process.
        if os.getppid() != host_pid:
            timer.stop()
            # Before app.exec starts, app.quit alone does not unwind the
            # owner's/loading dialog's local event loop. Reject it explicitly
            # along with any guest dialog open over it.
            modal = app.activeModalWidget()
            while isinstance(modal, QDialog):
                parent = modal.parentWidget()
                modal.reject()
                modal = parent
            app.quit()

    timer.timeout.connect(check_host)
    timer.start()
    return timer


def _load_runtime(parent=None):
    """Import the large runtime off Qt's thread, with cancellable feedback."""
    from PyQt6.QtCore import QObject, Qt, pyqtSignal
    from PyQt6.QtGui import QFont
    from PyQt6.QtWidgets import QApplication, QDialog, QLabel, QProgressBar, QPushButton, QVBoxLayout
    from core.interface_motion import reduce_motion

    QApplication.instance().setFont(QFont("Helvetica Neue", 12))

    class Loaded(QObject):
        ready = pyqtSignal(object, object)

    dialog = QDialog(parent)
    dialog.setFont(QFont("Helvetica Neue", 12))
    dialog.setModal(True)
    dialog.setWindowTitle("Zorvex")
    dialog.setFixedWidth(360)
    dialog.setStyleSheet("""
        QDialog { background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
                    stop:0 #181818, stop:1 #080808); color: #f3f3f3; }
        QLabel { color: #f3f3f3; background: transparent; }
        QProgressBar { border: none; background: #2c2c2c; border-radius: 3px; }
        QProgressBar::chunk { background: #d6d6d6; border-radius: 3px; }
        QPushButton { color: #dcdcdc; background: #202020; border: 1px solid #414141;
                      min-width: 76px; padding: 8px 13px; border-radius: 8px; }
        QPushButton:hover { background: #292929; border-color: #777777; }
        QPushButton:focus { border-color: #d0d0d0; }
        QPushButton:pressed { background: #171717; }
    """)
    layout = QVBoxLayout(dialog)
    layout.setContentsMargins(28, 26, 28, 22)
    layout.setSpacing(18)
    title = QLabel("Opening your workspace…")
    title.setStyleSheet("font-size: 18px; font-weight: 600;")
    layout.addWidget(title)
    progress = QProgressBar()
    progress.setRange(0, 100 if reduce_motion() else 0)
    progress.setValue(progress.maximum())
    progress.setTextVisible(False)
    progress.setFixedHeight(5)
    progress.setAccessibleName("Workspace loading")
    layout.addWidget(progress)
    cancel = QPushButton("Cancel")
    cancel.setCursor(Qt.CursorShape.PointingHandCursor)
    cancel.clicked.connect(dialog.reject)
    layout.addWidget(cancel, alignment=Qt.AlignmentFlag.AlignRight)
    result = []
    loader = Loaded(dialog)

    def loaded(module, error):
        result[:] = [module, error]
        dialog.accept()

    loader.ready.connect(loaded)

    def load():
        try:
            module, error = importlib.import_module("main"), None
        except Exception as exc:
            _record_failure()
            module, error = None, type(exc).__name__
        try:
            loader.ready.emit(module, error)
        except RuntimeError:
            pass  # The owner closed the loading dialog while import completed.

    # Finish the first paint before imports compete for the GIL. This also
    # makes cold font/widget setup part of showing the indicator, not a period
    # in which a nearly finished worker can close it before it ever appears.
    dialog.show()
    QApplication.processEvents()
    if not dialog.isVisible():
        return None, None
    threading.Thread(target=load, daemon=True, name="zorvex-runtime-load").start()
    accepted = dialog.exec() == QDialog.DialogCode.Accepted
    if not accepted or not result:
        return None, None
    return result[0], result[1]


def launch() -> int:
    if sys.platform not in {"darwin", "win32"}:
        print("Zorvex desktop controls are supported on macOS and Windows.", file=sys.stderr)
        return 1
    from core.launcher import acquire_instance_lock
    descriptor = acquire_instance_lock(ROOT)
    if descriptor is None:
        return 0
    app = auth = token = host_watch = None
    try:
        from PyQt6.QtWidgets import QApplication, QMessageBox
        from PyQt6.QtGui import QFont
        from core.owner_auth import OwnerAuth
        from core.owner_dialog import authenticate_owner

        app = QApplication.instance() or QApplication(sys.argv)
        app.setFont(QFont("Helvetica Neue", 12))
        app.setApplicationName("Zorvex")
        app.setOrganizationName("Zorvex")
        app.setQuitOnLastWindowClosed(False)
        host_watch = _watch_native_host(app)
        for signum in (signal.SIGINT, signal.SIGTERM):
            signal.signal(signum, lambda *_: app.quit())
        auth = OwnerAuth()
        trusted_session = getattr(auth, "trusted_session", lambda: None)
        token = trusted_session()
        if token is None:
            token = authenticate_owner(auth)
        if not token:
            return 0
        runtime, error = _load_runtime()
        if runtime is None:
            if token:
                auth.revoke(token)
            if error:
                QMessageBox.warning(None, "Zorvex couldn't start",
                                    "The workspace couldn't open. Details are in logs/startup.log.")
            return 1 if error else 0
        # Closing the final HUD should exit the main application event loop.
        app.setQuitOnLastWindowClosed(True)
        try:
            runtime.main(app=app, auth=auth, token=token)
        except Exception:
            auth.revoke(token)
            raise
        return 0
    except Exception:
        _record_failure()
        # Finder launches have no terminal. Keep an unexpected storage/runtime
        # failure visible, without placing private exception details in the UI.
        if app is not None:
            try:
                QMessageBox.warning(
                    None, "Zorvex couldn't start",
                    "Zorvex couldn't open. Close it and try again. "
                    "Technical details are in logs/startup.log.",
                )
            except Exception:
                pass  # A broken Qt session must not hide the original log.
        return 1
    finally:
        if host_watch is not None:
            host_watch.stop()
            host_watch.deleteLater()
        # The owner token is persisted in the OS credential store and expires
        # under the configured session policy. Explicit Lock revokes it.
        os.close(descriptor)

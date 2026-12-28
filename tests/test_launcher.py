"""Safe executable-chain checks for Finder launchers; no real app sessions."""
from __future__ import annotations

import json
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import time
from pathlib import PosixPath
from unittest.mock import Mock

import pytest

from core import launcher


ROOT = Path(__file__).resolve().parents[1]


def test_windows_venv_interpreter_uses_scripts_directory(monkeypatch, tmp_path):
    environment_python = tmp_path / ".venv" / "Scripts" / "python.exe"
    environment_python.parent.mkdir(parents=True)
    environment_python.write_text("fixture")
    environment_python.chmod(0o755)
    # Keep pathlib on its host path class while simulating Windows' venv layout.
    monkeypatch.setattr(launcher, "Path", PosixPath)
    monkeypatch.setattr(launcher.os, "name", "nt")

    assert launcher.select_python(tmp_path) == environment_python


def source_copy(tmp_path):
    root = tmp_path / "Zorvex's $project"
    (root / "core").mkdir(parents=True)
    (root / "scripts").mkdir()
    for name in ("core/launcher.py", "scripts/launch_zorvex.py", "scripts/macos_launcher.m"):
        shutil.copy2(ROOT / name, root / name)
    (root / "core/__init__.py").write_text("")
    (root / "core/owner_auth.py").write_text("# Read-only check fixture\n")
    (root / "core/owner_dialog.py").write_text("# Read-only check fixture\n")
    (root / "core/bootstrap.py").write_text("# Read-only check fixture\n")
    (root / "ui.py").write_text("# Read-only check fixture\n")
    (root / "main.py").write_text("raise RuntimeError('check must not launch main')\n")
    (root / ".venv").symlink_to(ROOT / ".venv", target_is_directory=True)
    return root


def test_generated_shortcut_runs_through_venv_from_any_directory(tmp_path):
    root = source_copy(tmp_path)
    desktop = tmp_path / "Other Desktop"
    app = launcher.create_macos_shortcut(root, desktop)
    info = plistlib.loads((app / "Contents/Info.plist").read_bytes())
    executable = app / "Contents/MacOS" / info["CFBundleExecutable"]
    result = subprocess.run([str(executable), "--check"], cwd=tmp_path,
                            capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
    data = json.loads(result.stdout)
    assert data["ready"] and data["environment_matches"]
    assert data["native_host"] and data["desktop_ready"]
    assert data["host_signature_valid"] and data["host_audio_entitlement"]
    assert data["native_host_pid"] > 1
    assert data["python"] == str(root / ".venv/bin/python")
    assert data["entrypoint"] == str(root / "main.py")
    assert not (root / "logs").exists()
    assert not (root / "memory").exists()
    assert info["CFBundleName"] == "Zorvex"
    assert os.access(executable, os.X_OK)


def test_recreating_unchanged_native_shortcut_preserves_signature(tmp_path):
    root = source_copy(tmp_path)
    app = launcher.create_macos_shortcut(root, tmp_path / "Desktop")
    path = app / "Contents/MacOS/Zorvex"
    original = path.read_bytes()
    launcher.create_macos_shortcut(root, tmp_path / "Desktop")
    assert path.read_bytes() == original


def test_native_host_signature_and_resource_entitlements(tmp_path):
    root = source_copy(tmp_path)
    app = launcher.create_macos_shortcut(root, tmp_path / "Desktop")
    verified = subprocess.run(["/usr/bin/codesign", "--verify", "--strict", str(app)],
                              capture_output=True, text=True, timeout=10)
    assert verified.returncode == 0, verified.stderr
    details = subprocess.run(["/usr/bin/codesign", "--display", "--entitlements", "-", "--xml", str(app)],
                             capture_output=True, timeout=10)
    entitlements = plistlib.loads(details.stdout)
    assert entitlements["com.apple.security.device.audio-input"] is True
    assert entitlements["com.apple.security.device.camera"] is True
    assert entitlements["com.apple.security.automation.apple-events"] is True
    info = plistlib.loads((app / "Contents/Info.plist").read_bytes())
    assert info["LSUIElement"] and info["NSMicrophoneUsageDescription"]


def test_native_build_failure_preserves_existing_shortcut(monkeypatch, tmp_path):
    root = source_copy(tmp_path)
    app = launcher.create_macos_shortcut(root, tmp_path / "Desktop")
    original = {str(path.relative_to(app)): path.read_bytes()
                for path in app.rglob("*") if path.is_file()}
    with (root / "scripts/macos_launcher.m").open("a") as stream:
        stream.write("\n// force a host rebuild\n")
    def failed(*_args):
        raise RuntimeError("compiler unavailable")
    monkeypatch.setattr(launcher, "_native_tool", failed)
    with pytest.raises(RuntimeError, match="compiler unavailable"):
        launcher.create_macos_shortcut(root, tmp_path / "Desktop")
    assert {str(path.relative_to(app)): path.read_bytes()
            for path in app.rglob("*") if path.is_file()} == original


def test_legacy_shell_shortcut_is_backed_up_as_bundle_resources(tmp_path):
    root = source_copy(tmp_path)
    app = tmp_path / "Desktop/Zorvex.app"
    macos = app / "Contents/MacOS"
    macos.mkdir(parents=True)
    original = b"#!/bin/sh\nexit 0\n"
    (macos / "Zorvex").write_bytes(original)
    (app / "Contents/Info.plist").write_bytes(plistlib.dumps({
        "CFBundleIdentifier": "com.zorvex.assistant"}))
    launcher.create_macos_shortcut(root, tmp_path / "Desktop")
    assert (app / "Contents/Resources/ShortcutBackup/OriginalLauncher.data").read_bytes() == original
    assert not (macos / "Zorvex.previous").exists()


def test_native_host_stays_parent_and_forwards_termination(tmp_path):
    root = source_copy(tmp_path)
    ready = root / "child.json"
    (root / "main.py").write_text(
        "import json,os,signal,sys,time\n"
        "from pathlib import Path\n"
        "signal.signal(signal.SIGTERM,lambda *_:sys.exit(23))\n"
        f"Path({str(ready)!r}).write_text(json.dumps({{'pid':os.getpid(),'ppid':os.getppid(),"
        "'host':os.environ.get('ZORVEX_NATIVE_HOST_PID')}))\n"
        "while True: time.sleep(.05)\n")
    app = launcher.create_macos_shortcut(root, tmp_path / "Desktop")
    host = subprocess.Popen([str(app / "Contents/MacOS/Zorvex")],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        deadline = time.monotonic() + 5
        while not ready.exists() and host.poll() is None and time.monotonic() < deadline:
            time.sleep(.01)
        assert ready.exists(), host.communicate(timeout=1)
        child = json.loads(ready.read_text())
        assert child["ppid"] == host.pid == int(child["host"])
        assert host.poll() is None
        host.terminate()
        assert host.wait(timeout=5) == 23
        with pytest.raises(ProcessLookupError):
            os.kill(child["pid"], 0)
    finally:
        if host.poll() is None:
            host.kill()
            host.wait(timeout=5)


def test_read_only_check_identifies_missing_owner_bootstrap(tmp_path):
    root = source_copy(tmp_path)
    (root / "core/bootstrap.py").unlink()
    result = launcher.launch_diagnostics(root)
    assert result["ready"] is False
    assert "core/bootstrap.py" in result["missing_files"]
    assert not (root / "logs").exists()


def test_permission_check_reports_launch_identity_without_starting_app(tmp_path):
    root = source_copy(tmp_path)
    (root / "core/macos_permissions.py").write_text(
        "def permission_status():\n"
        "    return {'accessibility': 'not_granted', 'screen_recording': 'authorized'}\n"
    )
    app = launcher.create_macos_shortcut(root, tmp_path / "Desktop")
    executable = app / "Contents/MacOS/Zorvex"
    result = subprocess.run([str(executable), "--check-permissions"], capture_output=True,
                            text=True, timeout=15, check=True)
    assert json.loads(result.stdout) == {
        "native_host_bundle": str(app),
        "permissions": {"accessibility": "not_granted", "screen_recording": "authorized"},
    }
    assert not (root / "logs").exists()


@pytest.mark.parametrize(("metadata", "error"), [
    ({"CFBundleIdentifier": "com.someone.else"}, "unrelated"),
    (["invalid app metadata"], "unrecognized"),
])
def test_unrecognized_application_is_preserved(tmp_path, metadata, error):
    root = source_copy(tmp_path)
    app = tmp_path / "Desktop/Zorvex.app/Contents"
    app.mkdir(parents=True)
    original = plistlib.dumps(metadata)
    (app / "Info.plist").write_bytes(original)
    with pytest.raises(RuntimeError, match=error):
        launcher.create_macos_shortcut(root, tmp_path / "Desktop")
    assert (app / "Info.plist").read_bytes() == original


def test_single_instance_is_nonblocking_and_released_on_process_exit(tmp_path):
    root = tmp_path / "root"
    script = (
        "from core.launcher import acquire_instance_lock; from pathlib import Path; import sys; "
        "fd=acquire_instance_lock(Path(sys.argv[1])); print('locked' if fd is not None else 'busy',flush=True); "
        "sys.stdin.readline() if len(sys.argv)>2 else None"
    )
    command = [sys.executable, "-c", script, str(root)]
    first = subprocess.Popen(command + ["hold"], cwd=ROOT, stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        assert first.stdout.readline().strip() == "locked"
        probe = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, timeout=5)
        assert probe.returncode == 0 and probe.stdout.strip() == "busy"
    finally:
        first.communicate("\n", timeout=5)
    again = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, timeout=5)
    assert again.returncode == 0 and again.stdout.strip() == "locked"
    assert (root / "logs/instance.lock").stat().st_mode & 0o777 == 0o600


def test_inherited_lock_is_adopted_across_exec(tmp_path):
    root = tmp_path / "root"
    second = (
        "from core.launcher import acquire_instance_lock; from pathlib import Path; import sys; "
        "print('adopted' if acquire_instance_lock(Path(sys.argv[1])) is not None else 'busy')"
    )
    first = (
        "from core.launcher import acquire_instance_lock; from pathlib import Path; import sys,os; "
        "assert acquire_instance_lock(Path(sys.argv[1])) is not None; "
        "os.execv(sys.executable,[sys.executable,'-c',sys.argv[2],sys.argv[1]])"
    )
    result = subprocess.run([sys.executable, "-c", first, str(root), second], cwd=ROOT,
                            capture_output=True, text=True, timeout=5)
    assert result.returncode == 0 and result.stdout.strip() == "adopted", result.stderr


def test_regular_launch_executes_main_in_checkout(monkeypatch, tmp_path):
    (tmp_path / "main.py").write_text("# Never executed in this test\n")
    monkeypatch.chdir(ROOT)
    monkeypatch.setattr(launcher, "select_python", lambda _: Path(sys.executable))
    monkeypatch.setattr(launcher, "acquire_instance_lock", lambda _: 5)
    redirect = Mock()
    monkeypatch.setattr(launcher, "redirect_launch_output", redirect)
    class Executed(Exception):
        pass
    calls = []
    def execute(binary, args):
        calls.append((binary, args, Path.cwd()))
        raise Executed
    monkeypatch.setattr(launcher.os, "execv", execute)
    with pytest.raises(Executed):
        launcher.launch([], root=tmp_path)
    assert calls == [(sys.executable, [sys.executable, str(tmp_path / "main.py")], tmp_path)]
    redirect.assert_called_once_with(tmp_path)
    assert os.environ["PYTHONFAULTHANDLER"] == "1"


def test_finder_launch_records_missing_entrypoint_before_exec(tmp_path):
    root = source_copy(tmp_path)
    app = launcher.create_macos_shortcut(root, tmp_path / "Desktop")
    (root / "main.py").unlink()
    result = subprocess.run([str(app / "Contents/MacOS/Zorvex")], cwd=tmp_path,
                            capture_output=True, text=True, timeout=15)
    assert result.returncode == 1
    log = root / "logs/launch.log"
    assert "Zorvex could not start: Zorvex main.py is missing" in log.read_text()
    assert log.stat().st_mode & 0o777 == 0o600
    assert not result.stdout and not result.stderr


def test_finder_launch_records_interpreter_failure_before_exec(monkeypatch, tmp_path):
    redirect = Mock()
    monkeypatch.setattr(launcher, "redirect_launch_output", redirect)
    def missing_python(_):
        redirect.assert_called_once_with(tmp_path)
        raise FileNotFoundError("No executable Python interpreter was found")
    monkeypatch.setattr(launcher, "select_python", missing_python)
    with pytest.raises(FileNotFoundError, match="interpreter"):
        launcher.launch([], root=tmp_path)


def test_log_rotation_and_symlink_rejection(monkeypatch, tmp_path):
    directory = tmp_path / "logs"
    directory.mkdir()
    log = directory / "launch.log"
    log.write_bytes(b"old log")
    monkeypatch.setattr(launcher, "_LOG_LIMIT", 1)
    monkeypatch.setattr(launcher.os, "dup2", lambda *_: None)
    launcher.redirect_launch_output(tmp_path)
    assert (directory / "launch.log.1").read_bytes() == b"old log"
    assert log.stat().st_mode & 0o777 == 0o600
    log.unlink()
    outside = tmp_path / "outside"
    outside.write_text("preserve")
    log.symlink_to(outside)
    with pytest.raises(RuntimeError, match="symbolic"):
        launcher.redirect_launch_output(tmp_path)
    assert outside.read_text() == "preserve"

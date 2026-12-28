"""Small, dependency-free launcher and native desktop shortcut support.

Importing this module never imports the UI, audio drivers, providers or owner
storage. The desktop bundle and direct startup share one process lock.
"""
from __future__ import annotations

import json
import hashlib
import os
import platform
from pathlib import Path
import plistlib
import shutil
import stat
import subprocess
import sys
import tempfile

_LOCK_ENV = "ZORVEX_LAUNCH_LOCK_FD"
_instance_fd: int | None = None
_instance_path: Path | None = None
_LOG_LIMIT = 2 * 1024 * 1024
MACOS_BUNDLE_ID = "com.zorvex.assistant"


def source_root() -> Path:
    return Path(__file__).resolve().parents[1]


def select_python(root: Path, fallback: str | Path | None = None) -> Path:
    """Prefer this checkout's environment; retain its venv symlink spelling."""
    root = Path(root).expanduser().absolute()
    environment_python = (root / ".venv" / "Scripts" / "python.exe" if os.name == "nt"
                          else root / ".venv" / "bin" / "python")
    if environment_python.is_file() and os.access(environment_python, os.X_OK):
        return environment_python
    chosen = Path(fallback or sys.executable).expanduser().absolute()
    if not chosen.is_file() or not os.access(chosen, os.X_OK):
        raise FileNotFoundError("No executable Python interpreter was found")
    return chosen


def _private_log_dir(root: Path) -> Path:
    directory = Path(root) / "logs"
    if directory.is_symlink():
        raise RuntimeError("The launch log directory must not be a symbolic link")
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    directory.chmod(0o700)
    return directory


def acquire_instance_lock(root: Path | None = None) -> int | None:
    """Hold one nonblocking instance lock through exec; None means already open.

    The descriptor is intentionally inherited by the app's exec. Calling this
    again from bootstrap adopts that same descriptor after checking its file.
    --check does not call this function or disturb the running assistant.
    """
    global _instance_fd, _instance_path
    path = _private_log_dir(Path(root or source_root())) / "instance.lock"
    if path.is_symlink():
        raise RuntimeError("The instance lock must not be a symbolic link")
    if _instance_fd is not None and _instance_path == path:
        try:
            if os.fstat(_instance_fd).st_ino == path.stat().st_ino:
                return _instance_fd
        except OSError:
            _instance_fd = None
            _instance_path = None

    inherited = os.environ.get(_LOCK_ENV, "")
    if os.name == "nt":
        import msvcrt
        try:
            fd = int(inherited)
            current, expected = os.fstat(fd), path.stat()
            recorded_pid = path.read_text(encoding="ascii").strip()
            if (not stat.S_ISREG(current.st_mode)
                    or (current.st_dev, current.st_ino) != (expected.st_dev, expected.st_ino)
                    or recorded_pid != str(os.getpid())):
                raise ValueError("Unrelated inherited descriptor")
        except (OSError, ValueError):
            fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
            try:
                if os.fstat(fd).st_size == 0:
                    os.write(fd, b"\0")
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            except OSError:
                os.close(fd)
                return None
    else:
        import fcntl
        try:
            fd = int(inherited)
            current, expected = os.fstat(fd), path.stat()
            if (not stat.S_ISREG(current.st_mode)
                    or (current.st_dev, current.st_ino) != (expected.st_dev, expected.st_ino)):
                raise ValueError("Unrelated inherited descriptor")
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (OSError, ValueError):
            fd = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                os.close(fd)
                return None
        os.fchmod(fd, 0o600)
    os.set_inheritable(fd, True)
    os.ftruncate(fd, 0)
    os.lseek(fd, 0, os.SEEK_SET)
    os.write(fd, str(os.getpid()).encode("ascii"))
    os.environ[_LOCK_ENV] = str(fd)
    _instance_fd, _instance_path = fd, path
    return fd


def redirect_launch_output(root: Path) -> Path:
    """Keep silent Finder launches diagnosable with bounded owner-only logs."""
    directory = _private_log_dir(root)
    path = directory / "launch.log"
    previous = directory / "launch.log.1"
    if path.is_symlink() or previous.is_symlink():
        raise RuntimeError("Launch log files must not be symbolic links")
    if path.exists() and path.stat().st_size >= _LOG_LIMIT:
        os.replace(path, previous)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND
                 | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        if os.name == "posix":
            os.fchmod(fd, 0o600)
        os.dup2(fd, 1)
        os.dup2(fd, 2)
    finally:
        if fd not in (1, 2):
            os.close(fd)
    return path


def _native_bundle_status(bundle: Path) -> dict:
    result = {"host_native_executable": False, "host_signature_valid": False,
              "host_audio_entitlement": False}
    try:
        with (bundle / "Contents/MacOS/Zorvex").open("rb") as stream:
            magic = stream.read(4)
        result["host_native_executable"] = magic in (
            b"\xfe\xed\xfa\xce", b"\xce\xfa\xed\xfe", b"\xfe\xed\xfa\xcf", b"\xcf\xfa\xed\xfe",
            b"\xca\xfe\xba\xbe", b"\xbe\xba\xfe\xca", b"\xca\xfe\xba\xbf", b"\xbf\xba\xfe\xca")
        if not result["host_native_executable"]:
            return result
        verified = subprocess.run(["/usr/bin/codesign", "--verify", "--strict", str(bundle)],
                                  capture_output=True, timeout=10)
        entitlement_check = subprocess.run(
            ["/usr/bin/codesign", "--display", "--entitlements", "-", "--xml", str(bundle)],
            capture_output=True, timeout=10)
        entitlements = plistlib.loads(entitlement_check.stdout) if not entitlement_check.returncode else {}
        result.update(host_signature_valid=verified.returncode == 0,
                      host_audio_entitlement=entitlements.get("com.apple.security.device.audio-input") is True)
    except (OSError, ValueError, plistlib.InvalidFileException, subprocess.TimeoutExpired):
        pass
    return result


def native_host_bundle() -> Path | None:
    """Identify the Zorvex app bundle for the currently running child."""
    try:
        pid = int(os.environ.get("ZORVEX_NATIVE_HOST_PID", "0"))
        if pid <= 1 or pid != os.getppid():
            return None
        bundle = Path(os.environ.get("ZORVEX_NATIVE_HOST_BUNDLE", ""))
        if not bundle.is_absolute() or bundle.suffix != ".app":
            return None
        info = plistlib.loads((bundle / "Contents/Info.plist").read_bytes())
        if isinstance(info, dict) and info.get("CFBundleIdentifier") == MACOS_BUNDLE_ID:
            return bundle
    except (OSError, ValueError, plistlib.InvalidFileException):
        return None
    return None


def _native_host_diagnostics() -> dict:
    """Inspect the actual parent host without requesting any OS permission."""
    result = {"native_host": False, "native_host_pid": None, "host_native_executable": False,
              "host_signature_valid": False, "host_audio_entitlement": False}
    bundle = native_host_bundle()
    if bundle is not None:
        result.update(native_host=True, native_host_pid=os.getppid(), **_native_bundle_status(bundle))
    return result


def launch_diagnostics(root: Path | None = None, *, require_native_host: bool = False) -> dict:
    """Read-only launch-chain check; no settings, auth, GUI or audio imports."""
    from importlib import metadata
    root = Path(root or source_root()).resolve()
    python = select_python(root)
    required = ("main.py", "ui.py", "core/owner_auth.py", "core/owner_dialog.py",
                "core/bootstrap.py", "scripts/launch_zorvex.py")
    missing = [name for name in required if not (root / name).is_file()]
    missing_packages = []
    for name in ("PyQt6", "numpy", "sounddevice", "google-genai", "cryptography"):
        try:
            metadata.version(name)
        except metadata.PackageNotFoundError:
            missing_packages.append(name)
    venv = root / ".venv"
    venv_selected = python.parent.parent == venv
    expected_environment = not venv_selected or Path(sys.prefix).resolve() == venv.resolve()
    host = _native_host_diagnostics()
    runtime_ready = not missing and not missing_packages and expected_environment
    native_host_required = require_native_host and sys.platform == "darwin"
    desktop_ready = runtime_ready and (
        all(host[key] for key in ("native_host", "host_native_executable",
                                  "host_signature_valid", "host_audio_entitlement"))
        if native_host_required else sys.platform in {"darwin", "win32"}
    )
    return {
        "ready": desktop_ready if require_native_host else runtime_ready,
        "runtime_ready": runtime_ready, "desktop_ready": desktop_ready, **host,
        "root": str(root), "python": str(python),
        "running_python": sys.executable, "entrypoint": str(root / "main.py"),
        "venv_selected": venv_selected, "environment_matches": expected_environment,
        "missing_files": missing, "missing_packages": missing_packages,
        "platform": platform.system(), "mode": "read_only_check",
    }


def launch(argv: list[str] | None = None, *, root: Path | None = None) -> int:
    """Launch the real app or inspect the exact shortcut chain with --check."""
    root = Path(root or source_root()).resolve()
    args = list(sys.argv[1:] if argv is None else argv)
    # LaunchServices may supply a process-serial-number argument to an app.
    args = [arg for arg in args if not arg.startswith("-psn_")]
    if args == ["--check"]:
        result = launch_diagnostics(root, require_native_host=True)
        print(json.dumps(result, indent=2))
        return 0 if result["ready"] else 1
    if args == ["--check-permissions"]:
        if sys.platform == "darwin":
            from core.macos_permissions import permission_status
            bundle = native_host_bundle()
            permissions = permission_status()
            bundle_path = str(bundle) if bundle else None
        elif sys.platform == "win32":
            from core.native_desktop import permissions as read_permissions
            permissions = read_permissions()
            bundle_path = None
        else:
            permissions, bundle_path = {}, None
        print(json.dumps({"native_host_bundle": bundle_path,
                          "permissions": permissions}, indent=2), flush=True)
        return 0
    if args:
        raise ValueError("The launcher accepts only --check or --check-permissions")
    # Finder does not show stderr. Establish private diagnostics before any
    # interpreter, entrypoint or lock checks can fail, not just before exec.
    redirect_launch_output(root)
    python = select_python(root)
    entrypoint = root / "main.py"
    if not entrypoint.is_file():
        raise FileNotFoundError("Zorvex main.py is missing from this checkout")
    if acquire_instance_lock(root) is None:
        print("Zorvex is already running.", file=sys.stderr)
        return 0
    os.chdir(root)
    os.environ["PYTHONUNBUFFERED"] = "1"
    # Native audio/Qt/PyObjC aborts bypass Python exception handlers. Preserve
    # their Python stacks in the same launch log for the next repair.
    os.environ["PYTHONFAULTHANDLER"] = "1"
    os.execv(str(python), [str(python), str(entrypoint)])
    return 0


def create_macos_shortcut(root: Path | None = None, desktop: Path | None = None) -> Path:
    """Build a signed native app host before replacing our Desktop shortcut.

    A shell script that execs Python loses its Zorvex TCC identity. The small
    native parent remains alive so microphone prompts belong to this app.
    """
    root = Path(root or source_root()).resolve()
    desktop = Path(desktop or Path.home() / "Desktop").expanduser()
    python = select_python(root)
    script = root / "scripts" / "launch_zorvex.py"
    host_source = root / "scripts" / "macos_launcher.m"
    if not script.is_file() or not (root / "main.py").is_file() or not host_source.is_file():
        raise FileNotFoundError("Restore main.py, scripts/launch_zorvex.py and scripts/macos_launcher.m first")
    if sys.platform != "darwin":
        raise RuntimeError("The native Desktop shortcut can only be built on macOS")
    app = desktop / "Zorvex.app"
    if app.is_symlink():
        raise RuntimeError("Refusing to replace a symbolic-link desktop shortcut")
    current = {}
    if app.exists():
        try:
            current = plistlib.loads((app / "Contents" / "Info.plist").read_bytes())
            if not isinstance(current, dict):
                raise ValueError("Invalid app metadata")
        except (OSError, ValueError, plistlib.InvalidFileException) as exc:
            raise RuntimeError("An unrecognized Zorvex.app exists; preserve or rename it first") from exc
        if current.get("CFBundleIdentifier") != MACOS_BUNDLE_ID:
            raise RuntimeError("Refusing to replace an unrelated application")
    for directory in (desktop, app, app / "Contents", app / "Contents/MacOS", app / "Contents/Resources",
                      app / "Contents/_CodeSignature", app / "Contents/Resources/ShortcutBackup"):
        if directory.is_symlink():
            raise RuntimeError("Shortcut directories must not be symbolic links")
    for relative in ("Contents/MacOS/Zorvex", "Contents/Info.plist", "Contents/Resources/AppIcon.icns",
                     "Contents/MacOS/Zorvex.previous", "Contents/Info.plist.previous",
                     "Contents/_CodeSignature/CodeResources"):
        if (app / relative).is_symlink():
            raise RuntimeError("Shortcut files must not be symbolic links")
    desktop.mkdir(parents=True, exist_ok=True)
    host_hash = hashlib.sha256(host_source.read_bytes()).hexdigest()
    icon = root / "config" / "zorvex.ico"
    icon_hash = hashlib.sha256(icon.read_bytes()).hexdigest() if icon.is_file() else ""
    info = {
        "CFBundleExecutable": "Zorvex", "CFBundleIdentifier": MACOS_BUNDLE_ID,
        "CFBundleName": "Zorvex", "CFBundleDisplayName": "Zorvex",
        "CFBundlePackageType": "APPL", "CFBundleVersion": "2.0",
        "NSMicrophoneUsageDescription": "Zorvex uses your microphone for voice conversations.",
        "NSCameraUsageDescription": "Zorvex uses the camera for requested sharing and optional local owner verification.",
        "NSAppleEventsUsageDescription": "Zorvex automates other applications only for your approved tasks.",
        "NSHighResolutionCapable": True, "LSUIElement": True,
        "ZorvexSourceRoot": str(root), "ZorvexPython": str(python),
        "ZorvexHostSourceSHA256": host_hash,
        "ZorvexIconSourceSHA256": icon_hash,
    }
    existing_host_valid = all(_native_bundle_status(app).values()) if current else False
    if (existing_host_valid
            and {key: value for key, value in current.items() if key != "CFBundleIconFile"} == info):
        return app  # Preserve its code identity and consent on no-op updates.
    with tempfile.TemporaryDirectory(prefix=".zorvex-build-", dir=desktop) as temporary:
        workspace = Path(temporary)
        staged = workspace / "Zorvex.app"
        if app.exists():
            shutil.copytree(app, staged, symlinks=True)
        contents = staged / "Contents"
        macos = contents / "MacOS"
        resources = contents / "Resources"
        macos.mkdir(parents=True, exist_ok=True)
        resources.mkdir(parents=True, exist_ok=True)
        launcher = macos / "Zorvex"
        plist = contents / "Info.plist"
        backup_dir = resources / "ShortcutBackup"
        for path, backup_name in ((launcher, "OriginalLauncher.data"), (plist, "OriginalInfo.plist")):
            if path.exists():
                backup_dir.mkdir(exist_ok=True)
                backup = backup_dir / backup_name
                if backup.is_symlink():
                    raise RuntimeError("Shortcut backups must not be symbolic links")
                legacy = path.with_name(path.name + ".previous")
                if not backup.exists():
                    backup.write_bytes((legacy if legacy.exists() else path).read_bytes())
                legacy.unlink(missing_ok=True)
        # Keep an unchanged host executable: a stable native signature avoids
        # needlessly invalidating microphone consent when recreating a shortcut.
        reuse_host = existing_host_valid and current.get("ZorvexHostSourceSHA256") == host_hash
        if not reuse_host:
            _native_tool(["/usr/bin/xcrun", "clang", "-O2", "-fobjc-arc", "-framework", "Foundation",
                          str(host_source), "-o", str(launcher)], "build native host")
            launcher.chmod(0o755)
        if icon.is_file():
            try:
                from PIL import Image
                with Image.open(icon) as image:
                    image.save(resources / "AppIcon.icns", format="ICNS")
                info["CFBundleIconFile"] = "AppIcon"
            except (ImportError, OSError, ValueError):
                pass
        _atomic_write(plist, plistlib.dumps(info), 0o644)
        entitlements = workspace / "entitlements.plist"
        entitlements.write_bytes(plistlib.dumps({
            "com.apple.security.device.audio-input": True,
            "com.apple.security.device.camera": True,
            "com.apple.security.automation.apple-events": True,
        }))
        _native_tool(["/usr/bin/codesign", "--force", "--sign", "-", "--options", "runtime",
                      "--timestamp=none", "--entitlements", str(entitlements), str(staged)], "sign native host")
        _native_tool(["/usr/bin/codesign", "--verify", "--strict", str(staged)], "verify native host")
        # Only a fully built and verified bundle reaches the Desktop. Roll back
        # the rename if installation fails; compilation/signing leave it intact.
        previous = workspace / "previous.app"
        if app.exists():
            app.rename(previous)
        try:
            staged.rename(app)
        except OSError:
            if previous.exists():
                previous.rename(app)
            raise
    return app


def _native_tool(command: list[str], operation: str) -> None:
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"Could not {operation}. Install the Xcode Command Line Tools and try again.") from exc
    if result.returncode:
        detail = (result.stderr or result.stdout).strip()[-1500:]
        raise RuntimeError(f"Could not {operation}: {detail or 'native build tool failed'}")


def _atomic_write(path: Path, payload: bytes, mode: int) -> None:
    fd, temporary = tempfile.mkstemp(prefix=".zorvex-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fchmod(stream.fileno(), mode)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)

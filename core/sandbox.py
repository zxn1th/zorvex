"""Bounded child-process execution with credential scrubbing and cancellation."""
from __future__ import annotations

import os
import signal
import threading
import time
import weakref
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import subprocess

_STREAM_DEFAULT = object()


def __getattr__(name):
    """Keep legacy/test patch points available without eager heavy imports."""
    if name in {"json", "shutil", "subprocess", "sys", "tempfile"}:
        import importlib
        module = importlib.import_module(name)
        globals()[name] = module
        return module
    raise AttributeError(name)


class ExecutionCancelled(RuntimeError):
    """Raised when a caller cancels an operation before it can finish."""


class CancellationToken:
    """Thread-safe cancellation state shared by async workers and child processes."""

    _instances = weakref.WeakSet()
    _instances_lock = threading.Lock()

    def __init__(self):
        self._event = threading.Event()
        self._lock = threading.RLock()
        self._reason = "cancelled"
        self._processes: dict[int, tuple[subprocess.Popen, threading.Timer | None]] = {}
        with self._instances_lock:
            self._instances.add(self)

    @classmethod
    def cancel_all(cls, reason: str = "application shutdown") -> None:
        """Cancel every live operation token and its registered process groups."""
        with cls._instances_lock:
            active = tuple(cls._instances)
        for token in active:
            token.cancel(reason)

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    @property
    def reason(self) -> str:
        with self._lock:
            return self._reason

    def check(self) -> None:
        if self.cancelled:
            raise ExecutionCancelled(self.reason)

    def register(self, process: subprocess.Popen, grace: float = 1.0) -> bool:
        """Register a process, terminating it immediately if cancellation won the race."""
        with self._lock:
            if self._event.is_set():
                terminate_process_tree(process, grace=grace)
                return False
            self._processes[process.pid] = (process, None)
            return True

    def unregister(self, process: subprocess.Popen) -> None:
        with self._lock:
            entry = self._processes.pop(process.pid, None)
            if entry and entry[1] and not _process_group_alive(process.pid):
                entry[1].cancel()

    def cancel(self, reason: str = "cancelled", grace: float = 1.0) -> None:
        with self._lock:
            if self._event.is_set():
                return
            self._reason = str(reason or "cancelled")[:160]
            self._event.set()
            for pid, (process, _) in tuple(self._processes.items()):
                if process.poll() is not None and not _process_group_alive(pid):
                    self._processes.pop(pid, None)
                    continue
                _send_terminate(process)
                timer = threading.Timer(max(0.05, grace), _send_kill, args=(process,))
                timer.daemon = True
                timer.start()
                self._processes[pid] = (process, timer)


def _send_terminate(process: subprocess.Popen) -> None:
    try:
        if os.name == "posix":
            os.killpg(process.pid, signal.SIGTERM)
        else:
            if process.poll() is not None:
                return
            process.terminate()
    except ProcessLookupError:
        pass
    except OSError:
        try:
            process.terminate()
        except OSError:
            pass


def _send_kill(process: subprocess.Popen) -> None:
    try:
        if os.name == "posix":
            os.killpg(process.pid, signal.SIGKILL)
        else:
            if process.poll() is not None:
                return
            process.kill()
    except ProcessLookupError:
        pass
    except OSError:
        try:
            process.kill()
        except OSError:
            pass


def _process_group_alive(process_group: int) -> bool:
    if os.name != "posix":
        return False
    try:
        os.killpg(process_group, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def terminate_process_tree(process: subprocess.Popen, grace: float = 1.0) -> None:
    import subprocess
    _send_terminate(process)
    deadline = time.monotonic() + max(0.05, grace)
    if os.name == "posix":
        while _process_group_alive(process.pid) and time.monotonic() < deadline:
            time.sleep(min(0.05, max(0.0, deadline - time.monotonic())))
        if _process_group_alive(process.pid):
            _send_kill(process)
    else:
        try:
            process.wait(timeout=max(0.05, grace))
        except subprocess.TimeoutExpired:
            _send_kill(process)
    try:
        process.wait(timeout=2)
    except subprocess.TimeoutExpired:
        _send_kill(process)


_ENV_KEYS = (
    "PATH", "HOME", "TMPDIR", "TMP", "TEMP", "LANG", "LC_ALL", "LC_CTYPE",
    "SYSTEMROOT", "WINDIR", "PATHEXT", "APPDATA", "LOCALAPPDATA",
)


def _approved_workspace_roots():
    """Directories that generated commands may read and write through cwd."""
    from actions.projects import ROOT as registered_projects
    return (Path(registered_projects), Path.home() / "Desktop" / "ZorvexProjects")


def resolve_workspace_path(path: str | Path, *, roots=None, must_exist=False) -> Path:
    """Resolve a path only when it remains inside an approved code workspace."""
    candidate = Path(path).expanduser()
    if not candidate.is_absolute():
        candidate = Path.cwd() / candidate
    candidate = Path(os.path.abspath(candidate))
    resolved = candidate.resolve(strict=must_exist)
    for allowed in (roots or _approved_workspace_roots()):
        root = Path(os.path.abspath(Path(allowed).expanduser()))
        if root.is_symlink():
            continue
        real_root = root.resolve(strict=False)
        if not resolved.is_relative_to(real_root):
            continue
        # Reject symlinks beneath the lexical workspace path. If the caller
        # reached the same root through an OS alias (for example /var ->
        # /private/var), the resolved containment check still prevents escape.
        if candidate.is_relative_to(root):
            cursor = root
            for part in candidate.relative_to(root).parts:
                cursor = cursor / part
                if cursor.is_symlink():
                    raise ValueError("Workspace paths cannot traverse symlinks")
        return resolved
    raise ValueError("Path must be inside an approved Zorvex project workspace")


def validate_workspace_dir(path: str | Path, *, roots=None) -> Path:
    resolved = resolve_workspace_path(path, roots=roots, must_exist=True)
    if not resolved.is_dir():
        raise ValueError("Working directory must be an existing project directory")
    return resolved


def _private_dirs() -> tuple[Path, Path, Path]:
    """Create disposable child HOME/TMP directories outside the project tree."""
    import tempfile
    root = Path(tempfile.mkdtemp(prefix="zorvex-child-")).resolve()
    os.chmod(root, 0o700)
    home, temp = root / "home", root / "tmp"
    home.mkdir(mode=0o700)
    temp.mkdir(mode=0o700)
    if os.name == "posix":
        os.chmod(home, 0o700)
        os.chmod(temp, 0o700)
    return root, home, temp


def _child_environment(cwd: str | Path, extra: dict[str, str] | None = None):
    """Build a small environment; API keys, vault paths and arbitrary env vars never pass through."""
    root = Path(cwd).expanduser().resolve(strict=True)
    if not root.is_dir():
        raise ValueError("Child working directory must be a directory")
    overrides = extra or {}
    for key, value in overrides.items():
        if not isinstance(key, str) or not isinstance(value, str) or "\x00" in key + value:
            raise ValueError("Invalid child environment override")
        if key.upper() == "PATH":
            raise ValueError("Child PATH is managed by the sandbox")
        if any(marker in key.upper() for marker in ("KEY", "TOKEN", "SECRET", "PASSWORD", "CREDENTIAL", "VAULT", "AUTH")):
            raise ValueError("Credential variables cannot be passed to child processes")
    private_root, home, temp = _private_dirs()
    env = {key: os.environ[key] for key in _ENV_KEYS if key in os.environ}
    env["PATH"] = os.pathsep.join(
        ("/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin"))
    env["HOME"] = str(home)
    env["TMPDIR"] = str(temp)
    env["TMP"] = str(temp)
    env["TEMP"] = str(temp)
    env["LC_ALL"] = env.get("LC_ALL", "C.UTF-8")
    for key, value in overrides.items():
        env[key] = value
    return env, private_root


def _resource_limits(cpu_seconds: int, memory_bytes: int, max_files: int):
    """Return a POSIX pre-exec hook for conservative generated-process limits."""
    if os.name != "posix":
        return None

    def apply_limits():
        import resource
        limits = (
            ("RLIMIT_CPU", (max(1, int(cpu_seconds)), max(1, int(cpu_seconds)) + 1)),
            ("RLIMIT_FSIZE", (100 * 1024 * 1024, 100 * 1024 * 1024)),
            ("RLIMIT_NOFILE", (max(16, int(max_files)), max(16, int(max_files)))),
            ("RLIMIT_AS", (max(256 * 1024 * 1024, int(memory_bytes)), max(256 * 1024 * 1024, int(memory_bytes)))),
        )
        for name, value in limits:
            resource_id = getattr(resource, name, None)
            if resource_id is not None:
                try:
                    resource.setrlimit(resource_id, value)
                except (OSError, ValueError):
                    pass
    return apply_limits


def _start_process_group_monitor(process: subprocess.Popen, max_processes: int) -> None:
    import subprocess
    """Enforce a per-command process-group cap without UID-wide RLIMIT_NPROC.

    RLIMIT_NPROC is per-user on macOS and can starve unrelated apps, so count
    only descendants that remain in this command's isolated process group.
    sandbox-exec remains the filesystem/network boundary; this monitor is a
    resource guard, not a substitute for OS isolation.
    """
    if os.name != "posix":
        return
    try:
        limit = max(1, min(int(max_processes), 512))
    except (TypeError, ValueError):
        raise ValueError("max_processes must be an integer between 1 and 512")
    stop = threading.Event()
    process._zorvex_monitor_stop = stop

    def watch():
        failures = 0
        while not stop.wait(0.2):
            try:
                count = _process_group_count(process.pid)
                failures = 0
                if process.poll() is not None and count == 0:
                    return
                if count > limit:
                    process._zorvex_process_limit_reason = (
                        f"command exceeded the {limit}-process process-group limit"
                    )
                    terminate_process_tree(process, grace=0.1)
                    return
            except (OSError, subprocess.SubprocessError):
                failures += 1
                if failures >= 3:
                    process._zorvex_process_limit_reason = "process-count monitor repeatedly failed"
                    terminate_process_tree(process, grace=0.1)
                    return
                continue

    watcher = threading.Thread(target=watch, daemon=True,
                               name=f"zorvex-process-watch-{process.pid}")
    process._zorvex_monitor_thread = watcher
    watcher.start()


def _process_group_count(process_group: int) -> int:
    """Return the number of processes in a POSIX process group."""
    import shutil
    import subprocess
    ps = "/bin/ps" if Path("/bin/ps").is_file() else shutil.which("ps")
    if not ps:
        raise OSError("process-count monitor is unavailable")
    snapshot = subprocess.run(
        [ps, "-axo", "pgid="], capture_output=True, text=True,
        encoding="ascii", errors="replace", timeout=1.0, check=False,
        env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
    )
    if snapshot.returncode:
        raise OSError("ps could not enumerate processes")
    group = str(process_group)
    return sum(line.strip() == group for line in snapshot.stdout.splitlines())


def _sandbox_profile(cwd: Path, allow_network: bool | str, writable_paths=(),
                     readable_paths=(), allow_process_fork=True) -> str:
    import json
    import sys
    roots = {Path("/System"), Path("/Library"), Path("/usr"), Path("/bin"), Path("/sbin"),
             Path("/opt/homebrew"), Path("/usr/local"), Path(sys.prefix), Path(sys.base_prefix), cwd}
    for item in sys.path:
        if not item:
            continue
        candidate = Path(item).resolve(strict=False)
        if candidate == cwd or candidate.is_relative_to(cwd) or candidate == Path(sys.prefix) or candidate.is_relative_to(Path(sys.prefix)) or candidate == Path(sys.base_prefix) or candidate.is_relative_to(Path(sys.base_prefix)):
            roots.add(candidate)
    rules = ["(version 1)", "(deny default)", "(allow process*)", "(allow sysctl-read)", "(allow mach-lookup)"]
    # Recent macOS versions load dyld from a cryptex before the command runs.
    if Path("/System/Library/Sandbox/Profiles/dyld-support.sb").is_file():
        rules.append('(import "dyld-support.sb")')
    if not allow_process_fork:
        # Plugin workers only need the initial Python exec. Denying later forks
        # prevents a plugin from escaping into an unmanaged shell/process tree.
        rules.append("(deny process-fork)")
    for root in sorted(roots, key=str):
        if root.exists():
            rules.append(f"(allow file-read* (subpath {json.dumps(str(root))}))")
    for item in readable_paths:
        root = Path(item).resolve(strict=True)
        if root.is_dir():
            rules.append(f"(allow file-read* (subpath {json.dumps(str(root))}))")
        else:
            rules.append(f"(allow file-read* (literal {json.dumps(str(root))}))")
    rules.append(f"(allow file-write* (subpath {json.dumps(str(cwd))}))")
    for root in writable_paths:
        rules.append(f"(allow file-read* file-write* (subpath {json.dumps(str(root))}))")
    rules.extend(("(allow file-read* (literal \"/dev/null\") (literal \"/dev/zero\") (literal \"/dev/urandom\"))",))
    if allow_network not in (False, True, 'ollama'):
        raise ValueError('Unknown command network policy')
    if allow_network:
        # macOS resolves hostnames through system IPC. The Apple profile also
        # permits redirecting stdio to /dev/null when the CLI spawns a child.
        if Path("/System/Library/Sandbox/Profiles/system.sb").is_file():
            rules.append('(import "system.sb")')
        rules.append('(allow file-read* (subpath "/private/etc/ssl") '
                     '(literal "/private/etc/hosts") (literal "/private/etc/resolv.conf") '
                     '(literal "/private/var/run/resolv.conf"))')
        if allow_network == "ollama":
            # The private OpenCode server picks an ephemeral loopback port.
            # Both the client-server transport and Ollama need loopback TCP.
            rules.append('(allow network-bind network-inbound (local ip "localhost:*"))')
            rules.append('(allow network-outbound (remote ip "localhost:*"))')
        else:
            rules.append("(allow network*)")
    return "\n".join(rules)


def _sandbox_argv(argv: list[str], cwd: Path, enabled: bool, allow_network: bool | str,
                  writable_paths=(), readable_paths=(), allow_process_fork=True):
    import shutil
    import sys
    import tempfile
    if not enabled or sys.platform != "darwin":
        return argv, None
    executable = shutil.which("sandbox-exec")
    if not executable:
        raise RuntimeError("macOS sandbox-exec is unavailable; refusing to run untrusted code")
    fd, profile_path = tempfile.mkstemp(prefix="zorvex-sandbox-", suffix=".sb")
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(_sandbox_profile(cwd, allow_network, writable_paths,
                                          readable_paths, allow_process_fork))
        return [executable, "-f", profile_path, "--", *argv], profile_path
    except BaseException:
        try:
            os.close(fd)
        except OSError:
            pass
        Path(profile_path).unlink(missing_ok=True)
        raise


def popen(argv, *, cwd, timeout=300, cancellation: CancellationToken | None = None,
          sandboxed=False, allow_network=False, env=None, stdin=_STREAM_DEFAULT,
          stdout=_STREAM_DEFAULT, stderr=_STREAM_DEFAULT, text=True,
          workspace_roots=None, readable_paths=(), allow_process_fork=True,
          max_processes=32, **kwargs) -> subprocess.Popen:
    import shutil
    import subprocess
    if stdin is _STREAM_DEFAULT:
        stdin = subprocess.DEVNULL
    if stdout is _STREAM_DEFAULT:
        stdout = subprocess.PIPE
    if stderr is _STREAM_DEFAULT:
        stderr = subprocess.PIPE
    if not isinstance(argv, (list, tuple)) or not argv or any(not isinstance(arg, str) or "\x00" in arg for arg in argv):
        raise ValueError("Command must be a non-empty argument array")
    root = (validate_workspace_dir(cwd, roots=workspace_roots) if sandboxed
            else Path(cwd).expanduser().resolve(strict=True))
    if not root.is_dir():
        raise ValueError("Child working directory must be a directory")
    if cancellation:
        cancellation.check()
    if sandboxed:
        try:
            max_processes = max(1, min(int(max_processes), 512))
        except (TypeError, ValueError) as exc:
            raise ValueError("max_processes must be an integer between 1 and 512") from exc
    child_env, private_root = _child_environment(root, env)
    profile = None
    try:
        command, profile = _sandbox_argv(
            list(argv), root, sandboxed, allow_network,
            (Path(child_env["HOME"]), Path(child_env["TMPDIR"])),
            readable_paths=readable_paths,
            allow_process_fork=allow_process_fork,
        )
        process = subprocess.Popen(
            command, cwd=root, env=child_env, stdin=stdin, stdout=stdout,
            stderr=stderr, text=text, start_new_session=(os.name == "posix"),
            preexec_fn=_resource_limits(timeout, 2 * 1024 * 1024 * 1024, 64), **kwargs,
        )
    except BaseException:
        if profile:
            Path(profile).unlink(missing_ok=True)
        shutil.rmtree(private_root, ignore_errors=True)
        raise
    if profile:
        process._zorvex_profile = profile
    process._zorvex_child_dirs = private_root
    if cancellation and not cancellation.register(process):
        terminate_process_tree(process, grace=1.0)
        cleanup_profile(process)
        raise ExecutionCancelled(cancellation.reason)
    if sandboxed:
        _start_process_group_monitor(process, max_processes)
    return process


def run(argv, *, cwd, timeout=300, cancellation: CancellationToken | None = None,
        sandboxed=False, allow_network=False, env=None, input=None, text=True,
        capture_output=True, check=False, workspace_roots=None, readable_paths=(),
        allow_process_fork=True, max_processes=32, **kwargs) -> subprocess.CompletedProcess:
    import subprocess
    stdout = subprocess.PIPE if capture_output else kwargs.pop("stdout", None)
    stderr = subprocess.PIPE if capture_output else kwargs.pop("stderr", None)
    process = popen(argv, cwd=cwd, timeout=timeout, cancellation=cancellation,
                    sandboxed=sandboxed, allow_network=allow_network, env=env,
                    stdin=subprocess.PIPE if input is not None else subprocess.DEVNULL,
                    stdout=stdout, stderr=stderr, text=text,
                    workspace_roots=workspace_roots, readable_paths=readable_paths,
                    allow_process_fork=allow_process_fork,
                    max_processes=max_processes, **kwargs)
    try:
        try:
            out, err = process.communicate(input=input, timeout=max(0.1, float(timeout)))
        except subprocess.TimeoutExpired:
            terminate_process_tree(process)
            out, err = process.communicate()
            raise subprocess.TimeoutExpired(argv, timeout, output=out, stderr=err)
        if cancellation:
            cancellation.check()
        process_limit_reason = getattr(process, "_zorvex_process_limit_reason", None)
        if process_limit_reason:
            raise RuntimeError(process_limit_reason)
        result = subprocess.CompletedProcess(argv, process.returncode, out, err)
        if check and result.returncode:
            raise subprocess.CalledProcessError(result.returncode, argv, out, err)
        return result
    finally:
        if cancellation:
            cancellation.unregister(process)
        cleanup_profile(process)


def cleanup_profile(process: subprocess.Popen) -> None:
    import shutil
    monitor_stop = getattr(process, "_zorvex_monitor_stop", None)
    if monitor_stop is not None:
        monitor_stop.set()
        watcher = getattr(process, "_zorvex_monitor_thread", None)
        if watcher is not None and watcher is not threading.current_thread():
            watcher.join(timeout=0.5)
        process._zorvex_monitor_stop = None
        process._zorvex_monitor_thread = None
    profile = getattr(process, "_zorvex_profile", None)
    if profile:
        Path(profile).unlink(missing_ok=True)
        process._zorvex_profile = None
    private_root = getattr(process, "_zorvex_child_dirs", None)
    if private_root:
        shutil.rmtree(private_root, ignore_errors=True)
        process._zorvex_child_dirs = None


async def arun(argv, *, cwd, timeout=30, cancellation: CancellationToken | None = None,
               sandboxed=False, allow_network=False, env=None, workspace_roots=None,
               readable_paths=(), allow_process_fork=True, max_processes=32, **kwargs):
    """Async adapter; cancellation kills the process group while communicate drains it."""
    import asyncio
    import subprocess
    process = popen(argv, cwd=cwd, timeout=timeout, cancellation=cancellation,
                    sandboxed=sandboxed, allow_network=allow_network, env=env,
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=False,
                    workspace_roots=workspace_roots, readable_paths=readable_paths,
                    allow_process_fork=allow_process_fork,
                    max_processes=max_processes)
    communicate = asyncio.create_task(process.communicate())
    try:
        deadline = time.monotonic() + max(0.1, float(timeout))
        while not communicate.done():
            if cancellation and cancellation.cancelled:
                _send_terminate(process)
                await asyncio.sleep(1.0)
                _send_kill(process)
                await asyncio.gather(communicate, return_exceptions=True)
                cancellation.check()
            if time.monotonic() >= deadline:
                terminate_process_tree(process)
                await asyncio.gather(communicate, return_exceptions=True)
                raise subprocess.TimeoutExpired(argv, timeout)
            await asyncio.wait((communicate,), timeout=0.05)
        out, err = await communicate
        if cancellation:
            cancellation.check()
        process_limit_reason = getattr(process, "_zorvex_process_limit_reason", None)
        if process_limit_reason:
            raise RuntimeError(process_limit_reason)
        result = subprocess.CompletedProcess(argv, process.returncode, out, err)
        return result
    finally:
        if not communicate.done():
            terminate_process_tree(process)
            await asyncio.gather(communicate, return_exceptions=True)
        if cancellation:
            cancellation.unregister(process)
        cleanup_profile(process)

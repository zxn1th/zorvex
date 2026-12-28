"""Windows desktop services backed by Win32 and Microsoft UI Automation.

Imports of Windows-only libraries are lazy so the macOS implementation remains
available and the module can be inspected or tested on other hosts.
"""
from __future__ import annotations

from collections import deque
import os
import platform
import time
import uuid

INPUT_LOCK = __import__("threading").RLock()
TTL = 90
_SNAPSHOTS: dict[str, dict] = {}


def _require_windows() -> None:
    if platform.system() != "Windows":
        raise RuntimeError("Windows desktop services are available only on Windows")


def _win32():
    _require_windows()
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.IsIconic.restype = wintypes.BOOL
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.ShowWindow.restype = wintypes.BOOL
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.SetForegroundWindow.restype = wintypes.BOOL
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int
    kernel32.GetCurrentProcessId.restype = wintypes.DWORD
    return ctypes, wintypes, user32, kernel32


def _window_pid(hwnd: int) -> int:
    ctypes, wintypes, user32, _ = _win32()
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid))
    return int(pid.value)


def _window_title(hwnd: int) -> str:
    ctypes, wintypes, user32, _ = _win32()
    length = max(0, min(4096, int(user32.GetWindowTextLengthW(wintypes.HWND(hwnd)))))
    if not length:
        return ""
    value = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(wintypes.HWND(hwnd), value, length + 1)
    return value.value[:4096]


def _top_level_windows(pid: int | None = None) -> list[int]:
    ctypes, wintypes, user32, _ = _win32()
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    result: list[int] = []

    @callback_type
    def visit(hwnd, _lparam):
        handle = int(hwnd)
        if user32.IsWindowVisible(hwnd) and _window_title(handle):
            if pid is None or _window_pid(handle) == int(pid):
                result.append(handle)
        return True

    user32.EnumWindows.argtypes = [callback_type, wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL
    if not user32.EnumWindows(visit, 0):
        error = ctypes.get_last_error()
        if error:
            raise OSError(error, "EnumWindows failed")
    return result


def front_pid() -> int | None:
    _, wintypes, user32, _ = _win32()
    hwnd = user32.GetForegroundWindow()
    return _window_pid(int(hwnd)) if hwnd else None


def _foreground_hwnd() -> int | None:
    _, _, user32, _ = _win32()
    value = user32.GetForegroundWindow()
    return int(value) if value else None


def focus(pid: int) -> bool:
    """Request focus and confirm it; Windows may refuse foreground changes."""
    _, wintypes, user32, _ = _win32()
    pid = int(pid)
    windows = _top_level_windows(pid)
    if not windows:
        raise ValueError("That process has no visible titled window; inspect apps again")
    hwnd = windows[0]
    if user32.IsIconic(wintypes.HWND(hwnd)):
        user32.ShowWindow(wintypes.HWND(hwnd), 9)  # SW_RESTORE
    user32.SetForegroundWindow(wintypes.HWND(hwnd))
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        if _foreground_hwnd() == hwnd:
            return True
        time.sleep(0.05)
    return False


def apps() -> list[dict]:
    """Return visible top-level apps, one entry per process."""
    _require_windows()
    try:
        import psutil
    except ImportError as exc:
        raise RuntimeError("Install psutil to enumerate running Windows applications") from exc
    foreground = _foreground_hwnd()
    rows: dict[int, dict] = {}
    for hwnd in _top_level_windows():
        pid = _window_pid(hwnd)
        if pid <= 0 or pid in rows:
            continue
        title = _window_title(hwnd)
        try:
            name = psutil.Process(pid).name()
        except (psutil.Error, OSError):
            name = title
        rows[pid] = {
            "pid": pid,
            "name": os.path.splitext(str(name or ""))[0],
            "title": title,
            "active": hwnd == foreground,
            "hwnd": hwnd,
        }
    return list(rows.values())


def permissions() -> dict[str, bool]:
    """Report installed UIA and screen-capture adapters without capturing."""
    _require_windows()
    try:
        import pywinauto  # noqa: F401
        accessibility = True
    except ImportError:
        accessibility = False
    try:
        import mss  # noqa: F401
        screen_recording = True
    except ImportError:
        screen_recording = False
    return {"accessibility": accessibility, "screen_recording": screen_recording}


def request_permissions() -> dict:
    """Explain Windows boundaries; this never changes OS permissions."""
    state = permissions()
    guidance = []
    if not state["accessibility"]:
        guidance.append("Install the Windows UI Automation dependency with the Zorvex Windows setup.")
    if not state["screen_recording"]:
        guidance.append("Install the screen capture dependency with the Zorvex Windows setup.")
    guidance.append("Keep the desktop unlocked. Windows blocks interaction with secure desktops and may refuse foreground activation.")
    return {**state, "prompts_requested": [], "guidance": guidance,
            "user_action_required": not all(state.values())}


def microphone_permission(request: bool = False, timeout: float = 15.0) -> str:
    """Windows applies microphone privacy policy at the capture API boundary."""
    _require_windows()
    if request:
        try:
            os.startfile("ms-settings:privacy-microphone")
            return "not_determined"
        except OSError:
            return "unknown"
    return "unknown"


def _uia():
    _require_windows()
    try:
        from pywinauto import Desktop
    except ImportError as exc:
        raise RuntimeError("Install pywinauto to use Windows UI Automation") from exc
    return Desktop(backend="uia")


def _properties(wrapper) -> tuple[str, str, str, str, tuple]:
    info = wrapper.element_info
    control_type = str(getattr(info, "control_type", "") or "Unknown")[:80]
    name = str(getattr(info, "name", "") or "")[:180]
    automation_id = str(getattr(info, "automation_id", "") or "")[:180]
    class_name = str(getattr(info, "class_name", "") or "")[:180]
    runtime_id = getattr(info, "runtime_id", ())
    try:
        runtime_id = tuple(int(part) for part in runtime_id)
    except (TypeError, ValueError):
        runtime_id = ()
    return control_type, name, automation_id, class_name, runtime_id


def _secure(wrapper) -> bool:
    try:
        return bool(getattr(wrapper.element_info, "is_password", False))
    except Exception:
        # If the provider cannot report password status, values must stay hidden.
        return True


def _snapshot_record(token: str, pid: int) -> dict:
    now = time.monotonic()
    for key, record in list(_SNAPSHOTS.items()):
        if now - record["created"] > TTL:
            _SNAPSHOTS.pop(key, None)
    while len(_SNAPSHOTS) >= 8:
        _SNAPSHOTS.pop(next(iter(_SNAPSHOTS)))
    record = {"created": now, "pid": pid, "handles": {}, "root_hwnd": None}
    _SNAPSHOTS[token] = record
    return record


def inspect(pid: int | None = None) -> dict:
    """Inspect a bounded UIA tree; secure-control values are never included."""
    pid = int(pid or front_pid() or 0)
    if pid <= 0:
        raise ValueError("No foreground application was found")
    try:
        roots = _uia().windows(process=pid)
    except Exception as exc:
        raise RuntimeError(f"Windows UI Automation could not inspect process {pid}: {exc}") from exc
    if not roots:
        raise ValueError("Application has no accessible windows; inspect apps again")
    foreground = _foreground_hwnd()
    root = next((item for item in roots if int(getattr(item, "handle", 0) or 0) == foreground), roots[0])
    try:
        root_hwnd = int(root.handle)
    except Exception:
        root_hwnd = 0
    token = uuid.uuid4().hex[:16]
    record = _snapshot_record(token, pid)
    record["root_hwnd"] = root_hwnd
    queue = deque([(root, 0, None)])
    elements = []
    started = time.monotonic()
    visited = 0
    while queue and visited < 300 and time.monotonic() - started < 3.0:
        wrapper, depth, parent_id = queue.popleft()
        visited += 1
        try:
            control_type, name, automation_id, class_name, runtime_id = _properties(wrapper)
        except Exception:
            continue
        key = f"{token}:{len(elements)}"
        private = _secure(wrapper)
        row = {"element_id": key, "parent_id": parent_id, "role": control_type,
               "label": name, "enabled": None, "actions": []}
        try:
            row["enabled"] = bool(wrapper.is_enabled())
        except Exception:
            pass
        if private:
            row["value"] = "[secure field]"
        elif control_type in {"Edit", "ComboBox", "Slider"}:
            try:
                value = wrapper.get_value()
                if isinstance(value, (str, int, float, bool)):
                    row["value"] = str(value)[:300]
            except Exception:
                pass
        if control_type in {"Button", "MenuItem", "Hyperlink"}:
            row["actions"] = ["invoke"]
        elements.append(row)
        record["handles"][key] = (wrapper, (control_type, name, automation_id, class_name, runtime_id), private)
        if depth < 12:
            try:
                children = wrapper.children()
            except Exception:
                children = []
            queue.extend((child, depth + 1, key) for child in children[:max(0, 600-len(queue))])
    return {"pid": pid, "app": _window_title(root_hwnd), "snapshot": token,
            "expires_in_seconds": TTL, "truncated": bool(queue), "elements": elements}


def target(element_id: str, mutate: bool = False):
    token = str(element_id).split(":", 1)[0]
    record = _SNAPSHOTS.get(token)
    if record is None or time.monotonic() - record["created"] > TTL:
        raise ValueError("Snapshot expired or was consumed; inspect the app again")
    item = record["handles"].get(element_id)
    if item is None:
        raise ValueError("Unknown element ID; use an ID returned by inspect")
    wrapper, fingerprint, private = item
    try:
        if _properties(wrapper) != fingerprint:
            raise ValueError("The element changed; inspect again before acting")
        if not wrapper.is_visible():
            raise ValueError("The inspected element is no longer visible")
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("The inspected element is no longer available; inspect again") from exc
    if private or _secure(wrapper):
        raise ValueError("Secure text fields are not readable or writable through this tool")
    if mutate:
        if front_pid() != record["pid"] or _foreground_hwnd() != record["root_hwnd"]:
            raise ValueError("The inspected window is no longer foreground; inspect again before acting")
        try:
            if not wrapper.is_enabled():
                raise ValueError("That control is disabled")
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError("The inspected control is no longer available") from exc
    return None, wrapper, record


def read(element_id: str) -> str:
    _, wrapper, _ = target(element_id)
    try:
        value = wrapper.get_value()
    except Exception as exc:
        raise ValueError("This UI Automation element has no readable value") from exc
    if not isinstance(value, (str, int, float, bool)):
        raise ValueError("This element has no readable scalar value")
    return str(value)[:12000]


def consume(record: dict) -> None:
    for key, value in list(_SNAPSHOTS.items()):
        if value["pid"] == record["pid"]:
            _SNAPSHOTS.pop(key, None)


def press(element_id: str) -> dict:
    _, wrapper, record = target(element_id, mutate=True)
    control_type = _properties(wrapper)[0]
    if control_type not in {"Button", "MenuItem", "Hyperlink"}:
        raise ValueError("This element does not expose a supported UI Automation invoke pattern")
    consume(record)
    try:
        wrapper.invoke()
        accepted = True
        error = 0
    except Exception:
        accepted = False
        error = 1
    return {"accepted": accepted, "error_code": error, "verified": False,
            "next_step": "Inspect again to verify the intended result. Do not blindly repeat the press."}


def set_value(element_id: str, text: str) -> bool:
    _, wrapper, record = target(element_id, mutate=True)
    if _properties(wrapper)[0] != "Edit":
        raise ValueError("set_value only edits accessible text controls")
    if len(text) > 50000:
        raise ValueError("Text exceeds the 50,000 character field-edit limit")
    consume(record)
    try:
        wrapper.set_edit_text(text)
    except Exception as exc:
        raise RuntimeError(f"Windows UI Automation could not set this field: {exc}") from exc
    deadline = time.monotonic() + 1.5
    while time.monotonic() < deadline:
        try:
            if wrapper.get_value() == text:
                return True
        except Exception:
            break
        time.sleep(0.1)
    return False


def wait_for(pid: int, label: str, role: str = "", timeout: float = 5) -> dict:
    if not str(label).strip():
        raise ValueError("Provide the exact label to wait for")
    deadline = time.monotonic() + max(0.1, min(float(timeout), 10.0))
    while True:
        snapshot = inspect(pid)
        found = [row for row in snapshot["elements"]
                 if row["label"] == label and (not role or row["role"] == role or row["role"] == role.removeprefix("AX"))]
        if found:
            return {"matched": True, "elements": found, "pid": snapshot["pid"]}
        if time.monotonic() >= deadline:
            return {"matched": False, "reason": "No exact matching label observed before timeout"}
        time.sleep(0.2)


def window_action(element_id: str, operation: str, minimized: bool = True) -> bool:
    _, wrapper, record = target(element_id, mutate=True)
    if _properties(wrapper)[0] != "Window":
        raise ValueError("Choose a Window element from inspect")
    try:
        hwnd = int(wrapper.handle)
    except Exception as exc:
        raise ValueError("The window handle is no longer available") from exc
    _, wintypes, user32, _ = _win32()
    consume(record)
    if operation == "raise_window":
        if user32.IsIconic(wintypes.HWND(hwnd)):
            user32.ShowWindow(wintypes.HWND(hwnd), 9)
        user32.SetForegroundWindow(wintypes.HWND(hwnd))
        deadline = time.monotonic() + 1.5
        while time.monotonic() < deadline:
            if _foreground_hwnd() == hwnd:
                return True
            time.sleep(0.1)
        return False
    if operation != "minimize_window":
        raise ValueError("Choose raise_window or minimize_window")
    user32.ShowWindow(wintypes.HWND(hwnd), 6 if minimized else 9)
    deadline = time.monotonic() + 1.5
    while time.monotonic() < deadline:
        if bool(user32.IsIconic(wintypes.HWND(hwnd))) == bool(minimized):
            return True
        time.sleep(0.1)
    return False


def clear_for_tests() -> None:
    _SNAPSHOTS.clear()

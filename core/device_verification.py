"""Require a fresh macOS LocalAuthentication challenge for desktop sign-in."""
from __future__ import annotations

from functools import lru_cache
import sys
import threading
import time


_BIOMETRICS_ONLY = 1  # LAPolicyDeviceOwnerAuthenticationWithBiometrics
_TOUCH_ID = 1  # LABiometryTypeTouchID


@lru_cache(maxsize=1)
def _context_type():
    import objc

    objc.loadBundle(
        "LocalAuthentication", {},
        bundle_path="/System/Library/Frameworks/LocalAuthentication.framework",
        scan_classes=False,
    )
    # PyObjC ships in the native runtime already. Describe the asynchronous
    # Objective-C block explicitly so a separate framework wrapper is unnecessary.
    objc.registerMetaDataForSelector(
        b"LAContext", b"canEvaluatePolicy:error:",
        {"retval": {"type": objc._C_NSBOOL},
         "arguments": {3: {"type_modifier": objc._C_OUT}}},
    )
    objc.registerMetaDataForSelector(
        b"LAContext", b"evaluatePolicy:localizedReason:reply:",
        {"arguments": {4: {"callable": {
            "retval": {"type": objc._C_VOID},
            "arguments": {
                0: {"type": b"^v"},
                1: {"type": objc._C_NSBOOL},
                2: {"type": objc._C_ID},
            },
        }}}},
    )
    return objc.lookUpClass("LAContext")


def verify_desktop_owner(
    cancelled: threading.Event, timeout: float = 60.0, *,
    reason: str = "Unlock Zenith's private Zorvex workspace", window_handle=None,
) -> bool:
    """Ask the native OS for fresh device verification without a password fallback."""
    if cancelled.is_set():
        return False
    if sys.platform == "win32":
        return _verify_windows_hello(cancelled, timeout, reason, window_handle)
    if sys.platform != "darwin":
        return False
    context = None
    try:
        context = _context_type().new()
        context.setTouchIDAuthenticationAllowableReuseDuration_(0)
        context.setLocalizedFallbackTitle_("")
        can_evaluate, _error = context.canEvaluatePolicy_error_(_BIOMETRICS_ONLY, None)
        if not can_evaluate or context.biometryType() != _TOUCH_ID or cancelled.is_set():
            return False
        finished = threading.Event()
        approved = False

        def complete(success, _error):
            nonlocal approved
            approved = bool(success)
            finished.set()

        context.evaluatePolicy_localizedReason_reply_(_BIOMETRICS_ONLY, reason, complete)
        deadline = time.monotonic() + timeout
        while not cancelled.is_set():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            if finished.wait(min(0.1, remaining)):
                return approved and not cancelled.is_set()
    except Exception:
        return False
    finally:
        if context is not None:
            try:
                context.invalidate()
            except Exception:
                pass
    return False


def _verify_windows_hello(cancelled, timeout, reason, window_handle) -> bool:
    """Use the Win32 desktop interop for Windows Hello (Windows 11+)."""
    if cancelled.is_set() or type(window_handle) not in (int,):
        return False
    if not isinstance(reason, str) or not reason.strip() or len(reason) > 500 or "\x00" in reason:
        return False
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        current_pid = wintypes.DWORD()
        kernel32.GetCurrentProcessId.restype = wintypes.DWORD
        current_pid.value = kernel32.GetCurrentProcessId()
        user32.IsWindow.argtypes = [wintypes.HWND]
        user32.IsWindow.restype = wintypes.BOOL
        user32.GetForegroundWindow.restype = wintypes.HWND
        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        hwnd = wintypes.HWND(window_handle)
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if (not user32.IsWindow(hwnd) or owner.value != current_pid.value
                or int(user32.GetForegroundWindow() or 0) != int(window_handle)):
            return False

        combase = ctypes.WinDLL("combase", use_last_error=True)
        hstring = ctypes.c_void_p
        hstring_create = combase.WindowsCreateString
        hstring_create.argtypes = [wintypes.LPCWSTR, ctypes.c_uint32, ctypes.POINTER(hstring)]
        hstring_create.restype = ctypes.c_long
        hstring_delete = combase.WindowsDeleteString
        hstring_delete.argtypes = [hstring]
        hstring_delete.restype = ctypes.c_long
        ro_initialize = combase.RoInitialize
        ro_initialize.argtypes = [wintypes.DWORD]
        ro_initialize.restype = ctypes.c_long
        ro_uninitialize = combase.RoUninitialize
        ro_uninitialize.restype = None
        ro_get_factory = combase.RoGetActivationFactory
        ro_get_factory.argtypes = [hstring, ctypes.POINTER(ctypes.c_byte), ctypes.POINTER(ctypes.c_void_p)]
        ro_get_factory.restype = ctypes.c_long

        def _guid(text):
            value = ctypes.c_byte * 16
            guid = value()
            ctypes.windll.ole32.CLSIDFromString(ctypes.c_wchar_p("{" + text + "}"), ctypes.byref(guid))
            return guid

        def _method(pointer, index, result_type, argument_types):
            table = ctypes.cast(pointer, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
            return ctypes.WINFUNCTYPE(result_type, ctypes.c_void_p, *argument_types)(table[index])

        initialized = False
        class_name = message = None
        factory = operation = None
        try:
            hr = ro_initialize(1)  # RO_INIT_MULTITHREADED; this runs on the auth worker.
            if hr < 0:
                return False
            initialized = True
            class_name = hstring()
            message = hstring()
            runtime_class = "Windows.Security.Credentials.UI.UserConsentVerifier"
            if hstring_create(runtime_class, len(runtime_class), ctypes.byref(class_name)) < 0:
                return False
            if hstring_create(reason, len(reason), ctypes.byref(message)) < 0:
                return False
            interop_iid = _guid("39E050C3-4E74-441A-8DC0-B81104DF949C")
            factory = ctypes.c_void_p()
            if ro_get_factory(class_name, interop_iid, ctypes.byref(factory)) < 0 or not factory:
                return False
            async_iid = _guid("fd596ffd-2318-558f-9dbe-d21df43764a5")
            operation = ctypes.c_void_p()
            request = _method(factory, 6, ctypes.c_long, [
                wintypes.HWND, hstring, ctypes.POINTER(ctypes.c_byte), ctypes.POINTER(ctypes.c_void_p),
            ])
            if request(factory, hwnd, message, async_iid, ctypes.byref(operation)) < 0 or not operation:
                return False
            get_status = _method(operation, 7, ctypes.c_long, [ctypes.POINTER(ctypes.c_int)])
            get_result = _method(operation, 13, ctypes.c_long, [ctypes.POINTER(ctypes.c_int)])
            cancel = _method(operation, 9, ctypes.c_long, [])
            deadline = time.monotonic() + max(0.1, min(float(timeout), 120.0))
            while time.monotonic() < deadline:
                if cancelled.is_set():
                    cancel(operation)
                    return False
                status = ctypes.c_int()
                if get_status(operation, ctypes.byref(status)) < 0:
                    return False
                if status.value == 1:  # AsyncStatus.Completed
                    result = ctypes.c_int(-1)
                    return get_result(operation, ctypes.byref(result)) >= 0 and result.value == 0
                if status.value in (2, 3):  # Canceled / Error
                    return False
                time.sleep(0.1)
            cancel(operation)
            return False
        finally:
            release = lambda pointer: _method(pointer, 2, ctypes.c_ulong, [])(pointer) if pointer else None
            release(operation)
            release(factory)
            if message:
                hstring_delete(message)
            if class_name:
                hstring_delete(class_name)
            if initialized:
                ro_uninitialize()
    except Exception:
        return False

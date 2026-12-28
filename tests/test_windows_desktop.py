from __future__ import annotations

import sys
from types import ModuleType, SimpleNamespace

import pytest

from core import windows_desktop


class ElementInfo:
    def __init__(self, control_type, name, *, password=False, handle=100, runtime_id=()):
        self.control_type = control_type
        self.name = name
        self.automation_id = name.casefold().replace(" ", "_")
        self.class_name = control_type
        self.is_password = password
        self.handle = handle
        self.runtime_id = runtime_id


class Wrapper:
    def __init__(self, control_type, name, *, children=(), value="", password=False, handle=100):
        self.element_info = ElementInfo(control_type, name, password=password, handle=handle)
        self._children = list(children)
        self._value = value
        self.invokes = 0

    @property
    def handle(self):
        return self.element_info.handle

    def children(self):
        return list(self._children)

    def is_enabled(self):
        return True

    def is_visible(self):
        return True

    def get_value(self):
        return self._value

    def set_edit_text(self, value):
        self._value = value

    def invoke(self):
        self.invokes += 1


class Desktop:
    def __init__(self, root):
        self.root = root

    def windows(self, *, process):
        assert process == 42
        return [self.root]


@pytest.fixture(autouse=True)
def isolated_windows_adapter(monkeypatch):
    monkeypatch.setattr(windows_desktop.platform, "system", lambda: "Windows")
    windows_desktop.clear_for_tests()
    yield
    windows_desktop.clear_for_tests()


def install_tree(monkeypatch):
    button = Wrapper("Button", "Save")
    edit = Wrapper("Edit", "Name", value="Zenith")
    password = Wrapper("Edit", "Password", value="secret", password=True)
    root = Wrapper("Window", "Sample app", children=(edit, password, button), handle=100)
    monkeypatch.setattr(windows_desktop, "_uia", lambda: Desktop(root))
    monkeypatch.setattr(windows_desktop, "_foreground_hwnd", lambda: 100)
    monkeypatch.setattr(windows_desktop, "_window_title", lambda _hwnd: "Sample app")
    monkeypatch.setattr(windows_desktop, "front_pid", lambda: 42)
    return root, edit, password, button


def test_inspect_uses_uia_and_never_reads_secure_values(monkeypatch):
    root, edit, password, _button = install_tree(monkeypatch)
    original = password.get_value
    password.get_value = lambda: pytest.fail("secure values must not be read")

    snapshot = windows_desktop.inspect(42)
    rows = {row["label"]: row for row in snapshot["elements"]}

    assert snapshot["app"] == "Sample app"
    assert rows["Name"]["value"] == "Zenith"
    assert rows["Password"]["value"] == "[secure field]"
    assert rows["Save"]["actions"] == ["invoke"]
    password.get_value = original


def test_password_status_errors_fail_closed(monkeypatch):
    _root, _edit, password, _button = install_tree(monkeypatch)

    class UnavailablePasswordFlag:
        control_type = "Edit"
        name = "Password"
        automation_id = "password"
        class_name = "Edit"
        runtime_id = ()

        @property
        def is_password(self):
            raise RuntimeError("UIA provider did not return password status")

    password.element_info = UnavailablePasswordFlag()
    password.get_value = lambda: pytest.fail("unknown password state must stay private")
    snapshot = windows_desktop.inspect(42)
    item = next(row for row in snapshot["elements"] if row["label"] == "Password")
    assert item["value"] == "[secure field]"


def test_press_is_single_dispatch_and_consumes_snapshot(monkeypatch):
    _root, _edit, _password, button = install_tree(monkeypatch)
    snapshot = windows_desktop.inspect(42)
    element = next(row["element_id"] for row in snapshot["elements"] if row["label"] == "Save")

    receipt = windows_desktop.press(element)

    assert receipt["accepted"] and not receipt["verified"]
    assert button.invokes == 1
    with pytest.raises(ValueError, match="expired or was consumed"):
        windows_desktop.press(element)


def test_set_value_verifies_readback(monkeypatch):
    _root, edit, _password, _button = install_tree(monkeypatch)
    snapshot = windows_desktop.inspect(42)
    element = next(row["element_id"] for row in snapshot["elements"] if row["label"] == "Name")

    assert windows_desktop.set_value(element, "AURVYN") is True
    assert edit.get_value() == "AURVYN"


def test_windows_capabilities_are_dependency_probes_only(monkeypatch):
    monkeypatch.setitem(sys.modules, "pywinauto", ModuleType("pywinauto"))
    monkeypatch.setitem(sys.modules, "mss", ModuleType("mss"))

    assert windows_desktop.permissions() == {"accessibility": True, "screen_recording": True}


def test_windows_requests_never_claim_to_grant_access(monkeypatch):
    monkeypatch.setattr(windows_desktop, "permissions", lambda: {
        "accessibility": True, "screen_recording": True,
    })

    result = windows_desktop.request_permissions()

    assert result["prompts_requested"] == []
    assert result["user_action_required"] is False
    assert "Windows blocks interaction" in result["guidance"][0]


def test_non_windows_call_fails_closed(monkeypatch):
    monkeypatch.setattr(windows_desktop.platform, "system", lambda: "Darwin")
    with pytest.raises(RuntimeError, match="only on Windows"):
        windows_desktop.apps()

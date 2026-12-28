from __future__ import annotations

from types import ModuleType
import threading

import pytest

from core.owner_auth import OwnerAuth, TRUSTED_SESSION_ACCOUNT, trusted_session_ttl
from memory import credential_store


class FakeCredentialManager(ModuleType):
    CRED_TYPE_GENERIC = 1
    CRED_PERSIST_LOCAL_MACHINE = 2

    def __init__(self):
        super().__init__("win32cred")
        self.items = {}

    def CredWrite(self, value, _flags):
        self.items[value["TargetName"]] = dict(value)

    def CredRead(self, target, _kind, _flags):
        if target not in self.items:
            raise OSError(1168, "not found")
        return self.items[target]

    def CredDelete(self, target, _kind, _flags):
        if target not in self.items:
            raise OSError(1168, "not found")
        del self.items[target]


def test_windows_credential_manager_round_trip(monkeypatch):
    manager = FakeCredentialManager()
    monkeypatch.setitem(__import__("sys").modules, "win32cred", manager)
    monkeypatch.setattr(credential_store, "sys", type("Sys", (), {"platform": "win32"})())
    credential_store.clear_cache_for_tests()

    credential_store.set_secret("owner/trusted-session", "opaque-session-token")
    assert credential_store.get_secret("owner/trusted-session") == "opaque-session-token"
    target = f"{credential_store.SERVICE}/owner/trusted-session"
    assert manager.items[target]["Persist"] == manager.CRED_PERSIST_LOCAL_MACHINE
    assert credential_store.delete_secret("owner/trusted-session") is None
    assert credential_store.get_secret("owner/trusted-session") is None


def test_trusted_session_survives_relaunch_until_revoke(monkeypatch, tmp_path):
    auth = OwnerAuth(tmp_path / "history.db")
    auth._uses_live_store = True
    values = {}
    monkeypatch.setattr(credential_store, "set_secret", lambda account, value: values.__setitem__(account, value))
    monkeypatch.setattr(credential_store, "get_secret", lambda account: values.get(account))
    monkeypatch.setattr(credential_store, "delete_secret", lambda account: values.pop(account, None))
    monkeypatch.setattr("core.device_verification.verify_desktop_owner", lambda *_a, **_kw: True)

    token = auth.sign_in_with_device_auth(threading.Event(), reason="Unlock Zorvex")

    assert values[TRUSTED_SESSION_ACCOUNT] == token
    assert OwnerAuth(tmp_path / "history.db").valid(token)
    assert auth.trusted_session() == token
    auth.revoke(token)
    assert not auth.valid(token)
    assert TRUSTED_SESSION_ACCOUNT not in values


@pytest.mark.parametrize("raw, expected", [("1800", 1800), ("604800", 604800)])
def test_trusted_session_lifetime_is_configurable_and_bounded(monkeypatch, raw, expected):
    monkeypatch.setenv("ZORVEX_OWNER_SESSION_TTL_SECONDS", raw)
    assert trusted_session_ttl() == expected


@pytest.mark.parametrize("raw", ["0", "299", "604801", "later"])
def test_invalid_trusted_session_lifetime_is_rejected(monkeypatch, raw):
    monkeypatch.setenv("ZORVEX_OWNER_SESSION_TTL_SECONDS", raw)
    with pytest.raises(ValueError, match="Owner session lifetime|must be an integer"):
        trusted_session_ttl()

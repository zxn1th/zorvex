"""Use the current user's OS credential store for provider and session secrets."""
from __future__ import annotations

import sys
import threading

SERVICE = "com.zorvex.credentials"
_LOCK = threading.RLock()
_CACHE: dict[str, str | None] = {}


class CredentialStoreError(RuntimeError):
    """The system Keychain could not safely read or persist a credential."""


def _security():
    if sys.platform != "darwin":
        raise CredentialStoreError("Zorvex credentials require the macOS Keychain")
    try:
        import Security
    except ImportError as exc:
        raise CredentialStoreError(
            "The macOS Security framework binding is missing; install project requirements"
        ) from exc
    return Security


def _windows_credential_target(account: str) -> str:
    if not isinstance(account, str) or not account or len(account) > 1024 or "\x00" in account:
        raise ValueError("Invalid credential identifier")
    return f"{SERVICE}/{account}"


def _windows_credential_manager():
    if sys.platform != "win32":
        raise CredentialStoreError("Windows Credential Manager is available only on Windows")
    try:
        import win32cred
    except ImportError as exc:
        raise CredentialStoreError(
            "Windows Credential Manager support is missing; run the Windows setup"
        ) from exc
    return win32cred


def _query(account: str) -> dict:
    if not isinstance(account, str) or not account or len(account) > 1024 or "\x00" in account:
        raise ValueError("Invalid Keychain credential identifier")
    security = _security()
    return {
        security.kSecClass: security.kSecClassGenericPassword,
        security.kSecAttrService: SERVICE,
        security.kSecAttrAccount: account,
    }


def get_secret(account: str) -> str | None:
    """Return a Keychain secret, distinguishing a missing item from an error."""
    with _LOCK:
        if account in _CACHE:
            return _CACHE[account]
        if sys.platform == "win32":
            credential_manager = _windows_credential_manager()
            target = _windows_credential_target(account)
            try:
                item = credential_manager.CredRead(
                    target, credential_manager.CRED_TYPE_GENERIC, 0,
                )
            except Exception as exc:
                code = getattr(exc, "winerror", None)
                if code is None and getattr(exc, "args", None):
                    code = exc.args[0]
                if code == 1168:  # ERROR_NOT_FOUND
                    _CACHE[account] = None
                    return None
                raise CredentialStoreError(f"Windows Credential Manager read failed: {code}") from exc
            try:
                value = bytes(item["CredentialBlob"]).decode("utf-8")
            except (KeyError, TypeError, UnicodeDecodeError) as exc:
                raise CredentialStoreError("Stored Windows credential is not valid UTF-8") from exc
            _CACHE[account] = value
            return value
        security = _security()
        query = _query(account)
        query[security.kSecReturnData] = True
        query[security.kSecMatchLimit] = security.kSecMatchLimitOne
        status, result = security.SecItemCopyMatching(query, None)
        if status == security.errSecItemNotFound:
            _CACHE[account] = None
            return None
        if status != security.errSecSuccess:
            raise CredentialStoreError(f"Keychain read failed with status {status}")
        try:
            value = bytes(result).decode("utf-8")
        except (TypeError, UnicodeDecodeError) as exc:
            raise CredentialStoreError("Stored Keychain credential is not valid UTF-8") from exc
        _CACHE[account] = value
        return value


def set_secret(account: str, secret: str) -> None:
    """Insert or replace one secret without placing it in a command argument."""
    if not isinstance(secret, str) or "\x00" in secret:
        raise ValueError("Credential must be a valid string")
    with _LOCK:
        if sys.platform == "win32":
            credential_manager = _windows_credential_manager()
            target = _windows_credential_target(account)
            blob = secret.encode("utf-8")
            if len(blob) > 5120:
                raise ValueError("Windows Credential Manager entries are limited to 5 KiB")
            try:
                credential_manager.CredWrite({
                    "Type": credential_manager.CRED_TYPE_GENERIC,
                    "TargetName": target,
                    "CredentialBlob": blob,
                    "Persist": credential_manager.CRED_PERSIST_LOCAL_MACHINE,
                    "UserName": "Zenith",
                }, 0)
            except Exception as exc:
                raise CredentialStoreError("Windows Credential Manager write failed") from exc
            _CACHE.pop(account, None)
            return
        security = _security()
        query = _query(account)
        item = dict(query)
        item[security.kSecValueData] = secret.encode("utf-8")
        result = security.SecItemAdd(item, None)
        # PyObjC exposes the optional result out-parameter as (OSStatus, item).
        status = result[0] if isinstance(result, tuple) else result
        if status == security.errSecDuplicateItem:
            status = security.SecItemUpdate(query, {
                security.kSecValueData: secret.encode("utf-8"),
            })
        if status != security.errSecSuccess:
            raise CredentialStoreError(f"Keychain write failed with status {status}")
        # Do not trust a process-local cached value as proof that the item was
        # actually written; subsequent reads must go back to Security.framework.
        _CACHE.pop(account, None)


def delete_secret(account: str) -> None:
    """Delete a secret when its corresponding setting is cleared."""
    with _LOCK:
        if sys.platform == "win32":
            credential_manager = _windows_credential_manager()
            target = _windows_credential_target(account)
            try:
                credential_manager.CredDelete(target, credential_manager.CRED_TYPE_GENERIC, 0)
            except Exception as exc:
                code = getattr(exc, "winerror", None)
                if code is None and getattr(exc, "args", None):
                    code = exc.args[0]
                if code != 1168:  # ERROR_NOT_FOUND
                    raise CredentialStoreError("Windows Credential Manager delete failed") from exc
            _CACHE[account] = None
            return
        security = _security()
        status = security.SecItemDelete(_query(account))
        if status not in (security.errSecSuccess, security.errSecItemNotFound):
            raise CredentialStoreError(f"Keychain delete failed with status {status}")
        _CACHE[account] = None


def clear_cache_for_tests() -> None:
    """Clear process-local values; intended only for isolated tests."""
    with _LOCK:
        _CACHE.clear()

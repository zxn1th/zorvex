"""Host-independent checks for the Windows private-file path."""
from pathlib import Path
import sys
from types import SimpleNamespace

from memory import durable_files


def test_windows_directory_lock_uses_a_private_lock_file(monkeypatch, tmp_path):
    calls = []
    fake_msvcrt = SimpleNamespace(
        LK_LOCK=1, LK_UNLCK=2,
        locking=lambda fd, mode, length: calls.append((mode, length)),
    )
    monkeypatch.setitem(sys.modules, "msvcrt", fake_msvcrt)
    monkeypatch.setattr(durable_files, "_IS_WINDOWS", True)
    secured = []
    monkeypatch.setattr(durable_files, "protect_private_path", lambda path: secured.append(Path(path)))

    with durable_files.locked_directory(tmp_path):
        assert (tmp_path / ".zorvex.lock").is_file()

    assert calls == [(fake_msvcrt.LK_LOCK, 1), (fake_msvcrt.LK_UNLCK, 1)]
    assert secured == [tmp_path / ".zorvex.lock"]


def test_windows_atomic_write_secures_staged_file_before_publish(monkeypatch, tmp_path):
    monkeypatch.setattr(durable_files, "_IS_WINDOWS", True)
    secured = []
    monkeypatch.setattr(durable_files, "protect_private_path", lambda path: secured.append(Path(path)))
    destination = tmp_path / "private.json"

    durable_files.write_private_file(destination, b'{"owner":"Zenith"}')

    assert destination.read_bytes() == b'{"owner":"Zenith"}'
    assert len(secured) == 1
    assert secured[0].name == ".private.json.zorvex-pending"
    assert not secured[0].exists()


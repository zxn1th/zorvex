"""Exercise real UI orchestration methods without opening a window or network."""
from __future__ import annotations

import ast
from functools import lru_cache
from pathlib import Path
import queue
import threading
from types import MethodType, SimpleNamespace

import pytest


@lru_cache(maxsize=1)
def _ui_tree():
    return ast.parse((Path(__file__).resolve().parents[1] / "ui.py").read_text())


def _method(cls_name, name, **extra):
    cls = next(node for node in _ui_tree().body
               if isinstance(node, ast.ClassDef) and node.name == cls_name)
    method = next(node for node in cls.body
                  if isinstance(node, ast.FunctionDef) and node.name == name)
    namespace = {
        "threading": threading,
        "C": SimpleNamespace(TEXT_DIM="dim", GREEN="green", RED="red", ACC2="accent"),
        **extra,
    }
    exec(compile(ast.Module(body=[method], type_ignores=[]), "ui.py", "exec"), namespace)
    return namespace[name]


@pytest.mark.parametrize("operation", ["test", "list"])
def test_provider_network_operations_run_off_the_caller_thread(operation):
    caller = threading.get_ident()
    events = queue.Queue()
    checked_on = []

    def probe():
        checked_on.append(threading.get_ident())
        return True, "ready"

    def models():
        checked_on.append(threading.get_ident())
        return ["local-model"]

    def values(_pid):
        assert threading.get_ident() == caller, "worker read GUI widgets"
        return {"model": "local-model"}

    provider = SimpleNamespace(probe=probe, models=models, caps={"vision": False})
    overlay = SimpleNamespace(
        _registry=SimpleNamespace(build=lambda *_: provider),
        _values=values, _say=lambda *_: None, _provider_busy=set(),
        _operation_ready=SimpleNamespace(emit=lambda *args: events.put(args)),
    )
    overlay._start_provider_operation = MethodType(
        _method("ProvidersOverlay", "_start_provider_operation"), overlay)
    _method("ProvidersOverlay", "_" + operation)(overlay, "local")
    pid, kind, settings, result = events.get(timeout=2)
    assert (pid, kind, settings) == ("local", operation, {"model": "local-model"})
    assert result["ok"] is True
    assert checked_on and checked_on[0] != caller


@pytest.mark.parametrize("fails", [False, True])
def test_native_shortcut_build_runs_once_off_the_ui_thread(monkeypatch, tmp_path, fails):
    import sys
    from core import launcher

    (tmp_path / "config").mkdir()
    (tmp_path / "config/zorvex.ico").write_bytes(b"existing icon")
    entered, release = threading.Event(), threading.Event()
    threads, logs = [], []
    caller = threading.get_ident()

    def build(root, desktop):
        threads.append(threading.current_thread())
        assert root == tmp_path and desktop == tmp_path / "Desktop"
        entered.set()
        assert release.wait(2)
        if fails:
            raise RuntimeError("compiler unavailable")
        return desktop / "Zorvex.app"

    monkeypatch.setattr(launcher, "create_macos_shortcut", build)
    window = SimpleNamespace(
        _get_desktop_dir=lambda: tmp_path / "Desktop", write_log=logs.append,
        _build_zorvex_icon=lambda *_: pytest.fail("existing icon was rebuilt"),
    )
    create = _method("MainWindow", "_create_desktop_shortcut",
                     Path=Path, sys=sys, platform=SimpleNamespace(system=lambda: "Darwin"),
                     __file__=str(tmp_path / "ui.py"))
    try:
        create(window)
        assert entered.wait(1)
        assert window._shortcut_building
        assert threads[0].ident != caller
        create(window)
        assert len(threads) == 1
    finally:
        release.set()
        for worker in threads:
            worker.join(2)
    assert not window._shortcut_building
    assert ("Shortcut failed" if fails else "Desktop shortcut created") in logs[-1]


def test_install_completion_is_emitted_without_a_worker_qtimer(monkeypatch):
    import subprocess
    events = queue.Queue()
    monkeypatch.setattr(subprocess, "run", lambda *_a, **_kw:
                        SimpleNamespace(returncode=0, stdout=b"Installed"))
    overlay = SimpleNamespace(
        _registry=SimpleNamespace(get_declaration=lambda _: {"install": "example-provider"}),
        _say=lambda *_: None, _provider_busy=set(),
        _operation_ready=SimpleNamespace(emit=lambda *args: events.put(args)),
    )
    overlay._start_provider_operation = MethodType(
        _method("ProvidersOverlay", "_start_provider_operation"), overlay)
    _method("ProvidersOverlay", "_install")(overlay, "demo")
    _, kind, _, result = events.get(timeout=2)
    assert kind == "install" and result["ok"]
    assert "installed" in result["message"]


def test_result_of_old_model_probe_cannot_relabel_new_settings():
    notices = []
    overlay = SimpleNamespace(
        _provider_busy={("local", "test")},
        _values=lambda _: {"model": "new-model"},
        _say=lambda *args: notices.append(args),
    )
    _method("ProvidersOverlay", "_on_provider_operation")(
        overlay, "local", "test", {"model": "old-model"},
        {"ok": True, "vision": True, "message": "ready"})
    assert not overlay._provider_busy
    assert "Settings changed" in notices[-1][1]


def test_same_provider_model_change_reconnects_the_active_engine(monkeypatch):
    from memory import config_manager as config
    state = {"mode": "pipeline", "pipe": {"llm": "local", "stt": "", "tts": ""},
             "configs": {"local": {"model": "old-model"}}}
    monkeypatch.setattr(config, "get_provider_mode", lambda: state["mode"])
    monkeypatch.setattr(config, "get_pipeline", lambda: dict(state["pipe"]))

    def save_providers(**settings):
        state["mode"] = settings["mode"]
        state["pipe"] = settings["pipeline"]
        state["configs"].update(settings["creds"])

    monkeypatch.setattr(config, "save_providers", save_providers)
    changed = []
    overlay = SimpleNamespace(
        _get_cfg=lambda pid: dict(state["configs"][pid]),
        _edits={"local": {}}, _picked={}, _pipe=dict(state["pipe"]), _mode="pipeline",
        _values=lambda _: {"model": "new-model"}, _sidecar_choice=lambda: ("", ""),
        _first_combo=SimpleNamespace(currentData=lambda: "after"),
        _registry=SimpleNamespace(reset=lambda: None), hide=lambda: None,
        changed=SimpleNamespace(emit=lambda: changed.append(True)),
    )
    overlay._conversation_settings = MethodType(
        _method("ProvidersOverlay", "_conversation_settings"), overlay)
    overlay._engine_settings_at_open = overlay._conversation_settings()
    _method("ProvidersOverlay", "_apply")(overlay)
    assert changed == [True]
    assert state["configs"]["local"]["model"] == "new-model"


def test_configured_local_pipeline_does_not_require_a_gemini_key():
    check = _method("MainWindow", "_check_config", _read_full_config=lambda: {
        "providers": {"mode": "pipeline", "pipeline": {"llm": "local"}},
    })
    assert check(SimpleNamespace()) is True


def test_forgetting_a_fact_notifies_runtime_only_after_success():
    notifications = []
    rebuilds = []
    warnings = []
    overlay = SimpleNamespace(changed=SimpleNamespace(emit=lambda: notifications.append(True)),
                              _rebuild=lambda: None, _forget_busy=True)
    complete = _method("MemoryOverlay", "_on_forget_done",
                       QTimer=SimpleNamespace(singleShot=lambda _delay, callback: rebuilds.append(callback)),
                       QMessageBox=SimpleNamespace(warning=lambda *args: warnings.append(args[-1])))
    complete(overlay, "", "Storage is unavailable")
    assert not overlay._forget_busy and not notifications
    assert warnings == ["Storage is unavailable"]
    complete(overlay, "Forgotten: identity/name", None)
    assert notifications == [True]
    assert len(rebuilds) == 2


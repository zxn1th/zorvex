import json
import stat
from types import SimpleNamespace
from unittest.mock import Mock

from core import gemini
from memory import config_manager


def test_cloud_setup_preserves_unedited_keys_and_reloads_each_credential(tmp_path, monkeypatch):
    config_file = tmp_path / 'config' / 'api_keys.json'
    monkeypatch.setattr(config_manager, 'CONFIG_DIR', config_file.parent)
    monkeypatch.setattr(config_manager, 'CONFIG_FILE', config_file)
    for name in ('NVIDIA_API_KEY', 'OPENROUTER_API_KEY', 'GEMINI_API_KEY', 'GEMINI_BACKUP_API_KEY'):
        monkeypatch.delenv(name, raising=False)

    keychain = {}
    monkeypatch.setattr(config_manager.credential_store, 'set_secret', keychain.__setitem__)
    monkeypatch.setattr(config_manager.credential_store, 'get_secret', keychain.get)
    monkeypatch.setattr(config_manager.credential_store, 'delete_secret', keychain.pop)

    config_manager.save_api_keys('fixture-first-gemini')
    config_manager.save_cloud_setup({'nvidia_key': ' fixture-nvidia ',
                                     'openrouter_key': 'fixture-openrouter',
                                     'gemini_backup_api_key': 'fixture-second-gemini'}, use_cloud=True)
    stored = config_file.read_text(encoding='utf-8')
    settings = json.loads(stored)
    assert settings['cloud_setup_seen'] is True
    assert settings['providers']['mode'] == 'cloud'
    assert stat.S_IMODE(config_file.stat().st_mode) == 0o600
    assert len(settings['_zorvex_keychain_refs']) == 4
    assert all(value not in stored for value in keychain.values())

    values = config_manager.get_provider_config('auto_cloud')
    assert values == {'nvidia_key': 'fixture-nvidia', 'openrouter_key': 'fixture-openrouter',
                      'gemini_api_key': 'fixture-first-gemini',
                      'gemini_backup_api_key': 'fixture-second-gemini', 'preferred': 'nvidia'}
    assert config_manager.get_gemini_keys() == ('fixture-first-gemini', 'fixture-second-gemini')

    config_manager.save_cloud_setup({'gemini_backup_api_key': ''})
    assert config_manager.get_gemini_keys() == ('fixture-first-gemini',)
    assert config_manager.get_provider_mode() == 'cloud'
    assert config_manager.cloud_key_values()['openrouter_key'] == 'fixture-openrouter'
    assert '/gemini_backup_api_key' not in keychain


def test_gemini_backup_can_use_the_same_model_after_primary_quota(monkeypatch):
    monkeypatch.setattr(config_manager, "get_provider_mode", lambda: "gemini")
    monkeypatch.setattr(gemini, "_gemini_keys", lambda: ("primary-fixture", "backup-fixture"))
    monkeypatch.setattr(gemini, "_LADDERS", {gemini.SEARCH: ("grounded-model",)})
    monkeypatch.setattr(gemini, "_cooldown", {})
    monkeypatch.setattr(gemini, "_failure_counts", {})
    primary = Mock(side_effect=RuntimeError("429 RESOURCE_EXHAUSTED"))
    answer = SimpleNamespace(text="grounded answer")
    backup = Mock(return_value=answer)

    def client(*, key, timeout_ms):
        return SimpleNamespace(models=SimpleNamespace(
            generate_content=primary if key == "primary-fixture" else backup))

    monkeypatch.setattr(gemini, "client", client)
    assert gemini.call("Find sources", gemini.SEARCH) is answer
    assert gemini.call("Find more sources", gemini.SEARCH) is answer
    primary.assert_called_once()
    assert backup.call_count == 2


def test_explicit_external_gemini_key_cannot_fall_back_to_owner_keys(monkeypatch):
    monkeypatch.setattr(config_manager, "get_provider_mode", lambda: "gemini")
    monkeypatch.setattr(gemini, "_gemini_keys", lambda: ("owner-primary", "owner-backup"))
    monkeypatch.setattr(gemini, "_LADDERS", {gemini.SEARCH: ("grounded-model",)})
    monkeypatch.setattr(gemini, "_cooldown", {})
    monkeypatch.setattr(gemini, "_failure_counts", {})
    generate = Mock(side_effect=RuntimeError("401 UNAUTHENTICATED"))
    client = Mock(return_value=SimpleNamespace(models=SimpleNamespace(generate_content=generate)))
    monkeypatch.setattr(gemini, "client", client)
    assert gemini.call("Find sources", gemini.SEARCH, key="external-fixture") is None
    client.assert_called_once_with(timeout_ms=gemini.DEFAULT_TIMEOUT_MS, key="external-fixture")

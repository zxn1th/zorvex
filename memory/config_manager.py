import json
import os
import re
import copy
import shutil
import sys
import tempfile
import threading
import time
from functools import wraps
from pathlib import Path
from memory import credential_store

def get_base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent

BASE_DIR    = get_base_dir()
CONFIG_DIR  = BASE_DIR / "config"
CONFIG_FILE = CONFIG_DIR / "api_keys.json"
_CONFIG_LOCK = threading.RLock()
_CORRUPT_CONFIG = None
_CREDENTIAL_INDEX = "_zorvex_keychain_refs"  # Existing on-disk key retained for compatibility.
_KEYCHAIN_MIGRATION_ATTEMPTED = False
_KEYCHAIN_MIGRATION_WARNING_SHOWN = False
_SECRET_KEY_RE = re.compile(r"(?:api[_-]?key|(?:^|[_-])key$|token|secret|password|passwd|credential|access[_-]?token|refresh[_-]?token)", re.I)


class ConfigCorruptError(RuntimeError):
    """The config is preserved for repair and must not be overwritten."""


def _is_secret_field(name: str) -> bool:
    return name not in {_CREDENTIAL_INDEX, "voice_preset_key"} and bool(_SECRET_KEY_RE.search(str(name)))


def _credential_account(path: tuple[str, ...]) -> str:
    return "/" + "/".join(part.replace("~", "~0").replace("/", "~1") for part in path)


def _account_path(account: str) -> tuple[str, ...]:
    if not isinstance(account, str) or not account.startswith("/") or len(account) > 1024:
        raise ConfigCorruptError("OS credential-store index contains an invalid path")
    parts = tuple(part.replace("~1", "/").replace("~0", "~") for part in account[1:].split("/"))
    if not parts or any(not part or part in (".", "..") for part in parts):
        raise ConfigCorruptError("Keychain credential index contains an invalid path")
    return parts


def _secret_entries(value: dict, path: tuple[str, ...] = ()):
    for key, item in value.items():
        key = str(key)
        current = path + (key,)
        if _is_secret_field(key):
            yield current, item
        elif isinstance(item, dict):
            yield from _secret_entries(item, current)


def _set_mapping_path(data: dict, path: tuple[str, ...], value: str) -> None:
    target = data
    for part in path[:-1]:
        child = target.get(part)
        if not isinstance(child, dict):
            child = {}
            target[part] = child
        target = child
    target[path[-1]] = value


def _delete_mapping_path(data: dict, path: tuple[str, ...]) -> None:
    target = data
    parents = []
    for part in path[:-1]:
        child = target.get(part)
        if not isinstance(child, dict):
            return
        parents.append((target, part, child))
        target = child
    target.pop(path[-1], None)
    for parent, key, child in reversed(parents):
        if not child:
            parent.pop(key, None)
        else:
            break


def _restore_keychain_credentials(data: dict) -> None:
    refs = data.get(_CREDENTIAL_INDEX, [])
    if not isinstance(refs, list) or len(refs) > 256 or any(not isinstance(x, str) for x in refs):
        raise ConfigCorruptError("OS credential-store index is malformed")
    for account in refs:
        path = _account_path(account)
        try:
            secret = credential_store.get_secret(account)
        except credential_store.CredentialStoreError:
            # A locked Keychain must not erase its reference when an unrelated
            # setting is saved. Leave the secret unavailable until it unlocks.
            continue
        if secret is not None:
            _set_mapping_path(data, path, secret)


def _serialized(func):
    @wraps(func)
    def wrapped(*args, **kwargs):
        with _CONFIG_LOCK:
            return func(*args, **kwargs)
    return wrapped


def _read_config() -> dict:
    """Read config under the caller's lock; preserve and report malformed data."""
    global _CORRUPT_CONFIG
    if CONFIG_DIR.is_symlink():
        raise ConfigCorruptError("config directory must not be a symlink")
    if not CONFIG_FILE.exists() and not CONFIG_FILE.is_symlink():
        return {}
    if CONFIG_FILE.is_symlink():
        raise ConfigCorruptError("api_keys.json must not be a symlink")
    if os.name == "posix":
        os.chmod(CONFIG_FILE, 0o600)
    try:
        raw = CONFIG_FILE.read_text(encoding="utf-8")
    except OSError as exc:
        raise RuntimeError(f"Could not read api_keys.json: {exc}") from exc
    try:
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError("config root must be a JSON object")
    except (json.JSONDecodeError, UnicodeDecodeError, ValueError) as exc:
        if _CORRUPT_CONFIG is None:
            stamp = str(time.time_ns())
            backup = CONFIG_FILE.with_name(f"api_keys.json.corrupt.{stamp}")
            payload = CONFIG_FILE.read_bytes()
            fd = os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            _CORRUPT_CONFIG = backup
        raise ConfigCorruptError(
            f"api_keys.json is invalid and has been preserved at {_CORRUPT_CONFIG}; "
            "repair or remove the corrupt file before saving settings"
        ) from exc
    _CORRUPT_CONFIG = None
    _restore_keychain_credentials(data)
    return data


def _atomic_write_json(path: Path, data: dict) -> bool:
    """Atomically write settings, returning True if any credential stayed local.

    A locked macOS Keychain can fall back to the established private config
    file. Windows credentials must reach Credential Manager; if that secure
    backend is unavailable, preserve the old settings file and fail the save.
    """
    global _KEYCHAIN_MIGRATION_WARNING_SHOWN
    ensure_config_dir()
    stored = copy.deepcopy(data)
    stored.pop("spatial_hud_style", None)
    previous_refs = stored.pop(_CREDENTIAL_INDEX, [])
    if not isinstance(previous_refs, list) or len(previous_refs) > 256 or any(not isinstance(x, str) for x in previous_refs):
        raise ConfigCorruptError("Keychain credential index is malformed; config was not changed")
    for account in previous_refs:
        _account_path(account)
    # An absent value may mean Keychain access failed, rather than that the
    # owner cleared the credential. Only explicit empty values remove a ref.
    refs = set(previous_refs)
    # Earlier versions treated this public preset identifier as a credential.
    # Migrate only when it was recovered successfully from its old location.
    if stored.get("voice_preset_key"):
        refs.discard("/voice_preset_key")
    pending_delete = set()
    fallback_used = False
    for secret_path, secret_value in list(_secret_entries(stored)):
        account = _credential_account(secret_path)
        refs.discard(account)
        if secret_value in (None, ""):
            pending_delete.add(account)
            _delete_mapping_path(stored, secret_path)
        elif isinstance(secret_value, str):
            try:
                credential_store.set_secret(account, secret_value)
                verified_secret = credential_store.get_secret(account)
            except Exception:
                verified_secret = None
            if verified_secret == secret_value:
                refs.add(account)
                _delete_mapping_path(stored, secret_path)
            else:
                if sys.platform == "win32":
                    raise RuntimeError(
                        "Windows Credential Manager is unavailable; credentials were not saved"
                    )
                # macOS retains its established mode-0600 local fallback.
                fallback_used = True
        else:
            raise ValueError(f"Credential field {account} must be a string")
    pending_delete.update(set(previous_refs) - refs)
    if refs:
        stored[_CREDENTIAL_INDEX] = sorted(refs)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        if os.name == "posix":
            os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(stored, stream, indent=4, ensure_ascii=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        if os.name == "posix":
            os.chmod(path, 0o600)
            dir_fd = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        # Remove obsolete Keychain entries only after the new config is safely
        # committed. A cleanup error leaves an orphan, never a lost setting.
        for account in pending_delete:
            try:
                credential_store.delete_secret(account)
            except Exception:
                pass
        if fallback_used and not _KEYCHAIN_MIGRATION_WARNING_SHOWN:
            print("[Zorvex] OS credential store unavailable; credentials remain in api_keys.json with mode 0600")
            _KEYCHAIN_MIGRATION_WARNING_SHOWN = True
        return fallback_used
    except BaseException:
        try:
            os.close(fd)
        except OSError:
            pass
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise

@_serialized
def ensure_config_dir() -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    if CONFIG_DIR.is_symlink():
        raise ConfigCorruptError("config directory must not be a symlink")
    if os.name == "posix":
        os.chmod(CONFIG_DIR, 0o700)

@_serialized
def config_exists() -> bool:
    return CONFIG_FILE.exists()

@_serialized
def save_api_keys(gemini_api_key: str) -> None:
    ensure_config_dir()
    data = _read_config()
    data["gemini_api_key"] = gemini_api_key.strip()
    _atomic_write_json(CONFIG_FILE, data)

@_serialized
def load_api_keys() -> dict:
    global _KEYCHAIN_MIGRATION_ATTEMPTED, _KEYCHAIN_MIGRATION_WARNING_SHOWN
    ensure_config_dir()
    data = _read_config()
    legacy_secrets = any(value not in (None, "") for _, value in _secret_entries(data))
    if legacy_secrets and not data.get(_CREDENTIAL_INDEX) and not _KEYCHAIN_MIGRATION_ATTEMPTED:
        _KEYCHAIN_MIGRATION_ATTEMPTED = True
        try:
            # Migration is atomic: if Keychain access fails, the credential
            # stays in the mode-0600 settings file and settings remain usable.
            _atomic_write_json(CONFIG_FILE, data)
        except Exception as exc:
            if sys.platform == "win32":
                raise RuntimeError(
                    "Windows Credential Manager is unavailable; saved credentials were not loaded"
                ) from exc
            if not _KEYCHAIN_MIGRATION_WARNING_SHOWN:
                print(f"[Zorvex] Credential migration to the OS store failed: {exc}")
                _KEYCHAIN_MIGRATION_WARNING_SHOWN = True
    data.pop(_CREDENTIAL_INDEX, None)
    return data

def get_gemini_key() -> str | None:
    keys = get_gemini_keys()
    return keys[0] if keys else None


CLOUD_KEY_FIELDS = ("nvidia_key", "openrouter_key", "gemini_api_key", "gemini_backup_api_key")


def cloud_key_values(data: dict | None = None) -> dict[str, str]:
    """Resolve the four independent credentials from one settings snapshot."""
    data = load_api_keys() if data is None else data
    providers = data.get("providers")
    creds = providers.get("creds") if isinstance(providers, dict) else None
    auto = creds.get("auto_cloud") if isinstance(creds, dict) else None
    auto = auto if isinstance(auto, dict) else {}
    return {
        "nvidia_key": str(auto.get("nvidia_key") or os.getenv("NVIDIA_API_KEY", "")).strip(),
        "openrouter_key": str(auto.get("openrouter_key") or os.getenv("OPENROUTER_API_KEY", "")).strip(),
        "gemini_api_key": str(data.get("gemini_api_key") or os.getenv("GEMINI_API_KEY", "")).strip(),
        "gemini_backup_api_key": str(data.get("gemini_backup_api_key") or os.getenv("GEMINI_BACKUP_API_KEY", "")).strip(),
    }


def get_gemini_keys() -> tuple[str, ...]:
    keys = cloud_key_values()
    return tuple(dict.fromkeys(keys[field] for field in CLOUD_KEY_FIELDS[2:] if keys[field]))


@_serialized
def save_cloud_setup(values: dict[str, str], *, use_cloud: bool = False,
                     use_free_voice: bool = False) -> None:
    """Save only the entered keys and optionally select the automatic engine."""
    data = _read_config()
    block = data.setdefault("providers", {})
    auto = block.setdefault("creds", {}).setdefault("auto_cloud", {})
    for field in CLOUD_KEY_FIELDS:
        if field in values:
            target = auto if field in CLOUD_KEY_FIELDS[:2] else data
            target[field] = values[field].strip()
    if use_free_voice:
        if not cloud_key_values(data)["openrouter_key"]:
            raise ValueError("Enter an OpenRouter API key for Free Voice.")
        block["mode"] = PROVIDER_MODE_PIPELINE
        block["pipeline"] = {"stt": "whisper_cpp", "llm": "openrouter_free", "tts": "system_tts"}
    elif use_cloud:
        block["mode"] = PROVIDER_MODE_CLOUD
        auto.setdefault("preferred", "nvidia")
    data["cloud_setup_seen"] = True
    _atomic_write_json(CONFIG_FILE, data)

def is_configured() -> bool:
    key = get_gemini_key()
    return bool(key and len(key) > 15)


def get_assistant_name() -> str:
    """Return the configured assistant name, or 'Zorvex' if not set."""
    return load_api_keys().get("assistant_name", "Zorvex") or "Zorvex"


def get_user_name() -> str:
    """Return the configured user name for addressing."""
    return load_api_keys().get("user_name", "")


@_serialized
def save_assistant_config(assistant_name: str, user_name: str) -> None:
    """Persist assistant name and user name to config."""
    ensure_config_dir()
    data = _read_config()
    data["assistant_name"] = assistant_name.strip() or "Zorvex"
    data["user_name"] = user_name.strip()
    _atomic_write_json(CONFIG_FILE, data)


# ── Assistant voice ──────────────────────────────────────────────────────────
# Gemini Live prebuilt voices. Names are proper nouns — identical in every
# language, so this list is safe to show verbatim in any locale.
AVAILABLE_VOICES = ["Fenrir", "Charon", "Puck", "Orus", "Kore", "Aoede", "Leda", "Zephyr"]
DEFAULT_VOICE    = "Charon"

# Preset identifiers are stable settings keys; Gemini voice names remain the
# provider-facing values. ``voice_name`` is retained as a read/write alias for
# existing installations and widgets while the canonical value is migrated.
VOICE_PRESET_VOICES = {
    "tactical_prime": "Fenrir",
    "chief_of_staff": "Charon",
    "velocity": "Puck",
    "sentinel": "Orus",
    "aegis": "Kore",
    "muse": "Aoede",
    "nocturne": "Leda",
    "horizon": "Zephyr",
}
DEFAULT_VOICE_PRESET_KEY = "chief_of_staff"
_VOICE_TO_PRESET = {voice: key for key, voice in VOICE_PRESET_VOICES.items()}


def get_configured_voice() -> str:
    """Return the selected Gemini voice, without applying Auto-Nocturne."""
    data = load_api_keys()
    key = str(data.get("voice_preset_key", "") or "").strip().casefold()
    voice = VOICE_PRESET_VOICES.get(key)
    if voice:
        return voice
    legacy = data.get("gemini_voice_name", data.get("voice_name", DEFAULT_VOICE))
    legacy = str(legacy or DEFAULT_VOICE).strip()
    return legacy if legacy in AVAILABLE_VOICES else DEFAULT_VOICE


def get_voice_preset_key() -> str:
    """Return the canonical active preset key; old voice-only configs map in."""
    data = load_api_keys()
    key = str(data.get("voice_preset_key", "") or "").strip().casefold()
    if key in VOICE_PRESET_VOICES:
        return key
    voice = str(data.get("gemini_voice_name",
                         data.get("voice_name", DEFAULT_VOICE)) or DEFAULT_VOICE).strip()
    return _VOICE_TO_PRESET.get(voice, DEFAULT_VOICE_PRESET_KEY)


def get_auto_nocturne_enabled() -> bool:
    return bool(load_api_keys().get("auto_nocturne_enabled", False))


@_serialized
def save_auto_nocturne_enabled(enabled: bool) -> None:
    _patch_config(auto_nocturne_enabled=bool(enabled))


def get_voice() -> str:
    """Return the effective Gemini voice, including optional night mode."""
    if get_auto_nocturne_enabled():
        from core.local_time import now_india
        hour = now_india().hour
        if hour >= 23 or hour < 5:
            return "Leda"
    return get_configured_voice()


def get_gemini_voice_name() -> str:
    """Provider-facing name for speech_config's Gemini prebuilt voice."""
    return get_voice()


@_serialized
def save_voice(voice_name: str) -> None:
    """Persist the canonical preset key and Gemini name atomically."""
    ensure_config_dir()
    data = _read_config()
    v = (voice_name or "").strip()
    v = v if v in AVAILABLE_VOICES else DEFAULT_VOICE
    data["voice_preset_key"] = _VOICE_TO_PRESET[v]
    data["gemini_voice_name"] = v
    data["voice_name"] = v  # Backward-compatible alias for older config readers.
    _atomic_write_json(CONFIG_FILE, data)


def parse_voice_command(text: str) -> str | None:
    """Recognize a complete voice-selection command without reading settings."""
    match = re.fullmatch(
        r"\s*(?:please\s+)?switch\s+(?:voice\s+)?to\s+([a-z]+)"
        r"(?:\s+mode)?[.!?]?\s*", text or "", re.I)
    if not match:
        return None
    requested = match.group(1).casefold()
    return ("Leda" if requested == "nocturne" else
            next((voice for voice in AVAILABLE_VOICES
                  if voice.casefold() == requested), None))


def switch_voice_from_command(text: str) -> str | None:
    """Validate and persist an explicit voice or Nocturne-mode command."""
    selected = parse_voice_command(text)
    if selected is not None:
        save_voice(selected)
    return selected


def get_wake_word_enabled() -> bool:
    """Whether local wake-word gating is on (assistant sleeps until 'Hey Zorvex')."""
    return load_api_keys().get("wake_word_enabled", False)


@_serialized
def save_wake_word_enabled(enabled: bool) -> None:
    ensure_config_dir()
    data = _read_config()
    data["wake_word_enabled"] = bool(enabled)
    _atomic_write_json(CONFIG_FILE, data)


def get_follow_up_listening_seconds() -> int:
    settings = load_api_keys()
    if settings.get("follow_up_listening_enabled") is not True:
        return 0
    from core.follow_up import bounded_follow_up_seconds
    return bounded_follow_up_seconds(settings.get("follow_up_listening_seconds"))


def save_follow_up_listening_enabled(enabled: bool) -> None:
    _save_flag("follow_up_listening_enabled", bool(enabled))


def save_follow_up_listening_seconds(seconds: int) -> None:
    from core.follow_up import bounded_follow_up_seconds
    _save_flag("follow_up_listening_seconds", bounded_follow_up_seconds(seconds))


def get_push_to_talk_enabled() -> bool:
    """Hold-a-key-to-speak. When on, the mic is closed unless the chord is held."""
    return load_api_keys().get("push_to_talk_enabled", False)


@_serialized
def save_push_to_talk_enabled(enabled: bool) -> None:
    _save_flag("push_to_talk_enabled", enabled)


def get_pipeline_endpointing() -> dict[str, bool]:
    data = load_api_keys()
    return {
        "adaptive": data.get("pipeline_adaptive_endpointing") is True,
        "neural": data.get("pipeline_neural_vad") is True,
    }


def save_pipeline_adaptive_endpointing(enabled: bool) -> None:
    _save_flag("pipeline_adaptive_endpointing", bool(enabled))


def save_pipeline_neural_vad(enabled: bool) -> None:
    _save_flag("pipeline_neural_vad", bool(enabled))


def get_interruption_tolerance_enabled() -> bool:
    return load_api_keys().get("interruption_tolerance_enabled") is True


def save_interruption_tolerance_enabled(enabled: bool) -> None:
    _save_flag("interruption_tolerance_enabled", bool(enabled))


def get_spoken_text_normalization_enabled() -> bool:
    return load_api_keys().get("spoken_text_normalization_enabled") is True


def save_spoken_text_normalization_enabled(enabled: bool) -> None:
    _save_flag("spoken_text_normalization_enabled", bool(enabled))


def get_local_acoustic_hints_enabled() -> bool:
    return load_api_keys().get("local_acoustic_hints_enabled") is True


def save_local_acoustic_hints_enabled(enabled: bool) -> None:
    _save_flag("local_acoustic_hints_enabled", bool(enabled))


def get_event_proactivity_enabled() -> bool:
    return load_api_keys().get("event_proactivity_enabled") is True


def save_event_proactivity_enabled(enabled: bool) -> None:
    _save_flag("event_proactivity_enabled", bool(enabled))


def get_topic_memory_recall_enabled() -> bool:
    return load_api_keys().get("topic_memory_recall_enabled") is True


def save_topic_memory_recall_enabled(enabled: bool) -> None:
    _save_flag("topic_memory_recall_enabled", bool(enabled))


# ── Live-session tuning ──────────────────────────────────────────────────────
# Everything here is optional and has a working default, so an untouched
# config behaves exactly like a configured one. Each value is also a way out:
# if a future model dislikes one of these, set it back and nothing else changes.

def get_thinking_enabled() -> bool:
    """Whether the Live model may spend tokens thinking before it answers.

    Off by default. A voice assistant is judged on how fast it starts talking,
    and the reasoning that actually needs deliberation in this app is delegated
    to the planning tools, which run on a separate non-Live model.
    """
    return bool(load_api_keys().get("thinking_enabled", False))


@_serialized
def save_thinking_enabled(enabled: bool) -> None:
    _save_flag("thinking_enabled", enabled)


def get_turn_tuning() -> dict:
    """How eagerly the server decides you have stopped speaking.

    OFF by default, and that default was earned. Cutting turns shorter looks
    like a free speed win and is not: proactive audio has to judge whether an
    utterance was even addressed to the assistant, and a turn clipped early
    gives it less to judge, so it stays quiet — and the reply to your first
    sentence only arrives once your second one has given it enough context.
    That reads as the assistant being a turn behind, which is far worse than
    the fraction of a second the tuning saves.

    Turn it on with "turn_tuning": {"enabled": true} if your own microphone and
    speaking pace suit it. `silence_ms` is the one that is felt: the pause the
    server sits through before accepting your turn is over.
    """
    cfg = load_api_keys().get("turn_tuning")
    cfg = cfg if isinstance(cfg, dict) else {}

    def _int(key, default, lo, hi):
        try:
            return max(lo, min(hi, int(cfg.get(key, default))))
        except (TypeError, ValueError):
            return default

    return {
        "enabled":    bool(cfg.get("enabled", False)),
        "silence_ms": _int("silence_ms", 550, 200, 3000),
        "prefix_ms":  _int("prefix_ms", 150, 0, 1000),
        # "high" = quicker to decide speech has ended.
        "end_sensitivity":   str(cfg.get("end_sensitivity", "high")).lower(),
        "start_sensitivity": str(cfg.get("start_sensitivity", "default")).lower(),
    }


@_serialized
def save_turn_tuning(values: dict) -> None:
    ensure_config_dir()
    data = _read_config()
    cur = data.get("turn_tuning")
    cur = dict(cur) if isinstance(cur, dict) else {}
    cur.update(values or {})
    data["turn_tuning"] = cur
    _atomic_write_json(CONFIG_FILE, data)


def get_proactive_audio_enabled() -> bool:
    """Whether the model gets to decide an utterance was not aimed at it and
    stay quiet.

    On by default — it is what stops the assistant answering the room. But it
    is also the first thing to switch off if replies ever seem to arrive a turn
    late: what looks like lag is usually the model having judged your previous
    sentence as not addressed to it, and only changing its mind once the next
    one arrives.
    """
    return bool(load_api_keys().get("proactive_audio", True))


@_serialized
def save_proactive_audio_enabled(enabled: bool) -> None:
    _save_flag("proactive_audio", enabled)


MEDIA_RESOLUTIONS = ("default", "low", "medium", "high")


def get_media_resolution() -> str:
    """How finely the model tokenises the screenshots and camera frames it is
    sent. 'medium' keeps on-screen text readable at a fraction of the tokens a
    full-resolution frame costs; 'low' is cheaper still but starts losing small
    text, which is most of what screen captures are for."""
    v = str(load_api_keys().get("media_resolution", "medium")).strip().lower()
    return v if v in MEDIA_RESOLUTIONS else "medium"


@_serialized
def save_media_resolution(value: str) -> None:
    v = str(value or "").strip().lower()
    _save_flag("media_resolution", v if v in MEDIA_RESOLUTIONS else "medium")


@_serialized
def _save_flag(key: str, value) -> None:
    """Read-modify-write one key without disturbing the rest of the config."""
    ensure_config_dir()
    data = _read_config()
    data[key] = bool(value) if isinstance(value, bool) else value
    _atomic_write_json(CONFIG_FILE, data)


def get_brief_enabled() -> bool:
    return load_api_keys().get("morning_brief_enabled", True)


@_serialized
def save_brief_enabled(enabled: bool) -> None:
    ensure_config_dir()
    data = _read_config()
    data["morning_brief_enabled"] = enabled
    _atomic_write_json(CONFIG_FILE, data)


# ── Audio devices ────────────────────────────────────────────────────────────
# Stored as device NAMES, not sounddevice indices. Indices shift every time a
# USB device is plugged in or removed, so a saved index silently starts pointing
# at a different microphone. The empty string means "system default", which is
# both the factory setting and what an unresolvable saved device falls back to —
# so unplugging a headset degrades to the built-in speakers instead of crashing.

@_serialized
def _patch_config(**fields) -> None:
    """Read-modify-write one or more keys in api_keys.json.

    Every setter in this file open-coded this. Collapsing it here means a new
    setting is one line, and there is one place where a corrupt config file is
    handled instead of nine."""
    ensure_config_dir()
    data = _read_config()
    data.update(fields)
    _atomic_write_json(CONFIG_FILE, data)


def get_input_device() -> str:
    """Microphone device name, or '' for the system default."""
    return (load_api_keys().get("input_device", "") or "").strip()


@_serialized
def save_input_device(name: str) -> None:
    _patch_config(input_device=(name or "").strip())


def get_output_device() -> str:
    """Speaker device name, or '' for the system default."""
    return (load_api_keys().get("output_device", "") or "").strip()


@_serialized
def save_output_device(name: str) -> None:
    _patch_config(output_device=(name or "").strip())


def get_plugin_enabled(plugin_name: str) -> bool:
    """Plugins are enabled by default the moment they're discovered (opt-out model)."""
    return load_api_keys().get("plugins_enabled", {}).get(plugin_name, True)


# ── Per-plugin settings ("tokens" / connection details) ───────────────────────
# Generic store so a plugin can declare its own config fields (PLUGIN_SETTINGS)
# and the settings UI renders + persists them WITHOUT any core edit — keeping the
# drop-in model intact. Values live under plugin_config[<namespace>][<key>].
# A namespace defaults to the plugin name, but a suite of plugins (e.g. the
# several printer plugins) can share ONE namespace.
def get_plugin_config(namespace: str) -> dict:
    """All stored values for a namespace (empty dict if none set yet)."""
    cfg = load_api_keys().get("plugin_config")
    val = cfg.get(namespace) if isinstance(cfg, dict) else None
    return dict(val) if isinstance(val, dict) else {}


def get_plugin_setting(namespace: str, key: str, default=None):
    """A single value from a namespace, or `default` if unset."""
    return get_plugin_config(namespace).get(key, default)


@_serialized
def save_plugin_config(namespace: str, values: dict) -> None:
    """Merge `values` into a namespace's stored config (read-modify-write, like
    every other helper here). Only the provided keys are touched."""
    ensure_config_dir()
    data = _read_config()
    pc = data.get("plugin_config")
    if not isinstance(pc, dict):
        pc = {}
    cur = pc.get(namespace)
    if not isinstance(cur, dict):
        cur = {}
    cur.update(values)
    pc[namespace] = cur
    data["plugin_config"] = pc
    _atomic_write_json(CONFIG_FILE, data)


@_serialized
def save_plugin_enabled(plugin_name: str, enabled: bool) -> None:
    ensure_config_dir()
    data = _read_config()
    plugins_cfg = data.get("plugins_enabled")
    if not isinstance(plugins_cfg, dict):
        plugins_cfg = {}
    plugins_cfg[plugin_name] = enabled
    data["plugins_enabled"] = plugins_cfg
    _atomic_write_json(CONFIG_FILE, data)

# ── Providers: local STT/LLM/TTS and non-Gemini APIs ─────────────────────────
# Stored here rather than in a file of their own, for the same reason plugin
# settings are: one config to back up, one already in .gitignore, one place a
# user knows to look.
#
# The important property is what happens when nobody has configured anything.
# `get_provider_mode()` returns "gemini" on a config that has never heard of
# providers, and every caller checks that BEFORE importing the providers
# package — so an ordinary install never executes a line of it. This is the
# whole basis of the claim that the folder costs nothing when unused.
PROVIDER_MODE_GEMINI = "gemini"      # the conversation runs on the Live API
PROVIDER_MODE_HYDROGEN = "hydrogen"  # Hydrogen with separate Gemini speech models
PROVIDER_MODE_PIPELINE = "pipeline"  # STT -> LLM -> TTS, assembled from providers
PROVIDER_MODE_CLOUD = "cloud"        # NVIDIA, OpenRouter and Gemini with independent speech
_PROVIDER_MODES = (PROVIDER_MODE_GEMINI, PROVIDER_MODE_HYDROGEN, PROVIDER_MODE_PIPELINE,
                   PROVIDER_MODE_CLOUD)


def get_providers() -> dict:
    """The whole providers block, or an empty dict."""
    data = load_api_keys()
    if "providers" not in data:
        return {}
    val = data["providers"]
    if not isinstance(val, dict):
        raise ConfigCorruptError("providers settings must be a JSON object")
    return dict(val)


def get_provider_mode() -> str:
    """Which engine holds the conversation. Defaults to Gemini Live."""
    mode = str(get_providers().get("mode", "") or "").strip().lower()
    if not mode:
        return PROVIDER_MODE_GEMINI
    if mode not in _PROVIDER_MODES:
        raise ConfigCorruptError("provider mode must be 'gemini', 'hydrogen', 'pipeline', or 'cloud'")
    return mode


def get_provider_config(provider_id: str) -> dict:
    """Stored settings for one provider — address, model, key, limits."""
    data = load_api_keys()
    block = data.get("providers", {})
    if not isinstance(block, dict):
        raise ConfigCorruptError("providers settings must be a JSON object")
    creds = block.get("creds")
    val = creds.get(provider_id) if isinstance(creds, dict) else None
    result = dict(val) if isinstance(val, dict) else {}
    if provider_id == "openrouter_free":
        result["openrouter_key"] = cloud_key_values(data)["openrouter_key"]
    if provider_id == "auto_cloud":
        result.update({field: data[field] for field in CLOUD_KEY_FIELDS[2:] if data.get(field)})
    # TTS settings have one persisted speaking-rate key even where provider
    # constructors retain their established ``rate`` / ``speed`` argument.
    field = {"system_tts": "rate", "piper": "speed"}.get(provider_id)
    if field:
        if "speaking_rate" not in result:
            result["speaking_rate"] = result.get(field, 0 if field == "rate" else 1.0)
        result[field] = result["speaking_rate"]
    return result


def get_pipeline() -> dict:
    """Which provider fills each slot of the pipeline engine."""
    val = get_providers().get("pipeline")
    return dict(val) if isinstance(val, dict) else {}


def get_sidecar_provider() -> str:
    """Provider for one-shot requests Gemini cannot answer.

    Separate from the conversation on purpose: these are different jobs with
    different failure modes. Gemini's Live quota and its text quota are separate
    pools, and on the free tier it is the text pool that runs out first — which
    kills document reading, screen reasoning and code generation while the
    conversation carries on. Being able to point only those at another model,
    without changing the voice at all, is the cheapest useful thing this whole
    folder does.
    """
    return str(get_providers().get("sidecar", "") or "").strip() or "auto_cloud"


@_serialized
def _patch_providers(**fields) -> None:
    p = get_providers()
    p.update(fields)
    _patch_config(providers=p)


@_serialized
def save_provider_mode(mode: str) -> None:
    mode = (mode or "").strip().lower()
    _patch_providers(mode=mode if mode in _PROVIDER_MODES else PROVIDER_MODE_GEMINI)


@_serialized
def save_provider_config(provider_id: str, values: dict) -> None:
    """Merge settings for one provider. Only the given keys are touched, so the
    panel can save one field without reading and rewriting the rest. Local TTS
    rates are stored under the same ``speaking_rate`` key for every provider;
    the provider-specific constructor alias is added by get_provider_config()."""
    values = dict(values or {})
    rate_field = {"system_tts": "rate", "piper": "speed"}.get(provider_id)
    if rate_field:
        if rate_field in values and "speaking_rate" not in values:
            values["speaking_rate"] = values[rate_field]
        values.pop(rate_field, None)
    p = get_providers()
    creds = p.get("creds")
    if not isinstance(creds, dict):
        creds = {}
    cur = creds.get(provider_id)
    cur = dict(cur) if isinstance(cur, dict) else {}
    cur.update(values or {})
    creds[provider_id] = cur
    p["creds"] = creds
    _patch_config(providers=p)


def get_local_tts_fallback() -> dict:
    """Return the selected local TTS provider's voice and normalized rate."""
    provider_id = str(get_pipeline().get("tts") or "").strip()
    if not provider_id:
        return {"provider": "", "voice": "", "speaking_rate": None}
    config = get_provider_config(provider_id)
    return {
        "provider": provider_id,
        "voice": str(config.get("voice") or "").strip(),
        "speaking_rate": config.get("speaking_rate"),
    }


@_serialized
def save_local_tts_fallback(*, voice=None, speaking_rate=None) -> bool:
    """Save fallback settings through the selected local TTS provider config."""
    provider_id = str(get_pipeline().get("tts") or "").strip()
    if provider_id not in {"system_tts", "piper"}:
        return False
    values = {}
    if voice is not None:
        values["voice"] = str(voice).strip()
    if speaking_rate is not None:
        values["speaking_rate"] = speaking_rate
    if values:
        save_provider_config(provider_id, values)
    return True


@_serialized
def save_pipeline(stt: str = None, llm: str = None, tts: str = None) -> None:
    """Set one or more pipeline slots. `None` leaves a slot alone; '' clears it."""
    p = get_providers()
    pipe = p.get("pipeline")
    pipe = dict(pipe) if isinstance(pipe, dict) else {}
    for slot, value in (("stt", stt), ("llm", llm), ("tts", tts)):
        if value is not None:
            pipe[slot] = str(value).strip()
    p["pipeline"] = pipe
    _patch_config(providers=p)


@_serialized
def save_sidecar_provider(provider_id: str) -> None:
    _patch_providers(sidecar=(provider_id or "").strip())


def get_sidecar_first() -> bool:
    """Whether the side-call provider is tried BEFORE Gemini rather than after.

    Off by default: measured in core/gemini.py, the Gemini rungs answer a short
    request in well under a second, and a local model on ordinary hardware does
    not. On means something specific — 'I would rather this stayed on my
    machine, and I accept it being slower' — so it is a choice someone makes,
    never a default they inherit.
    """
    return bool(get_providers().get("sidecar_first", False))


@_serialized
def save_sidecar_first(enabled: bool) -> None:
    _patch_providers(sidecar_first=bool(enabled))


@_serialized
def save_providers(mode: str = None, pipeline: dict = None, creds: dict = None,
                   sidecar: str = None, sidecar_first: bool = None) -> None:
    """Write the whole providers block in ONE file write.

    The settings panel used to call five setters in a row — one per provider's
    credentials, then the mode, then the pipeline, then the two side-call
    keys — and every one of them was a separate read-modify-write of
    api_keys.json. Five reads and five writes of the same file, in sequence,
    while the panel's own APPLY was already triggering a reconnect that makes
    main.py write to it too. Any interleaving loses whichever key was written
    first, and the one people noticed was the mode: set MY OWN SETUP, save,
    reopen, and it says Gemini again.

    `None` leaves a section alone; `creds` is merged per provider so a panel
    that only edited one does not have to send the others.
    """
    ensure_config_dir()
    data = _read_config()

    block = data.get("providers")
    block = dict(block) if isinstance(block, dict) else {}

    if mode is not None:
        m = str(mode).strip().lower()
        block["mode"] = m if m in _PROVIDER_MODES else PROVIDER_MODE_GEMINI
    if pipeline is not None:
        current = block.get("pipeline")
        current = dict(current) if isinstance(current, dict) else {}
        current.update({k: str(v or "").strip() for k, v in pipeline.items()})
        block["pipeline"] = current
    if creds is not None:
        store = block.get("creds")
        store = dict(store) if isinstance(store, dict) else {}
        for pid, values in (creds or {}).items():
            one = store.get(pid)
            one = dict(one) if isinstance(one, dict) else {}
            one.update(values or {})
            store[pid] = one
        block["creds"] = store
    if sidecar is not None:
        block["sidecar"] = str(sidecar or "").strip()
    if sidecar_first is not None:
        block["sidecar_first"] = bool(sidecar_first)

    data["providers"] = block
    _atomic_write_json(CONFIG_FILE, data)

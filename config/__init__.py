# config/__init__.py
import platform

def _platform_os() -> str:
    """Return the actual host platform; saved preferences cannot spoof it."""
    return {"Windows": "windows", "Darwin": "mac", "Linux": "linux"}.get(
        platform.system(), "unsupported"
    )

def get_config() -> dict:
    from memory.config_manager import load_api_keys
    return load_api_keys()

def get_os() -> str:
    """Returns the actual host OS, never a stale value from user config."""
    return _platform_os()

def is_windows() -> bool: return get_os() == "windows"
def is_mac()     -> bool: return get_os() == "mac"
def is_linux()   -> bool: return get_os() == "linux"

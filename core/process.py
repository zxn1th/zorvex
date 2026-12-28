"""Apply credential scrubbing to every Python subprocess created by Zorvex."""
from __future__ import annotations

import os
import re
import subprocess
import threading

_LOCK = threading.RLock()
_SECRET_ENV = re.compile(
    r"(?:^|_)(?:API_KEY|ACCESS_KEY|SECRET|TOKEN|PASSWORD|PASSWD|CREDENTIALS?|"
    r"AUTHORIZATION|PRIVATE_KEY|VAULT(?:_PATH)?)(?:$|_)",
    re.I,
)


def scrub_child_environment(environment=None) -> dict:
    """Copy an environment while removing variables likely to carry secrets."""
    source = os.environ if environment is None else environment
    clean = {}
    for key, value in source.items():
        label = key.decode("ascii", "ignore") if isinstance(key, bytes) else str(key)
        if _SECRET_ENV.search(label):
            continue
        clean[key] = value
    return clean


def install_subprocess_environment_filter():
    """Filter implicit and explicitly provided environments at the Popen edge.

    Use a subclass rather than a function wrapper so isinstance checks against
    ``subprocess.Popen`` continue to work throughout the application.
    Returns the original class when it installed the filter; None means the
    filter was already active.
    """
    with _LOCK:
        current = subprocess.Popen
        original = getattr(current, "_zorvex_original_popen", current)
        if getattr(current, "_zorvex_environment_filter", False):
            return None

        class CredentialScrubbingPopen(original):
            _zorvex_environment_filter = True
            _zorvex_original_popen = original

            def __init__(self, *args, **kwargs):
                kwargs["env"] = scrub_child_environment(kwargs.get("env"))
                super().__init__(*args, **kwargs)

        CredentialScrubbingPopen.__name__ = "Popen"
        CredentialScrubbingPopen.__qualname__ = "Popen"
        subprocess.Popen = CredentialScrubbingPopen
        return original


def restore_subprocess_class(original) -> None:
    """Restore an original Popen class after isolated tests."""
    with _LOCK:
        if getattr(subprocess.Popen, "_zorvex_environment_filter", False):
            subprocess.Popen = original

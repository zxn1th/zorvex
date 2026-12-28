"""Read-only installation checks. No GUI, network, recording or config migration.

Run from any directory: python /path/to/Zorvex/scripts/doctor.py [--json]
"""
from __future__ import annotations

import argparse
from importlib import metadata
import json
from pathlib import Path
import platform
import re
import stat
import sys

ROOT = Path(__file__).resolve().parents[1]


def check_installation(root: Path = ROOT) -> list[dict[str, str]]:
    checks = []

    def add(name, status, detail):
        checks.append({"name": name, "status": status, "detail": detail})

    system = platform.system()
    supported = system in {"Darwin", "Windows"}
    add("platform", "ok" if supported else "error",
        f"{system} desktop detected." if supported else
        "Desktop controls are supported on macOS and Windows.")
    version = sys.version_info[:2]
    add("python", "error" if version < (3, 11) else "warning" if version > (3, 13) else "ok",
        f"Python {version[0]}.{version[1]}; tested desktop versions are 3.11–3.13.")

    manifest = root / "requirements.txt"
    try:
        requirements = manifest.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        add("dependencies", "error", "Cannot read requirements.txt; restore the source checkout.")
    else:
        missing = []
        for line in requirements:
            requirement = line.partition("#")[0].strip()
            if not requirement:
                continue
            if 'sys_platform == "darwin"' in requirement and system != "Darwin":
                continue
            if 'sys_platform == "win32"' in requirement and system != "Windows":
                continue
            match = re.match(r"[A-Za-z0-9][A-Za-z0-9_.-]*", requirement)
            if not match:
                continue
            name = match.group()
            try:
                metadata.version(name)
            except metadata.PackageNotFoundError:
                missing.append(name)
        add("dependencies", "error" if missing else "ok",
            "Missing: " + ", ".join(missing) + ". Run python setup.py in your virtual environment."
            if missing else "Declared distributions are installed (presence check only; version bounds are unverified). "
            "Run python -m pip check for dependency conflicts.")

    config = root / "config" / "api_keys.json"
    if config.is_symlink() or config.parent.is_symlink():
        add("configuration", "error", "Configuration paths must not be symlinks.")
    elif not config.exists():
        add("configuration", "warning", "First launch: configure an engine in Engine & Providers.")
    else:
        try:
            if config.stat().st_size > 2 * 1024 * 1024:
                raise ValueError("Oversized configuration")
            data = json.loads(config.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("Invalid configuration root")
            providers = data.get("providers", {})
            if not isinstance(providers, dict):
                raise ValueError("Invalid providers")
            mode = str(providers.get("mode", "") or "").strip().lower() or "gemini"
            if mode not in ("gemini", "hydrogen", "pipeline", "cloud"):
                raise ValueError("Invalid engine mode")
            pipeline = providers.get("pipeline", {})
            if mode == "pipeline" and (not isinstance(pipeline, dict)
                                       or not isinstance(pipeline.get("llm"), str)
                                       or not pipeline["llm"].strip()):
                add("configuration", "error", "Pipeline mode needs a language model in Engine & Providers.")
            else:
                add("configuration", "ok", f"Valid settings; selected engine: {mode}. Credentials were not tested.")
            if system != "Windows":
                if stat.S_IMODE(config.stat().st_mode) & 0o077:
                    add("config_permissions", "warning", "Restrict config/api_keys.json to the owner (chmod 600).")
        except (OSError, UnicodeError, ValueError, TypeError):
            # Do not interpolate exception text: malformed JSON can contain secrets.
            add("configuration", "error", "Unreadable or invalid settings. Preserve the file and repair it before saving.")

    if system == "Windows":
        next_steps = ("Launch Zorvex with pythonw.exe and confirm with Windows Hello. "
                      "Use Windows access in Zorvex to check UI Automation and screen capture. "
                      "Provider connectivity, audio and desktop actions require a live Windows acceptance check.")
    else:
        next_steps = ("Open Zorvex.app and confirm with Touch ID. "
                      "Use macOS access in Zorvex to check Microphone, Accessibility and Screen Recording. "
                      "Provider connectivity, audio and desktop actions require a live acceptance check.")
    add("next_steps", "info", next_steps)
    return checks


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="Print structured results without exposing secrets")
    args = parser.parse_args(argv)
    checks = check_installation()
    if args.json:
        print(json.dumps({"checks": checks, "ready": not any(c["status"] == "error" for c in checks)}, indent=2))
    else:
        for check in checks:
            print(f"[{check['status'].upper()}] {check['name']}: {check['detail']}")
    return int(any(check["status"] == "error" for check in checks))


if __name__ == "__main__":
    raise SystemExit(main())

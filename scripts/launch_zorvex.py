"""Finder entry point; --check validates it without opening a session."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

if __name__ == "__main__":
    from core.launcher import launch
    try:
        raise SystemExit(launch(root=ROOT))
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"Zorvex could not start: {exc}", file=sys.stderr)
        raise SystemExit(1)

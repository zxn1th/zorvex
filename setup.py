"""Install Zorvex dependencies for its supported desktop operating systems."""
import platform
import shlex
import subprocess
import sys
from pathlib import Path

OS = platform.system()
HERE = Path(__file__).resolve().parent

MIN_PY = (3, 11)        # hard floor: below this the syntax used here won't parse
MAX_PY = (3, 13)        # highest version this is actually tested on


def _run(label: str, args: list[str]) -> None:
    print(f"\n▶ {label}")
    subprocess.run(args, check=True, cwd=HERE)


def _check_python() -> None:
    """Fail immediately and clearly rather than deep inside a pip resolver.

    A wrong interpreter is the single most common way this install goes sideways,
    and the error it produces on its own names a wheel, not the real problem.
    """
    v = sys.version_info[:2]
    if v > MAX_PY:
        # Newer is a warning, not a wall. Turning away someone who installed
        # today's Python is a worse first impression than a version that
        # turns out to work fine, and if a wheel really is missing pip says
        # so plainly.
        print(f"\n⚠️  Python {v[0]}.{v[1]} is newer than the "
              f"{MAX_PY[0]}.{MAX_PY[1]} this is tested on. Continuing — if a "
              f"package has no wheel yet, install Python "
              f"{MAX_PY[0]}.{MAX_PY[1]} and run setup with that.")
        return
    if v < MIN_PY:
        print(f"\n❌ Python {v[0]}.{v[1]} detected — ZORVEX needs at "
              f"least Python {MIN_PY[0]}.{MIN_PY[1]}.")
        print("   Install a supported Python version and run setup.py again.")
        sys.exit(1)


def main() -> None:
    print(f"⚙  ZORVEX setup — detected OS: {OS or 'unknown'}, "
          f"Python {sys.version_info[0]}.{sys.version_info[1]}")
    if OS not in {"Darwin", "Windows"}:
        print("\n❌ Zorvex desktop controls are supported on macOS and Windows. Setup stopped.")
        sys.exit(1)
    _check_python()

    _run(f"Installing {OS} Python dependencies…",
         [sys.executable, "-m", "pip", "install", "-r", str(HERE / "requirements.txt")])

    # Chromium covers Chrome/Edge/Opera/Brave/Vivaldi; Firefox and WebKit cover
    # their corresponding browser-control engines. WebKit is Playwright's
    # automation browser, not the user's signed-in Safari profile.
    # Not fatal: these are a few hundred megabytes from a CDN that a corporate
    # network or a flaky connection can refuse, and everything except browser
    # automation works without them. Failing the whole install there would send
    # a user away from a working app.
    try:
        _run("Installing Playwright browsers (chromium + firefox + webkit)…",
             [sys.executable, "-m", "playwright", "install", "chromium", "firefox", "webkit"])
    except (subprocess.CalledProcessError, FileNotFoundError) as e:
        print(f"\n⚠️  Playwright browsers were not installed ({e}).")
        print("    Everything except browser automation works. Retry later with:")
        print(f"    {shlex.quote(sys.executable)} -m playwright install chromium firefox webkit")

    if OS == "Windows":
        print("\nℹ️  Windows note — Windows Hello, UI Automation, Credential Manager, "
              "PowerShell and Windows Terminal use native Windows services. "
              "The desktop must be unlocked for interactive automation.")
    else:
        print("\nℹ️  macOS note — desktop permissions and Keychain use native macOS services.")
    print("    Optional local services are not installed by setup.")

    print("\n✅ Setup complete!")
    print(f"   1) Open the project folder: {HERE}")
    print("   2) Check this installation: python scripts/doctor.py")
    print("   3) Launch with python main.py or create a desktop shortcut in Zorvex settings.")
    print("   4) Confirm with Windows Hello or Touch ID when prompted.")
    print("   5) Select your engine in Setup → Engine & Providers.")
    print("   6) (Optional) Enable the wake word from ⚙ → WAKE WORD.")


if __name__ == "__main__":
    main()

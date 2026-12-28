"""Read the desktop capabilities available from the active OS adapter."""
from __future__ import annotations

import platform
from dataclasses import dataclass, field


@dataclass
class Support:
    os_name: str
    can_control_input: bool = False
    can_capture_screen: bool = False
    can_focus_windows: bool = False
    notes: list[str] = field(default_factory=list)

    @property
    def fully_capable(self) -> bool:
        return (self.can_control_input and self.can_capture_screen
                and self.can_focus_windows)


def _snapshot() -> dict:
    from core.native_desktop import permissions
    value = permissions()
    if not isinstance(value, dict):
        raise ValueError("Platform permission probe returned an invalid snapshot")
    for key in ("accessibility", "screen_recording"):
        if type(value.get(key)) is not bool:
            raise ValueError(f"Platform permission probe returned an invalid {key} state")
    return value


def detect() -> Support:
    """Check declared native adapter availability without granting permissions."""
    system = platform.system() or "unknown"
    support = Support(os_name={"Darwin": "macOS", "Windows": "Windows"}.get(system, system))
    if system not in {"Darwin", "Windows"}:
        support.notes.append(f"Native desktop automation is not implemented for {support.os_name}.")
        return support
    try:
        actual = _snapshot()
        accessibility = actual["accessibility"]
        screen_capture = actual["screen_recording"]
        support.can_control_input = accessibility
        support.can_focus_windows = accessibility
        support.can_capture_screen = screen_capture
        if not accessibility:
            from core.macos_permissions import desktop_permission_guidance
            support.notes.append(desktop_permission_guidance("accessibility"))
        if not screen_capture:
            from core.macos_permissions import desktop_permission_guidance
            support.notes.append(desktop_permission_guidance("screen_recording"))
        if system == "Windows":
            support.notes.append(
                "Windows desktop actions require an unlocked interactive session. "
                "Foreground activation can be refused by Windows and is verified after each request."
            )
    except Exception as exc:
        support.notes.append(
            f"{support.os_name} desktop capabilities could not be checked: {type(exc).__name__}. "
            "Desktop tools will report the exact dependency or operating-system failure when used."
        )
    return support


def describe_for_model(support: Support) -> list[str]:
    lines: list[str] = []
    if not support.can_control_input:
        lines.append(
            f"- Native accessibility or input support is unavailable on {support.os_name}. "
            "Check desktop_accessibility status before using desktop controls."
        )
    if not support.can_capture_screen:
        lines.append(
            f"- Screen capture is unavailable on {support.os_name}. "
            "Check desktop_accessibility status before capturing the screen."
        )
    if not support.can_focus_windows and support.can_control_input:
        lines.append("- Window activation is not available in this session.")
    return lines


def describe_for_user(support: Support) -> list[str]:
    return [f"SYS: {note}" for note in support.notes]

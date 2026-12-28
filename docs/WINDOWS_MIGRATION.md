# Zorvex on Windows: migration map

## Preserved identity

The repository identifies Zenith as Zorvex's owner and creator, AURVYN as the
company, and Zorvex as Zenith's personal assistant. The operating-system work
does not change those values, the model/provider configuration, or the assistant
prompt.

## Current implementation map

| Area | Windows path | State |
| --- | --- | --- |
| Startup | `core/bootstrap.py`, `core/launcher.py` | Windows startup gate removed; virtual-environment path and process lock have Windows branches. |
| UI Automation | `core/windows_desktop.py` through `core/native_desktop.py` | Uses Win32 window enumeration and pywinauto UI Automation. Mutations revalidate the foreground target; text edits check their readback, and button presses require a follow-up inspection. |
| Keyboard and mouse | `actions/computer_control.py` | Existing PyAutoGUI path is enabled after native capability checks. |
| Screen capture | `core/live_screen.py`, `core/windows_desktop.py` | MSS provides one-shot/live display capture when installed. Each physical display can be selected by the live-screen adapter. |
| Owner session | `core/owner_auth.py`, `core/device_verification.py`, `memory/credential_store.py` | Windows Hello desktop interop is implemented for Windows 11 build 22000 or newer. The session token is stored in the current user's Windows Credential Manager and expires under a configurable policy. |
| Application setup | `setup.py`, `requirements.txt` | Setup accepts Windows and installs the Windows UI Automation/Credential Manager dependencies. |
| Speech | `providers/tts_system.py`, `core/audio_devices.py` | Existing System.Speech and sounddevice paths are retained; native Windows hardware behavior still needs a Windows run. |
| Persistent screen recording | `core/screen_recording.py` | Still macOS-only; it depends on Screenpipe and LaunchAgents. No Windows recorder is claimed. |
| Apple integrations | `core/intelligence/communications.py`, `actions/macos_integrations.py` | Apple Mail, Shortcuts, and macOS privacy prompts remain macOS-specific. |

The Windows Hello API used here is Microsoft's desktop `IUserConsentVerifierInterop`
interface, which displays the OS-owned verification UI for an active app window.
Microsoft documents this desktop API for Windows build 22000 and later:
[RequestVerificationForWindowAsync](https://learn.microsoft.com/en-us/windows/win32/api/userconsentverifierinterop/nf-userconsentverifierinterop-iuserconsentverifierinterop-requestverificationforwindowasync).
The ordinary UWP `RequestVerificationAsync` call is not used for this desktop app.

## Windows setup

Use CPython 3.11–3.13 and create the environment from the repository root:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe setup.py
```

Launch from the checkout with:

```powershell
.\.venv\Scripts\pythonw.exe main.py
```

The existing Settings action can create a Windows desktop shortcut. Keep the
desktop unlocked while using keyboard, mouse, or UI Automation. Windows may
refuse to activate a background window; Zorvex checks the foreground process
after each activation request.

The trusted owner session defaults to eight hours and is bounded between five
minutes and seven days. Set `ZORVEX_OWNER_SESSION_TTL_SECONDS` in the process
environment to choose a different lifetime. The **Lock session** control
revokes the local session and closes Zorvex immediately. Windows Credential
Manager stores the reusable token; the SQLite database stores only its digest.

## Verification status and remaining work

This checkout is being edited on macOS. Windows API behavior, Windows Hello,
the Windows credential store, app activation limits, audio devices, GPU and
system monitoring, and packaging have **not been verified on a Windows
machine**. The code has platform-mocked tests, but those do not substitute for
the Windows test run required before calling the migration complete.

Other outstanding platform-specific work includes Windows-native persistent
screen recording and retention, Windows notifications and service-level startup
management beyond the existing per-user Run entry, broader system controls and
telemetry, and Windows-specific integration coverage for all existing
providers, plugins, browser flows, and memory continuity. macOS support remains
in place while these items are migrated.

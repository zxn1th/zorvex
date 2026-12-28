# Desktop launch and microphone repair — 10 November 2026

## Verified causes

The repeated desktop crashes in `logs/launch.log` were native PyObjC aborts. The microphone authorization completion handler returned a tuple, but AVFoundation declares a void completion handler. Python exception handling cannot recover from that native abort. The callback now explicitly completes without returning a value.

Live testing after that fix revealed a separate launch packaging failure. The old shell shortcut replaced itself with the framework Python executable. macOS TCC attributed microphone requests to that interpreter and rejected it because its hardened signature lacked `com.apple.security.device.audio-input`. Zorvex therefore had no usable microphone entry in System Settings. This was confirmed in the local TCC unified log, not inferred from a failed device open.

## Changes

- `scripts/macos_launcher.m` and `core/launcher.py` create a signed native app host that remains the responsible parent of the selected virtual-environment Python process. It carries the required microphone entitlement and usage description. No system Python signature or TCC database was modified.
- Shortcut creation stages and verifies the new bundle before replacing the existing app. Legacy launch files are preserved as resources. An unchanged shortcut is left untouched to retain its signing identity and permission consent.
- Installed `--check` verifies the native parent, Mach-O executable, signature and microphone entitlement as well as source files and Python dependencies.
- Microphone permission waiting runs off the asyncio event loop. Pending, denied and granted transitions are checked before capture opens, including device retries. Device enumeration does not start capture while authorization is unavailable.
- The microphone button and HUD report actual connection/permission status. Worker-thread mute requests block capture immediately and queue widget changes onto Qt's thread.
- Input/output diagnostic tests run one at a time and safely finish if their panel is destroyed. Building a shortcut also runs off the UI thread.
- Startup failures are visible with private technical logs. Native crash stacks are enabled. A validated parent watchdog shuts down Python if the native host disappears, including during the modal unlock/loading dialogs.

## Validation

- Full regression run during the repair: **439 passed, 1 skipped, 132 subtests passed**. Additional tests were then added and the affected suites rerun.
- Audio, microphone permission, real Qt controls, provider UI and bootstrap focused run: **65 passed, 19 subtests passed**.
- Final native launcher suite: **14 passed**, covering signatures/entitlements, parent process lifetime and termination, legacy migration, unchanged identity, failed-build preservation and read-only diagnostics.
- Final bootstrap/owner suite: **25 passed**, including a real modal event-loop cancellation check. A separate isolated signed-host integration verified that killing the host closes its offscreen Python child.
- Node bridge checks, five dashboard command tests, Python compilation and `pip check` passed. Changed-file whitespace checks passed with CRLF handling enabled.
- The installed `~/Desktop/Zorvex.app/Contents/MacOS/Zorvex --check` reported runtime and desktop readiness, a real native host, a valid signature and the audio-input entitlement.
- Live acceptance at approximately **11:30 PM IST**: the user unlocked the repaired Desktop launch and approved microphone permission. The app remained open, showed **MIC ACTIVE / LISTENING** with a moving input meter, recognized spoken input and generated a response.

Accessibility and Screen Recording were still reported as missing by the live app. Those capabilities require separate macOS permission decisions; this repair did not grant them. The passing suites and live voice check do not certify every external account or desktop automation workflow.

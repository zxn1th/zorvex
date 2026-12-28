# Continuous screen history — 2026-11-02

Zorvex now has opt-in native controls for a separate, persistent **screen-only** Screenpipe recorder. This is sampled screen history with native OCR, not 30-fps video or a claim of uninterrupted capture while the Mac sleeps. No recorder starts on import, opening the controls, checking status, or invoking the monitoring tool.

To keep temporary local snapshots only during an active work session, use **Share live screen → Share and record** in the native app. It sends live visual context to the current provider and stores changed JPEGs for one or seven days in a separate archive. The continuous Screenpipe service described here has its own enrollment, storage and retention controls. [Live screen input and work sessions](LIVE_SCREEN.md)

At the later live-screen checkpoint review, this continuous recorder was observed **stopped**, with its device grant and login-agent file absent. Activation and recovery results below describe the earlier verified run.

## Operation

Open Zorvex's monitoring controls and select **Continuous screen history**, or run:

```sh
cd /Users/harshit./Documents/Zorvex
.venv/bin/python -m core.screen_recording
```

Review the persistent recording/retention notice, check the opt-in box, and authenticate locally with Touch ID. The recorder saves a device grant. The default policy is seven days of history, a 10-GiB storage ceiling, and shutdown below 2 GiB free disk space. Retention deletes this recorder's old images and indexed text. The ceiling stops recording. Metadata scans run at most once per minute, so the ceiling is approximate.

In **System Settings → Privacy & Security → Screen & System Audio Recording**, allow the bundled Screenpipe recorder using the path shown in the controls. The login agent runs Screenpipe separately from Zorvex's live screen tools. If Screenpipe is listed as enabled and fresh frames still fail, remove the old Screenpipe entry and add the displayed binary again.

**STOP SCREEN RECORDING + DISABLE LOGIN START** revokes the local device grant and removes its login-agent file. The worker checks its grant every two seconds, terminates its child, waits up to ten seconds, and force-kills it if needed. History remains on disk; the stopped recorder does not run retention or serve search. Closing the controls or Zorvex does not stop this explicitly enabled background service. The separate camera/microphone monitoring panel still stops its own sources when closed.

## Architecture and boundaries

- `core/screen_recording.py`: a fixed-purpose supervisor, private encrypted device grant, bounded child restart (three attempts per activation), status heartbeat and native launch-agent installation. It uses the bundled Screenpipe binary, not a replacement capture engine or a paid service.
- `core/screen_recording_ui.py`: visible local opt-in, retention/storage choices, owner authentication, stop and capture status. No enablement API or model-controlled approval flag is exposed.
- `core/monitoring.py` / `actions/monitoring.py`: existing monitoring entry point opens these controls. Existing camera/audio functionality is preserved.
- `actions/macos_integrations.py`: once this archive is provisioned, the existing screen-search action addresses its fixed loopback port 3031. It checks current owner authority before and after the query. Profiles and missing/revoked authority are denied. The previous port-3030 integration remains the fallback only before provisioning; a stopped managed recorder never silently redirects a query to a different archive.
- Launch agent: `~/Library/LaunchAgents/com.zorvex.screen-recording.plist`; separate from any existing Screenpipe service. Starts at graphical login and survives app closure. Moving the project/Python environment requires stopping and reinstalling the service from the controls.
- Private root: `memory/screen_recording` (0700); encrypted grant/key and atomic status files (0600); Screenpipe owns `memory/screen_recording/data`. No external SQLite client accesses its live database/WAL/SHM. Directory accounting reads file metadata only.

The durable **device grant** is intentionally separate from a one-hour Zorvex login. An authenticated owner explicitly authorizes this narrowly fixed recorder to persist after sign-out/session expiry. This does not extend a session, enable tools, or authorize history retrieval. Stop revokes the device grant. Owner credential recovery or stored factor changes invalidate it on the next worker check. Ordinary session logout does not revoke this separate device setting. Authentication/MFA implementation and session-expiry rules are unchanged. The supervisor never stores a bearer token.

## Capture/privacy policy

Screenpipe gets explicit screen-only, low-impact settings: audio/transcription/meeting detection disabled, structured app context off, no persisted keyboard/clipboard/click events, no telemetry, no LAN listening, no cloud-sync flag, 1280-pixel capture width, and a 30-second idle capture floor. Existing saved settings/credentials are isolated by a dedicated data directory; the child inherits a small environment without provider/sync tokens. Password-manager window exclusions and private-browser exclusion are enabled, but **are not a guarantee against visible secrets being recorded**. Multiple attached displays may be captured. No camera is opened by this service.

Screenpipe screenshot/OCR storage is **not encrypted by the Zorvex vault**. Use appropriate macOS account/disk protection; anyone with access to this OS account can read its history. Screenpipe's `--api-auth=true` still exempts localhost according to the bundled CLI: local processes can call its API. This implementation does not claim OS-user isolation, API isolation from other local software, complete PII redaction, or protection against malicious same-user processes. Zorvex's own tool interface remains owner-authorized. Cloud sync is not enabled; an explicitly requested history query may still send returned text to Zorvex's configured conversational model under the existing tool flow.

## Evidence and limits

- Bundled CLI `record --help` / `service install --help` inspected without recording. Native screen control window opened on Cocoa; opt-in unchecked and start button disabled; exited normally. Command: `.venv/bin/python scripts/verify_screen_controls.py`; log `/tmp/zorvex-screen-controls-native.log` (Qt locale warning only).
- Focused tests: `.venv/bin/python -m unittest discover -s tests -p test_screen_recording.py -v`: **13 passed in 18.463 seconds**; `/tmp/zorvex-screen-recording-tests.log`. Includes real encrypted temporary grants/owner DB, current-owner and profile denial, recovery invalidation, failed install rollback, malformed health/stale timestamps, low disk, bounded crashes, and a real harmless child process terminated by Stop. Native service installation and health inputs are controlled in these tests; they are not live capture evidence.
- Complete intermediate regression: `.venv/bin/python -m unittest discover -s tests -q`: **187 passed in 134.493 seconds**, `/tmp/zorvex-screen-recording-regression.log`. Final regression evidence after refinements is recorded in TRANSFORMATION.md.
- Final complete regression: **189 passed in 142.046 seconds**, `/tmp/zorvex-screen-recording-complete-regression.log`. Expanded focused suite: **15 passed in 21.025 seconds**, `/tmp/zorvex-screen-recording-focused-final2.log`. Provider suite: **99 reported passed**, with its two existing unavailable-Piper checks labelled skipped; JavaScript bridge **1 file passed**; dependencies and Python compilation passed. Recording was disabled during automated checks; subsequent authorized live activation is recorded below.

**Live recording and child-process recovery are now verified**, following explicit user activation and local owner sign-in. Evidence: [screen-recording-live.json](evidence/screen-recording-live.json). Fresh frame timestamps advanced from 18:56:14 to 18:58:59 Asia/Kolkata on 2026-11-02. The first observation found nine saved media files (644,356 bytes), with audio status/mode disabled. A graceful termination of only the managed Screenpipe child caused the supervisor to replace its PID and resume fresh capture on attempt two. Final health was healthy, the worker reported recording, and the login agent was loaded/running with RunAtLoad enabled. Controls remain open and recording remains enabled at the user's request. No captured pixels, OCR text, audio or credentials were inspected.

An initial UI-recorder warning concerned unavailable UI-event capture; screen frames were healthy. The final observed aggregate status was healthy after restart. The first activation attempt was blocked by an automatic-approval usage-limit error before execution; the authorized retry succeeded. The earlier restricted permission probe did not describe the successful native login-agent context.

**Reboot/login recovery, day-scale uninterrupted operation, real retention deletion and live OCR search remain unverified.** A process launch or API response alone is not recording proof. `recording` requires a fresh timestamp, healthy frame status and disabled audio; stale heartbeats are reported as not running. Startup/capture failure disables further unattended retries and preserves the failure reason. Native OS permission is never bypassed or automatically granted.

On the Intel MacBook Air with 8 GB RAM, use the low-impact default. No local language model or audio-transcription model is needed. A single live process sample observed 177.2 MiB RSS and 17.4% CPU over one second; this is not a representative long-run benchmark. Thermal, battery and day-scale storage costs remain unmeasured. Capture is available while logged in and awake, not during shutdown/sleep. A suspended process receives a grace period on wake. macOS-only installation is implemented; Windows/Linux service support is not claimed.

Upstream behavior was checked against the bundled help and [Screenpipe source](https://github.com/screenpipe/screenpipe), including `crates/screenpipe-engine/src/cli/mod.rs`, `cli/store_file.rs`, and `routes/health.rs`. Upstream source can be newer than the bundled binary; live compatibility still requires verification.

## Rollback

Stop in the local controls before removing code. The login-agent file is removed; the child is reaped; history and key are retained. No owner-auth database schema migration was introduced. Preserve history according to the user's data policy; do not manually manipulate a running Screenpipe database. Do not downgrade or move the project while its recorder is running.

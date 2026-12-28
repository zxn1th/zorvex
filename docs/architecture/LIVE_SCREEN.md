# Live screen input and work sessions

## Problem and implemented path

The previous `screen_process` tool captured one image and delivered it as a completed user turn. The model's generated instructions explicitly said it could not see continuously. Screenpipe's independently running history recorder did not feed the conversation at all. Successfully recording history therefore did not fix live visual awareness.

`core/live_screen.py` captures from the selected physical display using MSS and JPEG compression (maximum 1280×720, quality 70). Fresh frames go to the current session's `send_realtime_input(video=...)` method at up to one frame per second. Video updates the context for conversation turns. **Share only** sends live frames. **Share and record** also saves changed frames locally through `core/live_work_archive.py`, using the same capture for both paths.

The loop is capture/provider-adapter based. The current implemented production adapter is Gemini Live. Pipeline engines are disabled unless they explicitly provide `live_video=True` and the compatible video-input contract; ordinary image support does not imply streaming support. No silent provider fallback is introduced here. Google's [Live API documentation](https://ai.google.dev/gemini-api/docs/live-api/capabilities) specifies a maximum of 1 FPS, so this is continuously refreshed vision, not full-motion 30-FPS viewing or proof every brief change was observed.

`main.py` binds each loop to the immutable owner authority and the exact provider connection. The model gets a `live_screen` tool with **status / controls / stop**. The status includes counts for sent and saved frames and the age of the latest send. The model checks sharing status and freshness before describing the live screen and treats its content as untrusted observations.

## Permission and lifecycle boundaries

- The authenticated owner explicitly enables sharing in the native UI. The selected display's pixels, including potentially private information, go to the configured provider and use its existing quota. A local recording grant does not authorize cloud live sharing. Authentication/MFA code and credentials are unchanged.
- Missing, expired, revoked or profile authority cannot start this owner desktop stream. Authority is rechecked before/after capture and delivery and watched during in-flight work. Native Screen Recording permission must be a real boolean true; malformed/unavailable/denied probes fail closed.
- Stop cancels pending capture/delivery awaits and rejects late results. A native capture thread may finish locally after cancellation, but its pixels are discarded and another capture cannot start until it finishes. There is no unbounded frame queue, background replay, overlapping capture or automatic retry on send failure.
- Each operation has a five-second deadline. Frames are size bounded to 1 MiB and cadence is bounded to at most 1 FPS. Frame transport success is reported as sent, not independently understood or task-complete.
- Disconnection, owner authorization loss, screen permission loss or assistant sleep stops sharing and recording. **Share and record** also ends the session after two minutes without macOS hardware input. Zorvex reads elapsed activity time from macOS. Restarting, reconnecting or switching displays requires a new local session.
- Stopping cannot retract frames already delivered to a provider or erase resumed conversation context. This feature does not enable computer-control actions or bypass approvals. Screen history continues under its separate explicitly enabled device policy.

## Use and deployment

In the native Zorvex app, sign in and wait for a provider that supports continuous visual input. Open **Show panels** and click **Share live screen**. Choose the display, then choose **Share only** or **Share and record**. For recording, choose one day or seven days of retention. Seven days is the default. Ask Zorvex about the work on the shared display. Click **Stop sharing** or **End work session** to close the stream. When the side panels are hidden, the same stop control appears in the top-right corner.

Open **Setup → Work recordings** to view the saved JPEGs in Finder. The archive uses `memory/live_work/` with owner-only filesystem permissions. Retention removes expired frames at app startup, daily while Zorvex is running and during active archive maintenance. The rolling 512 MiB limit can remove older frames earlier. The selected display may contain private information. Local JPEGs remain readable by users and processes with access to the owning macOS account. The separate continuous Screenpipe recorder has its own controls and retention policy. [Continuous screen history](SCREEN_RECORDING.md)

## Verification

`.venv/bin/python -m pytest -q tests/test_live_screen.py tests/test_live_work_archive.py` exercises the capture lifecycle and archive with synthetic frames, including scoped expiry, cancellation and storage limits.

## Original live-stream verification — 2026-11-02

- `.venv/bin/python -m unittest discover -s tests -q`: final complete run **204 tests passed in 193.420 seconds**, exit 0. This supersedes the intermediate 203-test run and includes all 15 screen-stream tests.
- `.venv/bin/python -m unittest discover -s tests -p test_live_screen.py -q`: **15 passed in 17.568 seconds**. Exercises genuine temporary owner/profile/session databases and the real controller with controlled captures/provider sinks. Covers multiple changing frames, pacing, unsupported providers, profile denial, expired/revoked sessions, stopped/late capture, permission loss, invalid frames, provider failure, sleep, reconnect consent and SDK video routing. The actual native tool dispatcher is also exercised: status/controls/stop work, model-requested start cannot enable sharing, and revoked authority is denied. These tests are not live model or native-capture evidence.
- `.venv/bin/python scripts/verify_native_runtime.py`: actual Cocoa controls present, sharing off and disabled before connection; native window/event loop exited normally. Screen Recording available in this native process; Accessibility unavailable. No microphone/model/capture started by that UI check. Log: `/tmp/zorvex-live-screen-native.log`.
- `.venv/bin/python -m providers._tests`: **99 reported passed, 0 failed**; two existing unavailable-Piper checks are internally labelled skipped. No live Piper verification is claimed. `node --test tests/test_editor_bridge.js`: **1 test file passed**, no failures/skips. `.venv/bin/python -m pip check`: no broken requirements. Python compilation passed; exact commands are in TRANSFORMATION.md.
- `.venv/bin/python scripts/verify_live_screen.py`: **actual native capture → live provider verification passed**, exit 0, following explicit user authorization and local owner login. In the same Gemini connection, the configured `models/gemini-3.1-flash-live-preview` read **ORANGE RIVER 603** at frame count 3, then **BLUE HARBOR 845** at frame count 9. Both matched exactly. The expected phrases were rendered on the real full-screen display and never supplied in text prompts. Production MSS capture and realtime-video adapters were used. No microphone, private memory or tools were opened by the harness. Stop prevented further frames; revoking the test session stopped sharing. Persisted evidence: [live-screen-provider.json](evidence/live-screen-provider.json).
- The updated actual application was then launched with `.venv/bin/python main.py`. After local sign-in and explicit display-sharing approval, the user confirmed: **“Yes, the frame count is increasing.”** This establishes continuous transport in the application; the separate changing-phrase check establishes model recognition of two actual screen states. It does not certify arbitrary task completion or every fleeting screen change.

The test commands and results above were observed during this checkpoint. Their original `/tmp/zorvex-live-screen-*.log` files were temporary and were no longer available at final documentation review; the live-provider JSON evidence is retained in the repository.

## Remaining limits

No streaming certification for other providers, profile-shared desktops, mobile/browser UI, arbitrary autonomous visual monitoring, per-window redaction, long-duration video sessions, or full-motion understanding. The model can reason from incoming frames when a conversational turn triggers reasoning; simply sending video is not a guarantee of continuous autonomous narration or action. Live viewing is off by default even when the local archive recorder is active.

At final review, the independent screen-history recorder's status was **stopped**, with no device grant or login-agent file present. This checkpoint did not disable or re-enable it. Live viewing works independently; the earlier successful recording/recovery test remains historical evidence, not a claim that history recording is currently active.

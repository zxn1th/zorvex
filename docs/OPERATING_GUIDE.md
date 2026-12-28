# Zorvex operating guide

## Start and check the assistant

On macOS with Python 3.11–3.13, run these commands from the project folder:

```bash
python3 -m venv .venv
source .venv/bin/activate
python setup.py
python scripts/doctor.py
python main.py
```

Unlock Zenith's workspace with Touch ID. Configure a fingerprint in macOS
**System Settings → Touch ID & Password**. Use **Guest chat** for general
conversation, and **Setup → Owner photo** to manage the profile picture. Choose
**Remote Control** to approve a one-use dashboard link with Touch ID. Configure
Gemini Live or the speech recognition, language model and voice slots in
**Engine & Providers**. Grant microphone access for voice, Accessibility for
desktop input, and Screen Recording for visual tools in macOS Privacy & Security.
`doctor.py --json` checks installation and configuration without starting the UI,
reading credentials from Keychain, connecting to providers, or recording anything.
It checks distribution presence, not dependency version bounds or live readiness.

## Personal channels

After owner sign-in and engine setup, Zorvex offers **Personal channels**. Reopen it from **Setup → Personal channels** to change a number, address or sending account. Save each tab separately. Select **Check access** to check its current settings. **Disconnect** removes that channel’s Keychain entry.

| Channel | Draft destination | Direct sending |
| --- | --- | --- |
| WhatsApp | Your number with its international country code | Add the WhatsApp Business sender’s phone number ID and Meta access token. Free-form messages require an open customer service window. [Meta setup](https://developers.facebook.com/documentation/business-messaging/whatsapp/overview/) |
| Telegram | Your @username or international phone | Enter your BotFather token, send the displayed pairing command in your private chat with the bot, then choose **Find my private chat** and **Save**. You can also enter the private chat ID directly. [Telegram bot setup](https://core.telegram.org/bots/tutorial) |
| Gmail | Your delivery email | Enter a Gmail or Workspace sending account and its Google app password. The delivery address can differ from the sender. App password availability depends on the account’s security settings. [Google app password setup](https://support.google.com/accounts/answer/185833) |

Say “Send me the research summary on Telegram” or “Email me today’s plan using Gmail.” Direct sends show the destination and full text for review. A provider receipt confirms submission. Delivery to a device or inbox remains unverified. Drafts open in the chosen service for you to review and send.

To hear incoming messages, enable reply reading in the Telegram or Gmail tab and say “Read my latest Telegram reply” or “Read my latest Gmail reply.” Telegram reads one snapshot of pending bot updates for your saved private chat. Telegram keeps these for up to 24 hours and supplies at most 100 per request. An active webhook or another consumer can make replies unavailable. Gmail checks the sending account’s inbox over read-only IMAP for a reply from the saved delivery address and reads a bounded text preview. For WhatsApp, choose **Open saved chat in WhatsApp** to review the conversation with the destination number in the account on this device. You can paste a reply in the assistant’s text field. Automatic WhatsApp reply ingestion requires a reachable HTTPS webhook for the business account. [WhatsApp chat links](https://faq.whatsapp.com/5913398998672934) · [Meta webhooks](https://developers.facebook.com/docs/graph-api/webhooks/getting-started/) · [Telegram bot updates](https://core.telegram.org/bots/api#getupdates) · [Gmail IMAP](https://developers.google.com/workspace/gmail/imap/imap-smtp)

## Autonomous work

Ask for a concrete outcome, for example: “Plan and carry out a review of my
registered project; run its tests and report the results.” `task_assistant`
creates a durable plan using available tools. Its task ID lets you request
status, resume a pending review, or cancel. Consequential steps show the exact
tool and inputs in the HUD for owner approval. Read-only steps can proceed
without that review when their adapter permits it. Failed, unverified or
unsupported steps stop the plan. `steps_verified` means the adapters verified
their individual steps; it does not certify the entire goal.

Coding and file tools, voice and desktop control, research and memory, reminders,
projects and the dashboard share the same owner session. Availability still
depends on installed apps, selected providers and macOS permissions. Third-party
Python plugins are blocked until isolated execution is implemented. The app
does not silently retry uncertain external effects after a restart.

## Identity and company
Zenith is the owner and creator. Company reference is in `docs/company.md` and is loaded into the conversation prompt. The AURVYN roadmap is a proposal, not a list of shipped features.

## Working capabilities
- `search_history`: durable command, transcript and tool-event lookup; paginate with `before_id`.
- `life_log`: explicitly reported meals, sleep and activities; never inferred from inactivity.
- `projects`: persistent plans, workspace locations, revisions and status.
- Ask “Use Kilo Code to implement this feature in my project and run its tests” or name OpenCode. Supply the folder and acceptance criteria. The desktop review shows the free model, task, directory and verification command before the agent can read or edit project files. `developer_workspace` records the job ID and runs the reviewed verification command in a separate process. `checks_passed` means that command exited successfully. OpenCode chooses an anonymous, zero-priced tool model from Kilo Gateway when available. You can also name a free OpenCode Zen model. If a hosted model is busy, inspect the last job before requesting a retry. For a local run, start Ollama with enough context for the OpenCode prompt and name an installed tool-capable model, such as `ollama/qwen3.5:4b`.
- For a host command, ask “Run this in my owner terminal” and specify the working directory and arguments. Review the exact command on the desktop to run it with your local account privileges. Regular background commands use the project sandbox. Use the job ID to inspect output or cancel execution. Command logs live under `memory/command-logs/`. After restarting Zorvex, inspect interrupted jobs before retrying.
- `repo_integrations`: optional OpenSpec, REA, CLI-Anything, and Project NOMAD adapters. See [REPO_INTEGRATIONS.md](REPO_INTEGRATIONS.md) for setup, runtime requirements, and limitations. CLI output and API responses are untrusted data.
- `app_automation` discovers installed apps, opens WhatsApp, Telegram, Discord and Slack in their desktop or web clients, prepares drafts for email, WhatsApp and Telegram, and runs or schedules existing Apple Shortcuts. Native controls use `desktop_accessibility`. Browser tabs use `browser_control`. [App automation guide](APP_AUTOMATION.md)
- `modeling`: validated primitive JSON for Blender and restricted OpenSCAD builds. Arbitrary Blender Python is refused. Build outputs and diagnostic logs are preserved; file creation is not geometric or manufacturing certification.
- `document_editor`: exact edits to supported UTF-8 text files, version checks and backups.
- `office_documents`: Word replacements within one formatting run; PDF reading and page extraction. Original files remain unchanged. Arbitrary PDF text editing is not implemented.
- `reminder`: create (default), list, cancel. New reminders return IDs. Older reminders created before the registry are not listed. Cancellation uses a marker checked before notification; OS scheduler entries can remain registered. Status `finished_or_removed` does not prove a notification was seen.
- `monitoring_controls`: visible start/stop panel. Camera snapshots every 30 seconds, continuous microphone audio, and system CPU/memory samples. One-hour default; optional continuous mode. Five-minute audio segments; stops below 1 GiB free disk. Closing the panel requests stop. Recording does not automatically resume after app exit or computer restart.

## Privacy and accuracy limits
New event payloads and new recordings are encrypted using authenticated Fernet encryption and an owner-readable local key in `memory/.vault.key`. Event timestamps/types, project/reminder tables, job logs, existing recordings, long-term JSON memory and API configuration remain plaintext. The key must be included in backups and kept private; this is not protection against someone with access to both data and key. `history_controls` can migrate legacy event payloads or explicitly export decrypted history/recordings. Old backups may still contain plaintext. The app can send conversation and tool content to the selected model provider. Full-device permissions remain controlled by the OS. Spoken transcription can be wrong; recording and storage failures remain possible. There is no guarantee of perfect recall, observed meals, verified sleep, or uninterrupted monitoring while a computer sleeps. System activity currently means CPU/memory metrics, not foreground application or attention tracking.

## Verification
Install development dependencies with `python -m pip install -r requirements-dev.txt`.
Run `python -m pytest -q` for all application tests, including pytest functions.
Run `node tests/test_editor_bridge.js` for the VS Code bridge.
Run `python -B -m providers._tests` for provider regression checks (requires loopback networking).
Live camera/microphone recording, overnight operation, all OS reminder schedulers, arbitrary documents, and end-to-end desktop conversation still require acceptance testing on the target machine.

## Interrupting spoken replies
Desktop microphone speech can interrupt playback after sustained non-echo evidence
(about 320 ms in normal conditions, longer in difficult acoustics, following initial
echo calibration). The first detected speech blocks are retained for transcription.
Muted, sleeping and unheld push-to-talk gates remain respected. Holding push-to-talk
interrupts immediately; Escape remains available. Playback writes are limited to
approximately 50 ms and buffered output is aborted when interruption is processed.
Phone microphone interruption is not covered by the desktop detector.
Synthetic echo and local-engine cancellation tests pass; real-room false-positive
and missed-interruption rates have not been measured.

The optional acknowledgment tolerance lets a warm local whisper.cpp recognizer in
the custom pipeline classify a brief overlap such as “mm-hm” while Zorvex speaks.
It is off by default and can add up to 200 ms of hold time after the usual onset
threshold. Use Escape or push-to-talk for immediate interruption.
[Voice settings, measurements and Mac acceptance](architecture/VOICE_HUMAN_GRADE.md)

## Free Voice

Open **Setup → Cloud API Keys**, enter an OpenRouter key and select **Use Free Voice**.
Whisper.cpp transcribes microphone audio on your Mac and the system voice speaks
the answer. The first use downloads the multilingual Whisper model if needed.
OpenRouter receives the conversation text and any images you choose to share.
Spoken conversation starts with Nemotron 3.5 Lightning and background reasoning
starts with Nemotron 3 Ultra. Images start with Gemma 4 31B. The free router
can supply a compatible alternative. Every fallback carries a zero input/output price limit.
Provider capacity and account quotas can still interrupt a turn.
[OpenRouter free router](https://openrouter.ai/openrouter/free)

To change transcription accuracy or choose a different voice, open **Engine &
Providers → My Own Setup** and edit the hearing or speaking settings.

In the whisper.cpp hearing settings, **More → Recognize during pauses** starts
an optional local preview. It defaults off. Zorvex reuses preview text only when
its audio matches the final turn byte for byte. The existing batch decoder
handles other turns. Adaptive endpointing and spoken-text formatting are also
available as opt-in settings. [Voice settings and fixture results](architecture/VOICE_HUMAN_GRADE.md#settings)

Whisper.cpp detects the transcription language by default. In **Hearing → More**,
set **Transcription language** to `hi` for mainly Hindi sessions or leave it on
`auto` for Hindi and English. On macOS, System Voice uses an installed Hindi
voice for Hindi replies and expands amounts and clock times for speech. The
conversation transcript keeps the original text.

## Automatic Cloud and conversation history

Unlock Zorvex and open **Cloud API Keys** from Settings. The setup prompt also
appears the first time you launch this version. Enter your NVIDIA and OpenRouter
keys and, if you use Gemini, the Gemini key and a distinct backup key. Choose
**Save & use Automatic Cloud** to switch the conversation engine. **Save keys**
keeps the engine selected in **Engine & Providers**. Blank fields keep their
saved values. Keys use macOS Keychain when available.

Automatic Cloud starts with NVIDIA on new setups, then tries OpenRouter and the
configured Gemini credentials. **Engine & Providers** allows you to set the
preferred service and model. OpenRouter defaults to its free router. NVIDIA
defaults to Nemotron 3.5 Lightning. Failover preserves the current turn and sends
it only to a provider that supports its inputs. If a stream breaks after output
has started, Zorvex stops that reply instead of replaying the turn automatically.
[NVIDIA model](https://build.nvidia.com/nvidia/nemotron-3.5-lightning-30b-a3b/build)
[OpenRouter free router](https://openrouter.ai/openrouter/free)

In Automatic Cloud, Gemini transcribes the microphone and your Mac speaks the
reply. A configured local Whisper installation can also transcribe. If neither
is available, use the text field. For native Gemini voices, select Gemini Live
or Gemini 4 Hydrogen. Gemini Live can switch to the backup credential when the
primary is refused or reaches its limit.

The owner conversation continues across voice and text, provider changes and
restarts. Zorvex restores recent context from its encrypted history. For something
older, ask it to look up a person, project, date or exact phrase.

Ask for **deep research** and give the question you want investigated. Zorvex
runs several searches and attempts to read passages from up to three public
pages. The brief links each finding to its sources and labels page passages
and search excerpts. For prompt writing, name the target agent, what it will
receive and how you will judge its output. Ask for a **practice quiz** on a
topic to open a graded quiz in the desktop app and discuss the results in the
same conversation.

## Precise desktop control (macOS)

`desktop_accessibility` is automatically discovered at startup. It adds ten
operations: `status`, `apps`, `focus`, `inspect`, `read`, `press`, `set_value`,
`wait_for`, `raise_window`, and `minimize_window` (use `minimized=false` to restore).
The implementation uses [Apple's Accessibility API](https://developer.apple.com/documentation/applicationservices/axuielement_h).

Open **Zorvex.app** in Finder and choose **macOS access**. Under **System
Settings → Privacy & Security**, allow the displayed app under **Accessibility**
and **Screen & System Audio Recording**, then quit and reopen Zorvex. If Zorvex
shows missing access while a switch is already on in System Settings, remove
the old Zorvex entry with **–** and use **+** to select the current app. A rebuilt
locally signed launcher can require fresh approval.

The **Refresh status** button and the `desktop_accessibility status` operation
check current permissions without capturing the screen or prompting for access.
To set up Apple Music or texting, select **Request access** next to **Music
automation** or **Messages automation**. Zorvex opens the selected app for the
macOS consent prompt. If you previously denied a request, use **Open settings**
to review it under **Privacy & Security → Automation**.

The assistant should list running apps, focus the correct PID, inspect controls,
and use an observed element ID. Native text edits support Unicode and verify
readback. Window operations verify the resulting state. Presses consume their
snapshot and return unverified until a fresh inspection confirms the intended
outcome; they are never automatically replayed after a timeout. Handles expire
after 90 seconds. Stale controls, changed foreground windows, disabled controls,
and secure text fields are rejected. A wait uses an exact accessible label and
optional role, not a guessed delay followed by a blind click.

Fallback mouse targeting converts screenshot pixels to logical display points
on Retina screens and rejects out-of-range coordinates. On macOS, pass an
observed `expected_pid` to guard keyboard/mouse input against focus changes.
The visual fallback supports the primary display only. Some apps expose little
or no accessibility information: the assistant must use a fresh screenshot or
explain the limitation. No tool can guarantee arbitrary third-party app behavior.
Raw input dispatch is not reported as a verified task result. Missing personal
information produces a missing-data response, never invented form values.

Regression coverage includes Retina scaling, permissions, stale handles, focus
changes, Unicode readback, secure controls, single-dispatch presses, native
window state and missing personal data. Live control still requires validation
from a desktop process with the macOS permissions enabled.

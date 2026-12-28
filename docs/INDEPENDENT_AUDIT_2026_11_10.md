# ZORVEX independent audit and assistant improvements

Date: 10 November 2026 (India). Audited the existing working checkout; its substantial pre-existing edits and staged removals were preserved. No commits, resets, history rewrites, credential rotation, or deployment were performed.

## Result and scope

ZORVEX now has a warmer conversational baseline, applies saved name/tone corrections during the active conversation, carries completed local conversation across compatible reconnects, and better coordinates listening, tools and unsolicited speech. Confirmed failures in speech recognition, provider settings, memory, monitoring, native tool approvals and companion commands were repaired.

This was an independent source, static-analysis and regression audit across the Python desktop/runtime/action/provider/storage/dashboard surfaces and the JavaScript companion/editor integration. It is not a claim that every possible defect or live integration has been exhausted.

| Surface | Evidence obtained |
| --- | --- |
| Conversation and orchestration | Traced persona construction, runtime context updates, typed/remote commands, tool dispatch, summaries and reconnects; exercised actual methods without launching accounts or devices. |
| Voice | Tested synthetic PCM, VAD, recognition ordering, interruption, wake-worker lifecycle, provider failure and shutdown using offline fakes. |
| Tools and workflows | Exercised registry/runtime/security suites, 38-tool discovery, harmless document dispatch and a create/read/copy workflow with byte verification. |
| Memory and storage | Tested concurrent updates, malformed writes, damaged stores, prompt budgets, recall, forgetting and stale summary races with temporary files. |
| Desktop/settings UI | Tested provider worker/signals and actual headless Qt overlay responsiveness with isolated settings; checked the actual local startup readiness gate without a Gemini key. |
| Companion and editor | Tested authentication/profile boundaries, malformed HTTP/WebSocket data, command backlogs/delivery, disconnects and VS Code bridge behavior. |
| Repository-wide checks | Python compilation and Pyflakes scan of runtime modules; JavaScript tests; dependency consistency and read-only installation checks. |

## Confirmed findings repaired

### Conversation, identity and continuity

- **Fast conversation was mistaken for a crisis.** Any follow-up within ten seconds selected tactical mode and restrictive response rules. Follow-ups now stay in normal conversation, and a completed consequential action does not keep later chat stuck in guard mode.
- **Overlapping instructions forced formal speech.** Removed high-brow/service-desk diction and rigid response-length requirements. The shared persona now supports friendly, casual, concise, detailed and explicitly requested formal styles. The user's current language and natural code-switching guide replies.
- **Saved preferences were stale.** Successful memory writes now refresh the authorized memory snapshot and active model instruction. A refresh failure does not falsely report that a successful disk write failed. Preferred names also reach wake lines; configured display names are a validated fallback.
- **Typed and remote turns were missing from continuity.** They now count as user activity and enter the bounded conversation log after delivery. Desktop send failures are visible rather than disappearing silently.
- **Local reconnects lost the whole conversation.** The pipeline can snapshot/restore bounded completed text exchanges in RAM. The host only restores them for matching provider settings and the same authenticated session. Images, system instructions, tool calls/results and unanswered action tails are excluded; restoration executes nothing. Explicit fresh-context/provider/memory changes clear continuity.
- **Tool-result prompt injection had a contradictory instruction.** Removed the instruction to obey directives inside tool-result text; tool data remains untrusted.

### Voice and autonomous speech

- **Slow STT was cancelled by the microphone-send timeout.** Automatic recognition now runs in a managed, ordered background worker. Incoming audio can continue while recognition works; overload has a bounded backlog and visible fallback.
- **Long speech calibrated itself into noise.** VAD no longer learns sustained speech as ambient silence and cuts it off prematurely.
- **Recognition and wake workers outlived their sessions.** Shutdown joins recognition coroutines, restarted wake detectors isolate old workers, and wake detections are debounced. Silent Whisper warmup no longer pins the conversation language.
- **Partially spoken provider failures erased context.** The pipeline retains the words actually spoken and its failure explanation.
- **Check-ins could interrupt mute, tools or recognition.** System alerts, topic alerts and proactive check-ins now share owner/activity gates. The pipeline exposes a public busy state covering recognition, generation and pending tools. Check-ins recheck activity after loading context, use bounded familiar context, permit silence, and consume cooldown only after successful submission.
- **Tool errors generated a second artificial user turn.** Removed duplicate error-speech injection; the failed tool response carries the result once.

### Memory correctness and privacy

- **Model-authored facts could corrupt reserved storage.** Invalid categories, whole-category replacements, blank keys and malformed fact values are rejected before replacing existing bytes. Failed saves return failures instead of a silent success.
- **Damaged memory looked like forgotten facts.** Recall now reports a storage error rather than telling the model nothing is remembered.
- **Snake-case recall failed.** Query normalization now matches stored keys such as `favorite_food` against their displayed form.
- **Identity escaped the prompt budget.** Prioritized identity facts now share the bounded core budget; overflow stays on disk and is indexed for recall.
- **Pipeline summaries leaked to Gemini.** Pipeline conversations use a local extractive request summary. Cloud summary permission is tied to the actual session route before awaits; owner/revision checks are repeated before submission. Failed persistence retains eligible context for retry.
- **Forgetting did not affect the running conversation.** Deletion now refreshes the host through a UI callback, drops resumption/history state and starts fresh context. Derived saved summaries and stale in-flight summary writes are invalidated under the memory lock. Transcript/history records and previously delivered provider copies are separate; deleting a saved fact does not erase those records.
- **Memory UI made a false privacy promise.** It now explains that relevant saved facts are supplied to the selected conversation provider.

### Tools, monitoring and companion reliability

- **REA capabilities crashed when Node was installed.** Fixed dictionary/object confusion in the normalized subprocess result.
- **Shortcuts trusted model-authored confirmation.** Running or scheduling a native Shortcut now requires the existing owner HUD review, uses frozen reviewed inputs, and rechecks revocation/cancellation. Read-only inventory remains immediate.
- **Topic monitoring bypassed storage protection.** Monitor updates now merge through the memory lock and atomic writer. Concurrent facts are preserved; corrupt stores are not replaced; removed subscriptions are not resurrected by slow checks. Unicode collisions, ambiguous/blank removals and failed checks consuming the day were also repaired.
- **Malformed/unbounded companion commands caused failures.** Request bodies and commands are validated, pending commands are bounded, and malformed WebSocket messages do not kill a usable connection.
- **Companion sends discarded text on failure.** HTTP acceptance is awaited; rejected/failed text stays editable, actionable errors appear, and repeated Enter cannot duplicate pending sends. WebSocket cleanup also handles normal disconnects correctly.

### Provider/settings interface

- **Provider TEST/LIST froze Qt.** Network/probe/list work now runs in workers and reports through queued signals. Stale probe results are ignored.
- **Install/prepare completion never reached the UI.** Replaced worker-thread timer callbacks with Qt signals.
- **Editing an existing provider kept old runtime settings.** Apply now detects selected-provider model/endpoint/credential/voice changes as well as provider IDs and reconnects.
- **Local startup required a Gemini key.** A configured pipeline can reach startup without a Gemini key; runtime validation still checks whether its selected provider can actually run.
- **Error dialogs could crash.** Added the missing QMessageBox import. An unused legacy Linux firewall helper's undefined port references were also corrected.

## Validation

Final verification ran against the completed code changes:

| Check | Result |
| --- | --- |
| `.venv/bin/python -m pytest -q --durations=10` | **403 passed; 132 subtests passed; 1 skipped**, in 251.55 seconds. |
| Skipped case | Case-collision file lookup test requires a case-sensitive filesystem; this Mac's filesystem is case-insensitive. |
| `node --test tests/test_dashboard_commands.js` | **5 passed**, including rejection, network failure, concurrent edits and duplicate-submit prevention. |
| `node tests/test_editor_bridge.js` | Passed execution/output/exit-code, duplicate delivery, token/trust, timeout and cancellation checks. |
| Python compilation | Passed across actions, core, dashboard, memory, providers, scripts, tests and entry points. |
| Runtime Pyflakes scan | Zero undefined names or references before assignment; existing unused/style diagnostics remain. |
| Whitespace verification | `git -c core.whitespace=cr-at-eol diff --check` passed. |

The Python suite emitted one dependency deprecation warning for FastAPI/Starlette's current httpx test client. It did not fail a test. New coverage lives in `tests/test_assistant_continuity_runtime.py`, `tests/test_persona_continuity.py`, `tests/test_provider_ui_regressions.py`, `tests/test_voice_autonomy_regressions.py`, `tests/test_tool_audit_regressions.py` and `tests/test_dashboard_commands.js`.

Additional independent checks already completed:

- Offline provider self-test: 99 passed, 0 failed.
- Actual headless Qt smoke: queued probe completion reached its label while GUI timers continued firing; the actual local startup readiness gate accepted isolated pipeline settings without a Gemini key or network/device access. The full application startup/login flow was not launched in this smoke check.
- Harmless real registry dispatch and document workflow: passed.
- `python scripts/doctor.py --json`: installation checks ready; Python version warning below.
- `python -m pip check`: no broken requirements.
- Runtime Pyflakes scan: no undefined names or references before assignment after repairs. Existing unused-import/local/style diagnostics were not treated as correctness failures.

## Remaining verified limits

1. **A nonempty credential is still present in committed HEAD, and 340 capture artifacts remain in that commit.** Their working-tree removals/ignore rules were already staged before this audit. Those changes do not revoke the credential or remove earlier Git objects. Verify that the committed credential has been revoked or rotated; rotate it at its provider if it has not. Then review a deliberate history-cleanup/migration plan. No secret value was printed or copied into this report; no destructive history rewrite was attempted.
2. **Accessibility permission is disabled for the inspected launch context.** Screen Recording is granted. Native input/focus workflows need Accessibility enabled for the app launching ZORVEX before live certification.
3. **The virtual environment uses Python 3.14.** The project's documented tested desktop range remains 3.11–3.13. Offline checks pass here; this audit does not establish every native package's support on 3.14.
4. **The shipped wake fallback is “Hey Jarvis.”** “Hey Zorvex” requires the custom wake model already supported by the loader. This audit did not train or fabricate one.
5. **Hardware/hosted services were not live-certified.** Microphone/speaker quality, real Gemini/hosted streaming, phones over LAN/TLS, messaging, Shortcuts, Blender, browser/native interaction and external accounts still require controlled live acceptance. No live messages, arbitrary Shortcuts, purchases, credential rotations or other external mutations were performed.
6. **Local continuity is intentionally bounded.** Compatible pipeline reconnects restore completed text exchanges; unfinished actions, images and tool internals are not replayed. Provider or explicit clean-context changes start fresh.
7. **Proactivity remains model-dependent.** The assistant may give a useful short check-in after the existing 15-minute idle threshold/20-minute cooldown, or remain silent. It does not prove the user is present, invent observations or bypass action approvals. No model was used to judge the subjective friendliness of real audio in this run.
8. **Dependency checks were installation/consistency checks.** A vulnerability-database scan and service-side credential validity check were not performed.

## Practical live acceptance

Restart the app to load the changed code, then check:

1. Say or type “Call me Harshit and keep it casual.” Follow with a quick question and a quick follow-up. The conversation should stay friendly rather than switch to tactical brevity; the saved name/style should affect the active session.
2. Interrupt a spoken reply, then give a longer sentence with a pause. Confirm first words are preserved and the assistant stops speaking promptly. Verify with the selected microphone/speaker and headphones as appropriate.
3. In pipeline mode, change the microphone, reconnect, and ask about the previous completed exchange. Change provider endpoint/model and confirm it starts fresh. No summary request should appear at Gemini for pipeline conversation.
4. Test provider settings while interacting with the window. The interface should remain responsive and the applied model/voice should take effect.
5. While muted, holding push-to-talk or running a tool, allow the idle check to run and confirm it does not interrupt. Later idle check-ins should have a concrete reason and remain brief.
6. Forget a saved fact through Memory. Confirm the active conversation restarts, the fact disappears from the saved-memory panel, and it is not reintroduced through a stale session summary. Separately manage any transcript/history/provider records you want removed.
7. Run a harmless Shortcut only after reviewing its exact inputs in the owner HUD. Test a companion command with an interrupted connection and confirm unsent text is retained.

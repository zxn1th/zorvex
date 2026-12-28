# Zorvex voice enhancements and Mac acceptance

This run extends the desktop voice paths with optional turn-taking, local recognition overlap, interruption tolerance, follow-up listening, spoken formatting, acoustic delivery hints, event prompts, and topic-aware recall. The measurements below come from deterministic fixtures. Every hardware trial is pending owner run.

## Settings

The Boolean options default to `false`. The table names their existing config-manager setters. Use the setters through the checkout’s Python environment when changing these options, and restart Zorvex for a consistent comparison. For example, `.venv/bin/python -c 'from memory.config_manager import save_pipeline_adaptive_endpointing; save_pipeline_adaptive_endpointing(True)'` opts into adaptive endpointing. Pass `False` to restore the default. Change one option at a time for the hardware trials.

| Setting | Default | Scope and effect |
| --- | --- | --- |
| `pipeline_adaptive_endpointing` | Off | `save_pipeline_adaptive_endpointing`. Custom pipeline automatic mic turns can extend a flat speech ending or shorten a tapered ending. When rolling text is available, English, Hindi, and Hinglish endings can also adjust the silence budget. |
| `pipeline_neural_vad` | Off | `save_pipeline_neural_vad`. Custom pipeline automatic mic turns can use the Silero model already distributed with openWakeWord and locally installed ONNX Runtime. Absent or failed inference returns to energy detection. |
| whisper.cpp `rolling_recognition` | Off | **Engine & Providers → My Own Setup → Hearing → More → Recognize during pauses**. The warm decoder can preview a short turn during silence. Only identical final PCM permits reuse. |
| `interruption_tolerance_enabled` | Off | `save_interruption_tolerance_enabled`. Desktop automatic mic turns in the custom pipeline can hold a short overlap for a warm local whisper.cpp decoder. Sustained speech, ambiguity, error, or timeout releases retained onset audio. |
| `follow_up_listening_enabled` | Off | `save_follow_up_listening_enabled`. In wake mode, completed audible output can extend the awake state long enough for a follow-up without the wake phrase. |
| `follow_up_listening_seconds` | 12 seconds when enabled | `save_follow_up_listening_seconds`. Clamped to 3–30 seconds. The ordinary wake idle limit is 120 seconds and the sleep watcher checks every 5 seconds. |
| `spoken_text_normalization_enabled` | Off | `save_spoken_text_normalization_enabled`. Pipeline-backed custom, cloud and Hydrogen modes expand explicit spoken formats at TTS. The reply text and transcript retain the source formatting. |
| `local_acoustic_hints_enabled` | Off | `save_local_acoustic_hints_enabled`. Custom desktop pipeline, verified owner only. A brief, in-memory estimate changes the local opening phrase length. |
| `event_proactivity_enabled` | Off | `save_event_proactivity_enabled`. Route opted-in events through the owner activity gate and the shared cooldown. |
| `topic_memory_recall_enabled` | Off | `save_topic_memory_recall_enabled`. Enable improved owner recall ranking. The desktop custom pipeline can reorder a bounded memory block for the current recognized or typed request. |

The optional Silero adapter uses one inference thread and the roughly 1.72 MB asset in openWakeWord. The asset is shipped with the Apache-2.0 project, and ONNX Runtime publishes macOS arm64 wheels. This run reused that optional installation and verified fallback with fakes. [openWakeWord assets](https://github.com/dscripka/openWakeWord/releases/expanded_assets/v0.5.1) · [VAD source](https://github.com/dscripka/openWakeWord/blob/v0.6.0/openwakeword/vad.py) · [ONNX Runtime wheels](https://pypi.org/project/onnxruntime/#files)

## Synthetic measurements

The voice harness drives the real pipeline with a sample clock and fake recognition, model, and speech providers. The supplied fixtures contain tones and scripted intent. First PCM is the first nonempty pipeline audio event. Playback interruption uses the existing speaker-buffer callback on a simulated DAC schedule. These figures describe the fixture runs.

| Turn fixture | Fixed endpoint → first PCM | Adaptive endpoint → first PCM | Adaptive plus rolling → first PCM | False cutoffs, fixed / adaptive / rolling |
| --- | --- | --- | --- | --- |
| Complete request | 700 + 260 = 960 ms | 500 + 240 = 740 ms | 500 + 80 = 580 ms | 0 / 0 / 0 |
| Thinking pause | 700 + 242 = 942 ms | 500 + 372 = 872 ms | 500 + 80 = 580 ms | 1 / 0 / 0 |
| Brief noise | No endpoint | No endpoint | No endpoint | 0 / 0 / 0 |

Each sum is end of speech to endpoint plus endpoint to first PCM. The baseline thinking-pause row times the endpoint after the annotated end of the full request and separately counts the earlier cutoff. Rolling saved 160 and 292 ms against adaptive-only on these two fixtures. Its fake decoder returns a scripted result. Separate tests exercise the bilingual word endings.

| Interruption fixture metric | Baseline | Acknowledgment tolerance |
| --- | --- | --- |
| False stops, out of three non-interruptions | 1 | 0 |
| Misses, out of three intended interruptions | 1 | 1 |
| Clean sustained speech to simulated silence | 330 ms | 450 ms |
| Distorted case to simulated silence | 790 ms | 790 ms |

The remaining miss is a 280 ms intended interruption below the normal onset threshold. The synthetic playback lead is 10 ms. The optional detector holds qualifying onset by at most 200 ms and checks for 40 ms of trailing quiet before calling its warm decoder. Real-room results and the added-delay distribution are pending owner run.

Run from the checkout using temporary output paths. The saved fixture baselines are [default](../benchmarks/voice-2026-11-24.json) and [acknowledgment tolerance](../benchmarks/voice-2026-11-24-interruption.json).

```sh
out=$(mktemp -d "${TMPDIR:-/tmp}/zorvex-voice.XXXXXXXX")
baseline=docs/benchmarks/voice-2026-11-24.json
.venv/bin/python scripts/benchmark_voice.py --output "$out/default.json"
.venv/bin/python scripts/benchmark_voice.py --adaptive-endpointing \
  --baseline "$baseline" --output "$out/adaptive.json"
.venv/bin/python scripts/benchmark_voice.py --adaptive-endpointing --rolling-recognition \
  --baseline "$out/adaptive.json" --output "$out/rolling.json"
.venv/bin/python scripts/benchmark_voice.py --tolerate-acknowledgments \
  --output "$out/interruption.json"
cmp "$baseline" "$out/default.json"
cmp docs/benchmarks/voice-2026-11-24-interruption.json "$out/interruption.json"
```

For an annotated WAV, pass repeatable `--wav /path/to/clip.wav --speech-end-ms 1200` pairs. Clips must be 16 kHz mono PCM16. Provider timing in this replay still uses fakes.

## Workstream verification

Each completed development phase ran the Python suite and the supporting checks below. The suite had 170 passing subtests and one skip for a case-insensitive filesystem in each phase. Fixture comparisons are synthetic. The test counts document the run rather than hardware performance.

| Stage | Evidence and implementation choice | Full pytest passed |
| --- | --- | --- |
| Baseline | Python 3.14.4. Exact serial run took 391.18 s. | 707 |
| W0 Measurement | Deterministic PCM fixture replay, fake stage timings, synthetic speaker-buffer interruption. | 710 |
| W1 Turn-taking | Acoustic budget and optional neural VAD. Word endings became available with W4. | 729 |
| W4 Recognition | Exact full-buffer speculative reuse. Background recognition retains its ordering, backlog and shutdown behavior. | 774 |
| W2 Interruption | Bare acknowledgments can be suppressed. Sustained clean speech took 120 ms longer in the fixture. | 792 |
| W3 Follow-up | Fake playback tests exercise audible drain, stale completion, mute, sleep, and push-to-talk. | 824 |
| W5 Spoken formatting | English and Hindi formatting fixtures and Hindi/Spanish fake-provider language propagation. | 854 |
| W6 Acoustic hints | Owner-only local delivery adjustment. Tests check transient hints and unchanged default paths. | 877 |
| W7 Wake word | Training configuration and offline holdout-checker tests. | 889 |
| W8 Events | 87 focused tests, including cooldown, current owner, cancellation, and synthetic delivery. | 925 |
| W9 Memory | 78 focused tests. First result matched the expected fact on 1/6 queries before and 6/6 with ranking enabled. A budget fixture surfaced 0 before and 3 relevant older values with a topic. | 938 |
| W10 Guide and acceptance | Documentation and fixture commands. Hardware results are pending owner run. | See final run report |

```sh
.venv/bin/python -m pytest -q
node --test tests/test_dashboard_commands.js
node tests/test_editor_bridge.js
.venv/bin/python -B -m providers._tests
.venv/bin/python scripts/doctor.py --json
.venv/bin/python -m compileall -q actions core dashboard memory providers scripts tests main.py ui.py
.venv/bin/python -m pytest -q tests/test_turn_taking.py tests/test_turn_taking_words.py \
  tests/test_neural_vad.py tests/test_pipeline_endpointing.py tests/test_pipeline_rolling_recognition.py \
  tests/test_barge_benchmark.py tests/test_interruption_tolerance.py tests/test_follow_up_runtime.py \
  tests/test_spoken_text_formats.py tests/test_pipeline_spoken_text.py tests/test_affect_runtime.py \
  tests/test_prepare_wake_training.py tests/test_check_wake_model.py tests/test_proactive_events.py \
  tests/test_proactive_schedule.py tests/test_proactive_event_runtime.py \
  tests/test_memory_recall_ranking.py tests/test_pipeline_topic_recall.py
```

Verification used a source-only snapshot with fakes, isolated config and storage, and loopback for local server tests. Pyflakes checked changed Python files for undefined names. The provider harness reported 99 passes, including two checks marked skipped for missing Piper. Doctor reported ready for the fixture configuration and warned that the documented desktop range is Python 3.11–3.13. The full suite reports the existing Starlette TestClient deprecation. Several full passes used two isolated pytest workers with owner-dialog tests ordered first because PyObjC state leaked across unrelated tests in a preliminary run. W2’s first runs exposed a standalone method-test scope issue and timing failures under load. The corrected serial rerun passed. W9’s first focused snapshot had an incorrect expected forget response in a new fixture. The corrected test uses fake history and verifies the existing response and unchanged saved bytes.

### File changes by workstream

Counts show additions and removals since the preceding phase. A single number is a new file or an addition with no removals.

| Stage | Files and line counts |
| --- | --- |
| W0 | `scripts/benchmark_voice.py` +276, `scripts/benchmark_voice_barge.py` +147, `tests/test_benchmark_voice.py` +64, `docs/benchmarks/voice-2026-11-24.json` +192 |
| W1 | `core/neural_vad.py` +82, `core/turn_taking.py` +39, `main.py` +5/−1, `memory/config_manager.py` +16, `providers/engine_pipeline.py` +39/−2, `scripts/benchmark_voice.py` +17/−8, `tests/test_neural_vad.py` +120, `tests/test_pipeline_endpointing.py` +29, `tests/test_turn_taking.py` +27 |
| W4 | `core/rolling_recognition.py` +110, `core/turn_taking.py` +69, `providers/engine_pipeline.py` +39/−8, `providers/stt_whispercpp.py` +19/−1, `scripts/benchmark_voice.py` +65/−13, `tests/test_pipeline_rolling_recognition.py` +127, `tests/test_rolling_recognition.py` +147, `tests/test_turn_taking_words.py` +57 |
| W2 | `core/interruption_tolerance.py` +135, `docs/benchmarks/voice-2026-11-24-interruption.json` +216, `main.py` +59/−8, `memory/config_manager.py` +8, `providers/engine_pipeline.py` +11, `scripts/benchmark_voice.py` +7/−3, `scripts/benchmark_voice_barge.py` +91/−34, `tests/test_barge_benchmark.py` +44, `tests/test_barge_in.py` +21, `tests/test_conversation_audio_runtime.py` +44/−2, `tests/test_interruption_tolerance.py` +159 |
| W3 | `core/follow_up.py` +72, `main.py` +55/−4, `memory/config_manager.py` +17, `tests/test_follow_up.py` +77, `tests/test_follow_up_runtime.py` +200, `ui.py` +12/−2 |
| W5 | `core/persona.py` +10/−6, `core/spoken_text.py` +351, `main.py` +2, `memory/config_manager.py` +8, `providers/engine_pipeline.py` +17/−8, `tests/test_pipeline_spoken_text.py` +121, `tests/test_spoken_text_formats.py` +59 |
| W6 | `core/affect.py` +102, `core/persona.py` +13, `main.py` +18/−1, `memory/config_manager.py` +8, `providers/engine_pipeline.py` +36/−6, `tests/test_affect.py` +65, `tests/test_affect_runtime.py` +152 |
| W7 | `docs/architecture/WAKE_WORD_TRAINING.md` +112, `scripts/check_wake_model.py` +159, `scripts/prepare_wake_training.py` +88, `tests/test_check_wake_model.py` +153, `tests/test_prepare_wake_training.py` +60 |
| W8 | `actions/developer_workspace.py` +19/−3, `actions/proactive.py` +89/−8, `actions/project_runner.py` +3/−1, `actions/reminder.py` +25/−7, `actions/task_assistant.py` +11/−1, `core/action_loader.py` +2/−1, `core/proactive_schedule.py` +88, `main.py` +85/−16, `memory/config_manager.py` +8, `tests/test_proactive_event_runtime.py` +179, `tests/test_proactive_events.py` +120, `tests/test_proactive_schedule.py` +119 |
| W9 | `core/memory_recall.py` +74, `main.py` +32/−3, `memory/config_manager.py` +8, `memory/memory_manager.py` +29/−5, `providers/engine_pipeline.py` +27/−9, `tests/test_memory_recall_ranking.py` +92, `tests/test_pipeline_topic_recall.py` +93 |
| W10 | `docs/OPERATING_GUIDE.md` +12, `docs/architecture/VOICE_HUMAN_GRADE.md` +145 |

The file ownership plan needed minimal host plumbing in W1 to configure the selected pipeline, in W3 to identify the current mute revision at playback drain, and in W5 to pass the flag and locale through the existing TTS boundary. W2 added an acknowledgment fixture to `test_barge_in.py` and reused the speaker-buffer path in the synthetic benchmark for stop timing. W8 adds private context to the existing action dispatcher to register events alongside their known sources. W9 uses an owner-bound pipeline callback and existing `recall_memory` route so the topic is available only when an eligible turn arrives. The guide adds no dependency requirement or doctor checks.

## Runtime behavior and remaining evidence

- **Turn-taking and recognition.** Optional wake assets and a warm whisper.cpp decoder are prerequisites for their respective options. The rolling implementation previews an exact candidate turn including predicted digital silence, capped at four seconds and one preview in flight. Tail-only merging would alter decoding context and could not guarantee batch accuracy. Any differing PCM bypasses reuse. Real microphone noise can make this common and increase compute instead of saving latency. Native Live keeps its existing server endpointing and turn tuning.
- **Wake and follow-up.** Wake mode opens desktop capture for the existing awake interval. The follow-up option defers normal idle sleep once audible playback has actually drained. Accepted activity refreshes the window. Mute invalidates the playback receipt, push-to-talk requires its existing chord, and owner-checked “go to sleep” in wake mode closes the window. Enable the setting only for the wake-mode trial. The current wake phrase is the one shown in the panel. The training recipe and held-out checking steps are documented separately. [Wake-word training and checking](WAKE_WORD_TRAINING.md)
- **Voice delivery.** The existing sanitizer expands explicit numbers, amounts including rupees, dates, times, units, abbreviations and readable code tokens in supported English and Hindi formatting. It shortens paths and links for speech. An explicit recognizer or model language reaches providers that support a language argument. The later Mac playback repair adds whisper.cpp language reporting and routes Devanagari replies to an installed Hindi voice in `system_tts`, with Hindi amounts and clock times expanded for speech. Free Voice uses `system_tts`. Piper first-audio latency and audible Hindi pronunciation still need listening checks.
- **Acoustic hints.** At most 3.5 seconds of captured audio contribute to an in-memory energy, onset, pitch and pause estimate. The hint changes a local phrase length. The estimator retains no audio and writes no hints to history or memory. The installed Google SDK exposes an affective-dialog option, while the configured current Gemini Live v1beta model’s feature table omits support. Gemini Live settings stayed as configured. [Gemini Live capability table](https://aistudio.google.com/docs/live-api/capabilities#affective-dialog)
- **Event delivery.** New opted-in macOS reminders retain native notifications and permit app-gated speech. Previously registered native jobs keep their scheduling behavior. A reminder created in event mode can remain visual-only if the app or option is later off. Planned schedule blocks and opted-in reminders must still be due. News can surface only for an owner-selected monitoring topic. Background workspace jobs and terminal task states observed through the native approval callback can enqueue succinct status. Task completion solely in another worker after the native observation window has no speech callback. Eligible events use 30 seconds of idle time, a shared 20-minute cooldown, and 22:00–07:00 India quiet hours. The ordinary idle check-in keeps its 15-minute idle threshold. Sleep, mute, push-to-talk, activity, pending playback, tool work, and owner validity take precedence. The app may defer or skip speech and can remain silent. OS notification, delivery latency, actual generated replies, and overnight behavior remain pending owner run.
- **Memory recall.** Opt-in ranking uses whole words, Unicode combining marks, English plural reductions, a small English/Hindi/Hinglish alias list, category importance, and date tie-breaks. Desktop custom-pipeline turns can promote up to three facts under the existing 900 character value budget, 420 character index budget, and category cap. The topic and newly rendered system block are transient. Native Live, Automatic Cloud, Hydrogen and dashboard-origin turns use the owner recall tool for improved retrieval. The storage format, writes, and forget matching use the existing code path. Real query coverage and effects on generation latency remain pending owner run.

## Mac live acceptance

**Status for all 90 trials: pending owner run.** Use the known-good voice setup as a control. For each row, run five trials at factory settings and five with the option or condition named in the row unless the row specifies a split. Restart after changing a config setting. Keep the mic and output level steady. Record date, engine, STT, voice, switches, room/device, trial number, end-of-speech to response, and observed outcome. For interruption record speech onset to audible stop and whether the first words appeared in the transcript. If measuring with a stopwatch or observation, record that method alongside the timing. Use non-sensitive phrases and avoid recording other people.

| Trials | Script and observation |
| --- | --- |
| 01–10 · Slow thinker | Say “Zorvex, explain why I might…” then pause 0.6–0.9 seconds and finish “…use a second microphone.” Compare adaptive endpointing off/on. Count premature replies and confirm one final transcript. |
| 11–20 · Rapid Q&A | Ask “What is five times eight?” followed by “And plus seven?” after the reply. Use adaptive endpointing in both halves and compare rolling off/on. Check the answer sequence, missing replies, and time to first sound. |
| 21–30 · Interruption | Ask “Explain rainbows in six sentences.” Mid-reply say “Actually, give me only the short version.” Compare tolerance off/on. Count missed stops and clipped first words. |
| 31–40 · Backchannel | During a long reply say one brief “mm-hm,” “okay,” or “haan.” Compare tolerance off/on. Check whether playback continues and whether a new user turn starts. |
| 41–50 · Noisy room | Ask “How many minutes are in two hours?” with a steady fan sound. Between requests listen for a false start. Compare optional neural VAD off/on with the same room and model. Record missed requests and false endpoints. |
| 51–60 · Headphones versus speakers | Use the same setup and a long reply. Do five wired-headphone trials and five speaker trials. While it speaks, say “Stop and tell me one fact.” Log echo false stops, missed stops and retained first words for each device. |
| 61–70 · Wake word | In each of five positive trials say the exact phrase shown in the Wake Word panel. In five negative trials say a similar phrase, such as “Vortex” for “Zorvex,” or speak an unrelated sentence. Return to sleep before each trial. Record detections and misses. |
| 71–80 · Follow-up window | Wake and request a long, paced spoken reply. Time the reply so its last audible word falls just before or after the 120-second idle boundary. After the boundary and within the configured window, ask “What about tomorrow?” without the wake phrase. Use three trials off and three on. In the remaining four enabled trials check the out-of-window state, mute during playback, push-to-talk, and owner-checked “go to sleep.” Confirm whether a follow-up is accepted. |
| 81–90 · Hindi and Hinglish | Ask “₹250 को हिंदी में कैसे कहेंगे?” or “Kal subah 10:30 pe ₹250 ka example bolo.” Compare formatting off/on. Note transcription, locale, rupee and time pronunciation, and code-switching. Use the same bilingual-capable voice for both halves. |

Use the [operating guide](../OPERATING_GUIDE.md) to return to the original voice, wake, and push-to-talk settings after the trials.

## TTS playback verification on macOS

Gemini Live delivers 24 kHz mono PCM16 to the app. A custom pipeline sends the
same format after local synthesis and sample-rate conversion. The desktop
receiver frames that PCM into 20 ms packets and a bounded queue. The audio
loop resamples it to the output device's negotiated rate and feeds a bounded
PortAudio callback buffer. Reply completion drains the buffer before it can
accept PCM for the next reply. Interruption invalidates queued PCM immediately.
On macOS the callback reaches the selected output through Core Audio.

The Intel MacBook Air replay used real Core Audio callbacks and silent
physical output. In six trials per version, the largest PCM step at a
late reply-end or tool-pause boundary dropped from 24,000 to 170 counts.
The listener trials below are still pending.
[TTS benchmark measurements](../benchmarks/tts-2026-11-27.json)

From the workspace, run the installation check and render the five fixed
English, Hindi, and mixed-language fixtures. The script prints JSON, uses
only synthetic text, and can run with no network or speaker access.

```sh
cd '/Users/harshit./Documents/Zorvex'
.venv/bin/python scripts/doctor.py --json
tts_dir=$(mktemp -d /tmp/zorvex-tts.XXXXXX)
.venv/bin/python scripts/diagnose_tts.py --provider system --wav-dir "$tts_dir" > "$tts_dir/metrics.json"
/usr/bin/afinfo "$tts_dir/1-short.wav"
open /Applications/Zorvex.app
```

For an already installed Piper voice, use the following command with the
model's filename stem. Add `--follow-language` only if you want to test
routing to other installed models. This command uses the selected runtime
and voice files. Check Piper installation with the same Python before
running it. On the Intel test machine, the desktop Python 3.14 environment
had no compatible ONNX Runtime wheel. The isolated Piper tests used Python
3.12.15, Piper 1.8.0, and ONNX Runtime 1.23.2.

```sh
.venv/bin/python -m pip show piper-tts onnxruntime
.venv/bin/python -c 'from providers.tts_piper import installed; print(*installed(), sep="\n")'
.venv/bin/python scripts/diagnose_tts.py --provider piper --voice 'MODEL_NAME'
```

Run the playback and provider regressions without emitting speaker audio.

```sh
.venv/bin/python -m pytest -q \
    tests/test_conversation_audio_runtime.py tests/test_speaker_buffer_reliability.py \
    tests/test_audio_signal_integrity.py tests/test_system_voice_macos.py \
    tests/test_piper_tts.py tests/test_resource_budgets.py tests/test_voice_pipeline.py
```

For a device comparison, quit and reopen Zorvex once before testing. Keep the
engine, voice, and mic selection fixed through all three outputs.

1. Select **MacBook Air Speakers** in macOS **System Settings → Sound → Output**.
   In Zorvex **Settings → Audio Devices**, select **System Default** or the
   same named device. Press **Test** beside the output picker. Repeat this
   setup for wired or USB headphones and for paired Bluetooth output when
   available. Keep the MacBook microphone selected during the Bluetooth trial.
2. For each device, play each WAV through the current system output using
   `for clip in "$tts_dir"/*.wav; do /usr/bin/afplay "$clip"; done`.
   Listen for clipping, crackles, pitch changes, or gaps inside words.
   Then run the equivalent cases in Zorvex with the normal configured voice.
   The local WAVs are a synthesis and output control with their own voice.
3. In Zorvex, enter “Say exactly: Systems ready.” Then ask for the numbers
   and punctuation in “The reading is 3.14. Check items 2, 7, and 19 at 9:30.”
   Ask for a spoken explanation of how rainbows form in ten sentences.
   Try “सभी प्रणालियाँ तैयार हैं। अगली जाँच नौ बजे है।” and “Zorvex, रिपोर्ट तैयार है।
   Please check status at 9:30.” Note first sound, unintended gaps, clipped
   consonants, and pronunciation. Type the prompts first, then repeat with
   the microphone to test interruptions and echo behavior separately.
4. Send two short requests as soon as each answer finishes. Repeat three
   times. Listen at the boundary for a click or overlap. During another long
   answer press **Escape**, then ask “What is two plus two?” Check that the old
   speech stops and the new answer plays by itself. Repeat once by speaking
   over the reply with the microphone active.
5. Start a long reply and switch to another available output during
   playback. After the device transition, ask for a short reply and check
   that it plays on the selected output without audio from the prior reply.
   Relaunch with the new output selected and repeat the short test.

For each trial record the device, engine and voice, whether the fixture WAV
or Zorvex reply glitched, and where the glitch occurred. Correlate a gap with
the speaker diagnostics in the private launch log. To include streams with
no reported issues, quit Zorvex and start the native launcher with diagnostics
enabled, then tail the log in another terminal.

```sh
ZORVEX_AUDIO_DIAGNOSTICS=1 /Applications/Zorvex.app/Contents/MacOS/Zorvex
tail -F logs/launch.log | rg --line-buffered '^\[Audio\]'
```

Each speaker summary includes the negotiated rate, device latency, first
packet-to-DAC timing, device underflows, and queue stalls. A
`mid_segment_rebuffers` increment means speech PCM resumed after a queue stall.
`late_end_markers` counts stalls that ended at a segment boundary.

Hearing an artifact in both the fixture and the app on only one output points
toward that device or its macOS route. Hearing it only in an app reply calls
for checking the reply's PCM delivery, underrun counters, and interruption
events. Compare these observations at the same comfortable listening level.

# ZORVEX login, performance and repository cleanup

10 November 2026. This work continues the [independent audit](INDEPENDENT_AUDIT_2026_11_10.md). Existing owner credentials, MFA, provider settings, personal memory and source repairs were preserved.

## Login and startup

The former native password prompt is replaced by a compact dark ZORVEX owner window. Its main password prompt reads **Enter Zenith password**. The same form handles optional authenticator codes and first-run password creation; it never stores a password or bypasses owner authentication. Failed attempts remain subject to the existing backend rate limits. Closing during verification revokes a session issued after cancellation.

`main.py` now enters a lightweight bootstrap first. The locked screen does not load the full HUD, avatar, audio and provider stack. After unlocking, the runtime imports on a worker while a cancellable loading window remains responsive. A cancelled or failed startup revokes the temporary owner session. The former 250 ms synchronous SQLite poll on Qt's thread is removed; setup validity checks run off-thread, and the active bound-authority loop retains its revocation checks.

### Measured locked-screen load

Three fresh headless processes per path, Python 3.14.4 on this Mac, using temporary owner state and no real login, provider or audio session. The old load path is reproduced safely by importing the full runtime and showing its former password input. Filesystem and Python caches may be warm; these are local observations, not hardware-independent guarantees.

| Metric, median | Previous locked-screen path | New owner-first path |
| --- | ---: | ---: |
| Time to rendered/ready form | 4.062 s | 1.053 s |
| Whole-process peak RSS | 104.676 MiB | 51.309 MiB |

That is approximately **74% less startup time and 51% less peak RAM for the locked screen** in this comparison. It does not represent RAM during an authenticated voice session. Password scrypt retains its intentional security cost; local recognition/voice/model weights still require memory.

Reproduce with `.venv/bin/python scripts/benchmark_startup.py --samples 3`. Raw samples: [startup-2026-11-10.json](benchmarks/startup-2026-11-10.json).

## Runtime resource controls

- Retained pipeline conversation history is physically compacted instead of trimming only the outgoing request while retaining all prior turns forever.
- Audio events are packetized and backpressured through a bounded queue. A fast synthesizer waits for playback rather than accumulating a long reply in memory. Close/interrupt paths must cancel producers without waiting on an abandoned full queue.
- Provider instances and Piper's hot voice models use bounded caches. Active engines retain their own referenced provider; cache eviction does not destroy a model currently being used.
- Image payloads reach the active model without their base64 bytes consuming the text budget, and completed image data is retired while preserving useful question/answer context.
- Hidden decorative panels pause animation timers. Visible animation remains available.
- Activity log rendering avoids an unbounded typewriter backlog that could leave later messages waiting for tens of seconds.

Offline component measurements used synthetic responses, PCM and 2 MiB placeholder models against preserved pre-change modules. They are separate from whole-process RSS and do not predict a particular model's real weights.

| Synthetic workload | Before | After |
| --- | ---: | ---: |
| Retained Python allocations after 2,000 completed exchanges | 7,112,689 B | 26,886 B |
| Queued PCM during a 100 × 96,000 B burst | 9,600,000 B | 30,720 B, producer backpressured |
| Thirty distinct model configurations previewed | 30 models / 60 MiB | 2 models / 4 MiB |
| 200 budget evaluations of a 2 MB base64 image | 3,745.9 ms; user turn dropped | 7.65 ms; user turn delivered |

The traced text-turn benchmark added approximately 1.4 ms per exchange for compaction; it prevents unbounded retention. Regression tests separately verify complete PCM delivery, tool-call/result pairing, newest-image delivery, cache concurrency and bounded close. Oversized text/results are explicitly excerpted rather than erasing their current exchange.

The HUD and decorative panels stop their timers when hidden/minimized and resume on restore. The HUD releases its invisible background pixmap. A 5,000-entry worker log burst capped pending display entries at 128, retained newest output, and drained in 24.04 ms in an isolated Qt check. This is local display behavior, not inference latency.

Raw component observations: [resources-2026-11-10.json](benchmarks/resources-2026-11-10.json). Preserved comparison modules and the original offline fixture are in the external cleanup backup's `performance-baseline/` folder; they are historical test material, not duplicate active implementations.

## Desktop shortcut

There was no ZORVEX shortcut on the inspected Desktop. The old UI creation path used the unrelated name `J.A.R.V.I.S.app` and the current process interpreter.

Created **`/Users/harshit./Desktop/Zorvex.app`** with the project `.venv` interpreter and repository entrypoint, independent of the caller's directory. The UI shortcut button now uses the shared creator. The stdlib launcher provides private diagnostics, a shared inherited single-instance lock and safe read-only `--check`.

Verified both the real bundle executable from `/tmp` and the Finder/LaunchServices route with `--check`. Both reported the correct interpreter, environment and `main.py`, without authentication, microphone or provider activity. Initial observed check times were 782 ms direct and 428 ms via LaunchServices; timing varies. The actual desktop bundle was then launched to its native Unlock ZORVEX window. Its secure field and exact Enter Zenith password label were inspected visually and through accessibility, then Not now closed the app cleanly. No password was entered; authenticated voice/provider behavior was not exercised. This verifies the launch chain, not a full authenticated voice session.

Do not delete `logs/instance.lock` while an instance is running. Launch logs rotate on the next start once the previous file exceeds 2 MiB; this is not a hard per-session log cap.

## Repository cleanup

Removed five superseded audit/repair reports from the active tree, preserving exact copies and SHA-256/size records outside it:

- `CODEBASE_AUDIT.md`
- `FORENSIC_AUDIT.md`
- `RELEASE_CERTIFICATION.md`
- `docs/REPO_REPAIR_REPORT.md`
- `docs/VOICE_REPAIR_REPORT.md`

They total 89,696 bytes. Backup and restoration manifest: `/Users/harshit./Downloads/Zorvex-cleanup-backup-2026-11-10/manifest.json`.

Replaced the 75 KiB README and obsolete handoff with concise current instructions. The previous originals are in the same backup. Active documentation describes macOS support, actual authentication/provider behavior, resource limits and live-test boundaries rather than presenting old release/test claims as current. Historical CHANGELOG and architecture evidence remain labelled records.

After validation, removed 231 generated cache/metadata files (4,828,096 bytes) across 11 paths. These caches regenerate when Python/tests run; this is disk cleanup, separate from the measured runtime memory improvements. Required package initializer files are intentionally empty; they were not mistaken for duplicate implementation. Installed dependencies, optional local tools, owner databases, captures, secrets and Git objects were preserved. Earlier Git-history credential/capture cleanup remains a separate deliberate operation.

## Verification and limits

- Complete regression: **438 passed, 132 subtests passed, 1 skipped** in 290.54 seconds. The skip is the existing case-sensitive-filesystem test on this case-insensitive Mac.
- Launcher focused verification after adding the missing-bootstrap diagnostic: **8 passed**, including that added case. The actual desktop `--check` returned ready=true with matching `.venv` and complete required files.
- Offline provider self-test: **99 passed, 0 failed**.
- Node companion delivery tests: **5 passed**; VS Code bridge execution/security/cancellation check passed.
- Python compilation, dependency consistency (`pip check`), and whitespace checks passed. Runtime Pyflakes scan found zero undefined names/references before assignment; old unused-import/style diagnostics remain.
- Actual native login window, headless unlock/setup/MFA renders, worker responsiveness, bounded log burst, and hidden/minimized animation lifecycle were verified.

One FastAPI/Starlette test-client dependency deprecation warning remains; it did not fail a test. No release-wide live-provider or audio-hardware certification is claimed.

No real password, personal account, microphone or hosted inference was used for these benchmarks/tests. Headless Qt rendering validates layout and worker responsiveness, not subjective live voice quality. End-to-end voice latency still depends on device, network and providers; there is no zero-latency or fixed total-RAM promise.

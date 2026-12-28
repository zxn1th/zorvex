# Tool execution and consistency audit — 2026-11-02

**Latest update:** the baseline reinforcement below supersedes the earlier static-plan/retry/recovery limitations. Historical findings remain for traceability.

## Result

Zorvex can invoke real tools through the task runner, but universal autonomous task completion is not established. The safe dispatch audit discovered **38 registered adapters** and exercised **four** with actual local operations: system information, the existing current-time action, private document creation and document reading. Each reached `steps_verified`. Planning was controlled so provider behavior could not disguise dispatch problems. The other 34 adapters are registered, not live-certified.

Machine-readable inventory and observations: [TOOL_INTEGRATION_AUDIT.json](TOOL_INTEGRATION_AUDIT.json). Every entry identifies approval requirements, timeout, verifier presence and adapter type. `registered` means that loading succeeded; `live_verified: false` deliberately does not equate loading with functioning. Separate observations record what actually ran. Known unavailable adapters are excluded from planner catalogs and rejected at dispatch. Unknown/malformed availability responses fail closed.

## Traced paths and repaired gaps

| Path | Finding and correction | Evidence |
| --- | --- | --- |
| HTTP planning → persistence | A timed-out synchronous provider thread could finish and queue work after the HTTP response. Planning now returns a prepared plan without persistence; only the still-waiting request queues it. | Delayed-provider regression returns 504 and confirms no later queued task or tool call. |
| Claim → cancel → dispatch | Cancellation during attempt persistence could lose its race and still dispatch. Conditional attempt writes now return whether the running claim survived, and authority is checked again before dispatch. | Cancellation inserted at this boundary results in zero calls. This does not promise atomic cancellation across an external app's effects. |
| Record → worker queue | Decryption/JSON failure before the exception boundary could kill the worker. The damaged row now becomes failed without overwriting its ciphertext; the queue proceeds. | Corrupt first record, then process the next task. API read failure is sanitized. |
| Existing actions → task outcomes | The compatibility registry swallowed exceptions and supplied “Done” for empty returns. Added strict `dispatch` for tracked work while preserving existing `run` behavior. Explicit failure results become failed, not unverified. | Regression checks preserve raised exceptions, empty output and failed result states. |
| OS permissions → task state | A tool's filesystem/OS PermissionError could be mislabeled session revocation. Session authority is rechecked; still-authorized permission denials become blocked. | Valid owner remains valid while its denied task becomes blocked; revoked execution still becomes revoked. |
| Native assistant → registered handler | Nested execution omitted player/speech context. Native context now flows into existing handlers; background callers still cannot assume native UI availability. | Existing registry handler receives the original context object. |
| Native approval → conversation | Once the initial tool call returned pending, completion only reached a log. Approved callbacks now forward recorded state through the existing thread-safe speech/conversation callback, with untrusted result boundaries. | Resume/approval test performs an actual observation and captures the resulting conversation notification. Live provider/audio delivery remains untested here. |
| Native pending task → continuation | There was no way to reopen pending review by task ID. Added `resume`, retaining exact-step authorization. | Resume produces a pending confirmation and advances only when its captured approval callback is invoked. |
| Dashboard → Tasks → conversation | Replacing the document discarded the active conversation page and left a fragile lifecycle. Tasks now opens in a closable embedded view while retaining the original page. Polling is serialized and stale detail responses are ignored. | Real browser login, task review, approval, file read-back, close and reopen passed. |
| Validation and status | Malformed request JSON and malformed availability could produce inconsistent results. Added object validation, fail-closed availability, bounded/finite numeric and collection checks, and non-prompting app-installation probes. Connection text now reflects connection/disconnection rather than remaining “Connecting”. | Focused validation regressions; JavaScript syntax checks. |

No authentication/MFA implementation or credential policy changed. The native compatibility `run` interface remains available. Its callers do not automatically acquire every new runtime guarantee.

## Actual runtime evidence

**Local dispatch:** `scripts/audit_execution.py` uses the actual discovered registry, temporary owner database and real local tools. It does not load private memories, run a model, read account contents or send messages. The temporary fixture approves only its own document actions. System information, current time, create and read all produced verified observations.

**Browser integration:** a temporary loopback server used explicit development mode, disposable credentials and temporary storage. Through the actual browser UI, the owner logged in, selected a pending stored task, reviewed its document name/content, approved it and observed `steps_verified` with actual bytes/hash evidence. Closing Tasks preserved the original conversation; reopening retained history. The planned operation was controlled, not live inference. No production credentials or accounts were involved. Screenshot: [browser evidence](evidence/tool-execution-browser.jpg). The temporary server/account are removed after verification.

**Native initialization:** `.venv/bin/python scripts/verify_native_runtime.py` opened the real Cocoa window and completed its event loop normally. This path starts neither the microphone nor a model connection. Its probe reported Screen Recording available and Accessibility unavailable. The restricted dispatch audit process reported both unavailable. Permission state is process/context-specific; neither result establishes what a separately packaged Zorvex build is allowed to do. No permission was granted automatically.

**Communication adapters:** installed Mail and WhatsApp bundles/URL scheme were previously verified, and Mail's AppleScript compiled against its dictionary. This continuation did not read inboxes, open message drafts or send messages. The user previously deferred live model-to-tool verification; that decision remains in force.

## Outstanding integration gaps

1. **Desktop control is permission-bound.** This native check lacked Accessibility. No click/type/AX interaction can be certified from it. Other registered tools may need services, browser binaries, OS privileges or a native UI context that a dashboard worker lacks.
2. **Registered is not usable proof.** Most legacy adapters have no runtime verifier. Their results stop the task as unverified instead of allowing dependent steps to assume success. Background launchers, child processes and deferred legacy callbacks can outlive the immediate invocation; there is no universal cancellation guarantee.
3. **The loop remains bounded/static.** Plans have fixed inputs. Outputs do not automatically bind into later arguments or trigger goal-aware replanning. There are no general idempotent retries or automatic crash leases. `recover()` requires workers to be stopped; interrupted/uncertain effects must be inspected before retrying.
4. **Goal verification remains open.** `steps_verified` records registered checks, while `goal_verified` remains false. A model choosing an irrelevant but verifiable tool cannot prove the user's goal was fulfilled.
5. **Mail and WhatsApp remain incomplete live integrations.** Mail account/Automation permission, actual draft/send behavior and provider delivery are not verified. WhatsApp supports a draft request only; no chat reader or verified sending driver exists. These adapters are owner-only; profile sessions cannot inherit these desktop accounts.
6. **Registries are not yet universal.** The eight inline native tools (`system_status`, `screen_process`, `close_camera`, `manage_monitor`, `shutdown_zorvex`, `save_memory`, `recall_memory`, `undo`) remain native-only and outside this task registry. Plugin dispatch is a separate extension path; no active third-party plugin is certified by this audit.
7. **Memory/learning is not an automatic execution bridge.** The Stage 1 retrieval/learning APIs exist, but task creation does not implicitly retrieve private memory. Runtime history is not automatically promoted into trusted long-term knowledge. A broader bridge needs explicit data-access rules and verifiers.
8. **Storage/host boundaries remain.** Task payloads and originating bearer tokens are encrypted using the existing vault; task documents are private filesystem files. This is application-level authorization, not isolation from arbitrary code running as the same OS user. Schema validation supports the documented subset, not every JSON Schema extension.

The next implementation work should address specific task workflows with result binding and adapter verifiers, plus originating-authority preservation in legacy background effects. Expanding the list of declared tools alone does not close these gaps.

## Reproduction

```sh
.venv/bin/python scripts/audit_execution.py docs/architecture/TOOL_INTEGRATION_AUDIT.json
.venv/bin/python -m unittest discover -s tests -p test_intelligence_runtime.py -q
.venv/bin/python -m unittest discover -s tests -q
.venv/bin/python -m providers._tests
.venv/bin/python scripts/verify_native_runtime.py
node --test tests/test_editor_bridge.js
.venv/bin/python -m pip check
```

Provider HTTP fixtures and native Cocoa verification need access to loopback/macOS services. These permissions do not imply access to personal app contents. Exact final results are recorded in TRANSFORMATION.md.

Final verification: **158 application tests passed in 102.823 seconds**; provider suite **99 reported passed**, with its two existing unavailable-Piper checks. JavaScript bridge passed one test file; frontend syntax, Python compilation and dependency checks passed. Temporary browser fixture server stopped with exit 0 and its account/storage were cleaned up. See TRANSFORMATION.md for exact commands and log locations.


## Baseline reinforcement update

Verified typed result references now connect steps. Concrete resolved arguments are shown in native/browser review and bound to a matching digest. The actual create/read/copy workflow achieved three verified steps and matching file bytes. The browser exercised each approval using real backend/file operations with controlled planning; no live model/account operation is claimed.

Explicitly safe non-approval adapters can retry TransientToolError within a trusted 1–3 attempt cap and persisted backoff; all uncertain/side-effecting work retains conservative stopping. Thirty-second renewable claims serialize tracked invocations, detect interrupted workers without replay, and fence stale writes. Native continuation observes completion by another worker within a bounded wait. Output-schema/nonboolean-verifier/reference validation and old-schema review migration are regression-covered, including real worker-process death.

Final complete suite: **174 passed in 141.624s**. Provider suite: **99 reported passes**, retaining its existing two unavailable-Piper checks. Updated machine-readable inventory includes output contracts/retry policies and the dependent workflow evidence. General model-driven replanning, whole-goal verification, detached legacy cancellation and live desktop-account integrations remain unfinished. See INTELLIGENCE_CORE.md and TRANSFORMATION.md for schema changes and rollback requirements; older positional INSERT writers must not run against the expanded schema.

## App and web-app follow-up — 2026-11-20

This is a static code-path review; it does not claim a live browser, app launch, account sign-in, or microphone session was exercised in this follow-up.

**Voice dispatch trace:** the live voice configuration combines the inline declarations with discovered `actions/*.py` declarations and enabled plugin declarations. Non-owner personas receive no host tools. `_execute_tool_inner` checks the bound owner authority and validates object arguments before dispatch; file-backed actions are validated again by `ActionRegistry.dispatch`. Action return values with an explicit `status=` are preserved. The separate plugin registry remains metadata-only for third-party Python files because there is no isolated worker runtime.

**Native app launch:** macOS previously refused every `open_app` request when Accessibility permission was missing, even though LaunchServices can safely start an installed app without that permission. The flow now keeps the Spotlight route when Accessibility is available and falls back to `/usr/bin/open -a` without a shell when Spotlight is unavailable or fails, then relies on foreground/process observation before reporting launch confirmation.

**Web app route:** `browser_control` sends ordinary URL opens through the user's native browser and uses a Playwright persistent profile for page inspection and interaction. When the regular browser is already using its profile, automation uses a separate persistent Zorvex profile; it cannot inherit the regular browser's sign-ins. Safari uses an isolated Playwright WebKit profile and never shares Safari's sign-ins. Setup now installs Chromium, Firefox, and WebKit engines; the browser binaries were not downloaded during this code review. These profile boundaries remain a real limitation for authenticated web apps until the user signs into the automation profile or a supported browser-attachment route exists. Session startup failures and timeouts now surface instead of leaving a silent initialization wait; closing sessions stops and joins their event-loop thread. URL navigation is restricted to HTTP(S) web addresses and local development hosts, page text is marked as untrusted data, and ambiguous element matches no longer click/type into the first arbitrary match. Form entry reads values back; browser actions report `done`, `unverified`, `ask`, or `failed` according to the available evidence.

**MCP inventory:** no MCP client, server, transport, or configuration was found in the application source tree during this scan. Screenpipe MCP is mentioned in historical documentation, but is not a Zorvex tool integration in this checkout. There is therefore no in-repo MCP adapter to strengthen. The 38-adapter task-runner audit above remains its own scoped inventory; it is not a certification of every live voice action.

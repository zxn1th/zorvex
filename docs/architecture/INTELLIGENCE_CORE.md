# Phase 06 — intelligence core assessment and roadmap

Authentication is frozen. MFA/device verification work is stopped. No change to credentials, sessions or factor rules is authorized by this phase.

## Current architecture

Python/Qt native orchestration in main.py and ui.py owns live conversation and dispatch. FastAPI provides the companion API. providers/base.py supplies model contracts, providers/registry.py builds providers, and core/gemini.py already routes background requests through configured providers. Reuse these rather than adding another SDK. core/action_loader.py discovers TOOL declarations; core/outcome.py distinguishes verified, unverified and failed results. core/authorization.py provides bound session checks. core/confirm.py issues UI confirmations. Memory is split between owner JSON/history and encrypted profile resources. Command jobs and recurring research exist but are not a general autonomous runtime. Legacy integration/principal gaps documented in TRANSFORMATION.md remain.

Repository inventory includes application Python modules, scripts, tests, HTML dashboard, VS Code bridge, packaging and bundled tools. Critical interfaces were inspected; this is not an exhaustive line-by-line audit of every source file or bundled third-party binary. Credentials and recordings were excluded from content inspection.

## Roadmap and acceptance gates

1. Intelligence: provider-independent planning contract, bounded working context, authorized retrieval, candidate tool selection, explicit dependencies/verification criteria, evidence-based outcome assessment. Validate malformed/adversarial output and real API integration without executing planned tools.
2. Agent runtime: durable tasks/step transitions, leases, cancellation, bounded retries and interruption recovery. Verify actual harmless multi-step operations and crash/restart semantics.
3. OS adapters: reuse existing native/file/browser/process tools; normalize permission and verification contracts. Verify physical host permissions and require explicit approval for consequential operations.
4. Tool ecosystem: normalize existing declarations into schemas, authorization, availability, deadlines and independent verification. No automatic trust in plugins or model-selected permissions.
5. Control loop: connect observation, planning, authorization, execution and evidence reconciliation with bounded replanning. Prove no infinite retry loop or unsupported success claim.

Only Stage 1 is implemented in this change. Planning cannot authorize a tool or substitute for verification. Model text and retrieved content remain untrusted.

## Hardware and dependency constraints

For the user-specified Intel MacBook Air with 8 GB RAM, limit context and response size, use one planner request at a time per caller, and avoid loading embedding models or multiple local LLMs by default. CPU speech recognition/local inference competes with Qt/audio/browser memory; actual performance requires measurement. Cloud inference remains separate from local tool execution, and offline provider failure must surface honestly. No paid dependency or new package is introduced; configured inference may retain its existing provider charges. No new model download or automatic provider switching outside configured routing is introduced.

## Initial Stage 1 implementation (superseded where noted below)

`core/intelligence` provides an injectable model protocol, an adapter to existing configured routing (standard → FAST, complex → SMART), bounded working-context observations with source attribution, strict plan validation, and a deterministic evidence assessment helper. Plan output contains the requested goal, assumptions, ordered steps, tool candidates, structured input objects, dependencies and verification criteria. Unknown tools, extra fields, cycles, empty verification criteria and oversized responses are rejected. A plan is always `proposed`, `execution_authorized=false`, `completed=false`.

`POST /api/intelligence/plan` is an additive owner-authenticated endpoint using the existing server authorization boundary. Body: `goal`, optional `context`, optional `complexity` (`standard`/`complex`). It retrieves owner memory using existing lexical retrieval and discovers existing action declarations. No frontend-supplied catalog or permission grant is accepted. Invalid provider output is rejected, not “repaired” into a fabricated success. The configured model adapter is owner-scoped; profile callers cannot inherit owner provider credentials. Alternative model adapters are dependency-injected for scoped consumers and tests; a profile-facing inference API is not introduced here.

Working memory is bounded and in-process. `remember_confirmed` reuses existing owner/profile stores and defaults to refusal without explicit confirmation. It is a trusted application API, not an unforgeable UI approval token; it is not exposed as a model tool or used automatically by planning. No model-generated assumption is silently promoted to permanent memory. The outcome assessment helper consumes caller-supplied verifier evidence; it is not an independent verifier or proof of completion.

## Initial Stage 1 limits (see completion evidence below)

This increment implements a planning foundation, not the entire requested intelligence system. Semantic search/knowledge graphs, sophisticated prioritization, durable outcome reflection, automatic bounded plan revision and comprehensive task-sensitive model capability routing remain unfinished. Existing tier routing is reused; model independence does not imply every provider can produce valid plans. The planner validates candidate tool names and input object shape, not each tool's complete schema; the execution stage must validate schemas and authorize again. Memory retrieval remains lexical and owner-specific at this endpoint. No execution, scheduling, new OS adapter or universal tool registry was built.

The configured routing layer controls network timeouts. A cancelled `to_thread` planner may leave an already-running provider request finishing in the background; authorization is rechecked before returning a plan and no local tool is executed. A hard subprocess inference deadline and global request-concurrency budget remain performance/reliability work. No real live provider planning result is claimed from fixture-driven API tests.


## Stage 1 completion — 2026-11-02

### Configured planning and failure handling

The owner planning adapter calls existing `core.gemini.text` routing (FAST/SMART), preserving configured provider selection and its existing provider failover. It does not create a successful plan when providers fail. Empty responses and provider exceptions produce a sanitized unavailable error; malformed JSON and schema violations fail validation. HTTP planning has a 35-second wait deadline; the model request receives a 30-second deadline. The inherited routing layer can exhaust provider attempts and return empty output, so some underlying timeout failures appear as unavailable rather than a distinct timeout. A waiting-thread cancellation cannot forcibly terminate an already-running synchronous network request. Bound authorization is checked before inference and again before accepting output; no tools execute.

`POST /api/profile/intelligence/plan` is an additive writable-profile path using the existing encrypted profile Gemini integration and its explicit model configuration. Profile identity is derived from the session, never from a request profile field. No owner credential fallback, owner memories or owner tool catalog are supplied. This profile adapter currently supports the existing Gemini integration only; the central planning protocol remains model-independent. Profiles must be explicitly provisioned through the existing integration configuration. Candidate plans pass the same strict schema. This path is integration-tested with controlled inference; live profile text planning is not claimed.

### Memory infrastructure and relevance

Inspection found owner JSON memory with lexical relevance (`memory/memory_manager.py`), SQLite history search, and encrypted profile resource stores. No shared vector index or embedding infrastructure existed. `core/intelligence/retrieval.py` adds concept-expanded TF-IDF cosine ranking over authorized records: related terms such as “repair automobile” and “fix car fault” can match without exact word overlap. The small explicit concept vocabulary is inspectable and requires neither a local model nor a new dependency. It is bounded semantic retrieval, not general embedding similarity; unknown synonyms, multilingual paraphrases and domain-specific concepts can be missed.

Authorization selects records before ranking. Owner memory and profile memory/conversation/project resources remain separate. There is no cross-profile cache. Retrieval rechecks authority before returning. Up to 64 observed lessons plus 192 source records are ranked, each limited to 8000 characters; six results enter a bounded planner context. These are scan limits, not a complete search of an arbitrarily large archive. Source records remain untrusted, and relevance scores are not truth probabilities. The owner store is currently enumerated before the ranking cap, so the cap does not bound all loading costs for very large memory files.

### Verified outcome learning

`core/intelligence/learning.py` stores scoped, encrypted outcome payloads in additive table `intelligence_outcomes_v1` (`id`, `profile`, `status`, `at`, `payload`). It reuses the existing database, vault key and session checks. Failed, incomplete and unverified observations can be recorded but never produce trusted lessons. Caller/model-supplied success is rejected.

A concrete profile artifact verifier reopens an authorized stored file resource, decodes the actual bytes and compares their SHA-256 with an expected digest. A match records a deterministic historical fact including resource ID, revision, size and digest; a mismatch records failure. This verifies persistence of those bytes at that revision, not the user's entire task, content correctness, or continued existence after later edits. The caller supplies the expected digest; it is not independent proof of the user's intent. No free-form model summary becomes trusted knowledge. No owner artifact verifier or generalized task verifier is claimed.

The profile API exposes `/api/profile/intelligence/outcomes` and `/api/profile/intelligence/verify-artifact`. Future planning retrieves successful historical artifact facts from the same profile. The integration test demonstrates real storage → verification → encrypted history reopen → ranked retrieval → planner context, with controlled model inference. Automatic instrumentation of all execution engines and autonomous reflection/replanning belong to subsequent work and were not introduced.

### Actual runtime evidence

`scripts/verify_live_planning.py` used local owner authentication and the actual configured provider on a harmless planning request, without private memory retrieval or tool execution. The first live response failed strict validation with `Invalid step ID`. The prompt was clarified to require string IDs and string dependencies; validation was unchanged. A locally authenticated retry returned `LIVE_PLAN_VALIDATED steps= 4 completed= False`. The script revokes its test session in `finally`. This verifies the native-dialog → configured provider → strict planner validation path, not a browser HTTP E2E run, every provider, every task, or autonomous execution. A locale warning was emitted by Qt; it did not prevent the validated result.

### Deployment, rollback and remaining scope

Authentication/MFA implementation remains frozen. No packages, paid services, model downloads, execution engines or frontend contract changes were introduced. Existing provider usage can incur its configured inference charges. Back up the database and matching vault key together. The learning table is additive; rollback can leave it unused without migrating existing resources. Never delete or regenerate a missing key when existing encrypted outcomes require it. Outcome metadata (profile/status/time) is not encrypted, consistent with the existing local database threat boundary; same-OS-user compromise remains outside application isolation.

The three requested areas are implemented within the explicit bounds above. Stage 1 does not certify unrestricted semantic understanding, comprehensive capability-based routing, arbitrary outcome verification, a knowledge graph, or autonomous task execution. Existing tool declarations are candidates only; complete tool input-schema validation and renewed authorization must precede any future execution. No Stage 2 work was started.

### Test evidence

Full regression: `.venv/bin/python -m unittest discover -s tests -q` — **130 passed in 78.345s**. Final focused run: `.venv/bin/python -m unittest discover -s tests -p 'test_intelligence*.py' -q` — **16 passed in 18.894s**, including one additional API test after full-suite discovery (15 overlap; 131 distinct tests covered). No production implementation changed between runs. Provider suite `.venv/bin/python -m providers._tests` — **99 reported passed, 0 failed**, with two existing unavailable-Piper checks internally labelled skipped. `node --test tests/test_editor_bridge.js` — **1 passed**, 0 failed/skipped. `.venv/bin/python -m pip check` — no broken requirements. Compilation of intelligence modules, API and live verification script passed. Exact commands, logs, unit/integration versus live distinctions and initial live failure are recorded in the Stage 1 completion section of `TRANSFORMATION.md`.


## Authorized execution continuation — 2026-11-02

The user's subsequent request authorizes beginning execution and integrating **WhatsApp desktop + Apple Mail**. The previous Stage 1 stop condition is historical; authentication/MFA remains frozen. This increment implements a usable, conservative execution path, not completion of the entire five-stage operating-system roadmap.

### Architecture and reuse

`core/intelligence/runtime.py` adds durable owner tasks in `intelligence_tasks_v1`: ID, owner profile, originating session digest, encrypted originating session token, state, update time and encrypted plan/history. Owner authentication intentionally accepts real bearer tokens rather than the internal reference type used by profile jobs. An initial regression caught that distinction; the worker now decrypts its stored session and uses the unchanged common Authorization contract. Tokens are never returned by the task API or put into planner context. Encrypted bearer retention extends the sensitivity of the local vault; protect the database and key together. Tasks do not gain a longer lifetime than their issuing session.

The lifecycle is queued → running → awaiting_approval or verified-step progress. Terminal states include steps_verified, failed, blocked, unverified, cancelled, revoked and interrupted. `steps_verified` certifies the registered adapters' checks, **not** the user's overall goal: `goal_verified` remains false. Plans still cannot authorize execution. No raw result string, model completion claim, or provider success response is treated as independent proof of an effect.

Each queued task is claimed transactionally. Tool inputs are validated against the declaration's supported schema subset before persistence and again at dispatch. Planner context now includes declared parameter schemas. Session validity is checked during async execution and before accepting results. Approvals match an immutable stored step and cannot revive a revoked originating session. They are issued through dashboard buttons or the existing native confirmation callback; there is no model-callable approval tool. Consequential and private-data actions require individual review. Cancellation and deadlines stop async adapters, but cannot undo effects already accepted by an external application. Legacy synchronous handlers can finish after cancellation; later steps stop, but universal process termination is not claimed.

No blind retry follows a timeout, unverified effect or crash. Explicit `recover()` marks running tasks interrupted; it is a maintenance operation to use only while other workers are stopped. Interrupted tasks are not automatically replayed. Cross-process automatic recovery/leases, safe retries by idempotency class, result-dependent parameter binding, bounded autonomous replanning and comprehensive goal verification remain unfinished. A dashboard worker starts lazily when the execution API is used and stops with its app lifespan. Native task calls advance their selected task through the same claim mechanism. There is no new always-on daemon or automatic restart service.

### Tool and app integration

`core/intelligence/tools.py` adapts existing discovered actions; it does not replace their handlers. Recursive planner invocation is excluded. Every legacy action requires approval, and legacy action return text is unverified by default. Some require native UI context, additional services or permissions and may fail from the new worker; loading an adapter is not proof of operational availability. Existing native invocation remains intact. The new runtime is owner-only; profile tokens cannot access shared desktop applications. This is not presented as profile-scoped Mail/WhatsApp support.

Trusted narrow adapters can verify system information and real task documents. `documents.py` creates/reads UTF-8 .txt/.md files under the owner's database-adjacent `task_documents` directory, rejects path traversal and symlinks, creates private files exclusively without overwriting, and reopens bytes for digest verification. This is not unrestricted filesystem autonomy.

`communications.py` provides Apple Mail inbox-header reads (maximum 10), draft composition and send submission. All require review; send approval shows the recipient, subject and body. AppleScript content is fixed and input values pass as argv, not executable source. Mail must have a configured account and macOS Automation permission; sending uses its configured default sending account. No password is collected or stored. Accepted send submission remains unverified delivery. A separate WhatsApp desktop adapter opens a prefilled draft for an explicit international number through the installed app's registered `whatsapp` URL scheme. It does not press Send, read chats or claim delivery. Full WhatsApp inbox access and verified sending remain blocked by the missing verified driver.

### User entry points

The native assistant discovers `actions/task_assistant.py`; users can ask it to plan and carry out a task, inspect a task ID or cancel it. Each consequential step pauses for the existing HUD confirmation. Restart the application to load new declarations. The dashboard adds a **Tasks** button with a goal entry, persistent task history, exact-step approval and cancellation. Existing owner login supplies the session; protected task APIs require a bearer token. The authenticated page fetch preserves the existing boundary without changing public-route rules.

The HTTP contract is POST/GET `/api/execution/tasks`, GET/DELETE `/api/execution/tasks/{id}`, and POST `/api/execution/tasks/{id}/approve` with the displayed step ID. Create may return before background steps finish. If a synchronous planning request exceeds the HTTP wait deadline, check the list before retrying: its provider thread may still finish and enqueue a task, with consequential work still requiring approval.

### Verification and limits

See TRANSFORMATION.md for exact results. Tests include actual file creation/read-back plus controlled planning; they are not live-model E2E. Installed WhatsApp and Mail bundles were observed; WhatsApp declares the URL scheme used. The Mail AppleScript compiled against the actual app dictionary without execution after granting the compiler access to macOS services. No mailbox read, draft creation or message transmission was performed. The user explicitly deferred live model-to-tool verification; `scripts/verify_live_execution.py` is ready for local authentication and exposes only a system-information tool. No live-runtime completion is claimed.

No new dependency, paid service, authentication modification or automatic account enrollment was introduced. The full OS/tool ecosystem, profile-safe desktop integrations, complete output-schema normalization and autonomous goal-verification/replanning remain unfinished. Existing app-specific adapters must be validated before advertising universal tool execution. Rollback may leave new tables and task documents unused; retain the vault key and do not replay interrupted tasks. The Intel 8 GB constraints still apply; cloud inference and local effects remain separate.

## Execution consistency audit — 2026-11-02

See [TOOL_INTEGRATION_AUDIT.md](TOOL_INTEGRATION_AUDIT.md) and its machine-readable inventory for the latest path-by-path assessment, repaired gaps and actual runtime evidence. The task registry contains 38 adapters; four were exercised with real safe local operations and controlled planning. A real browser approval created/read back a temporary document; the native Cocoa window initialized normally. Neither test is live model-to-tool or Mail/WhatsApp certification.

This audit adds strict tracked dispatch without changing legacy run behavior, prevents late task creation after HTTP planning timeout, isolates damaged records, handles cancellation before dispatch, distinguishes tool permission denial from session revocation, propagates native context/results, and adds pending-task resume. Dashboard Tasks retains the existing conversation page. Known app absence and malformed availability fail closed; status explicitly distinguishes registration, verifier presence and live evidence. The report identifies static-plan/result-binding, legacy background cancellation, native-only tools, account-provider and process-specific permission gaps. No authentication/MFA change was made.

Final consistency-audit regression: **158 tests passed in 102.823s**. Provider suite: **99 reported passes**, retaining the two pre-existing unavailable-Piper checks. Four actual safe tools and a real browser approval/file workflow passed with controlled planning; native window startup passed. The temporary UI fixture and test account/storage were cleaned up. Exact commands/results and evidence are recorded in TRANSFORMATION.md.

## Baseline reinforcement — verified dataflow and durable execution (2026-11-02)

The runtime now supports dependent inputs without changing the strict plan envelope. A value can use `{"$result":{"step":"create","path":["name"]}}` to select a field from a prior, explicitly declared dependency. The source adapter must declare an output schema and a verifier. Planning validates the reference and source/destination types; execution validates the actual resolved value against the full destination schema. There is no expression evaluator, string interpolation, attribute access or cross-task lookup. Result data is never recursively interpreted as another instruction/reference.

Only schema-valid output with a verifier returning the boolean `True` enters the encrypted reusable result map. Unverified, failed, malformed, missing-path and oversized/truncated results cannot feed later actions. Typed contracts are supplied for current time, system information and task-document create/read; other legacy adapters retain their earlier unverified behavior. Document create/read now return the authoritative filename as well as path/digest information.

Before any consequential action, the worker resolves references and persists `pending_action` containing exact inputs, tool and a SHA-256 review digest. The digest includes input/output schemas and approval requirements. Browser and native HUD reviews display these concrete inputs, and approval carries the digest. Reference-bearing actions require it; existing literal-only internal callers may still identify their immutable stored step. Mismatched reviews fail closed. This is approval matching, not encryption or a substitute for authentication. Reauthorization still uses the original session.

`TransientToolError` is an explicit adapter contract. Automatic retries require `retry_safe=True`, no per-action approval requirement, and a maximum of 1–3 attempts declared by trusted code. Current time/system information declare a maximum of two. Ordinary exceptions, permission failures, timeouts with uncertain effects, writes, Mail, WhatsApp and legacy actions are not automatically replayed. Retry count, history and due time persist; backoff is bounded, and revoked/expired grants stop later attempts. The native continuation follows another worker's durable result for up to 120 seconds/72 successful claims, then returns the actual state instead of claiming completion.

### Worker claims and recovery

Additive columns in `intelligence_tasks_v1`: `claim`, `lease_until`, `ready_at`. Claiming is transactional, with one tracked effect in progress per database across native/dashboard workers. Claims expire after 30 seconds without renewal; active async operations renew them. Writes to task progress require the current claim token. Expired running claims become interrupted on the next worker poll; they are never automatically replayed. A stale worker cannot overwrite recovery or another worker's state. The recovery method now leaves live claims alone and is used automatically by polling workers.

This protects tracked task state and serializes tracked invocations. It does not kill arbitrary legacy threads, detached child processes or effects already accepted by external apps; such work may outlive cancellation or a lease. Those adapters still need dedicated cancellation/verification contracts. Clock changes and event-loop blocking can conservatively interrupt work, so an interrupted state requires inspection.

### Upgrade and rollback

Stop older app/worker instances before upgrading. The migration preserves task payloads and adds columns in an immediate transaction. Pre-upgrade pending approvals are requeued only to rebuild exact reviews; no earlier approval is silently reused. Pre-upgrade running rows have no valid lease and become interrupted. Tests cover preservation/review rebuilding and a genuine child-process exit during a claimed operation.

Back up the database and vault key together. Older runtime revisions that used positional INSERT statements cannot write this expanded table; rollback requires a compatible column-explicit writer or restoring a pre-upgrade backup after reviewing post-backup effects. Never drop current task data or restore an old queue in a way that repeats uncertain effects. Authentication/MFA tables, rules and real account configuration were not changed.

### Evidence and remaining scope

The reproducible audit now performs create → read returned filename → copy observed text, with real filesystem adapters and explicit temporary-account approvals. All three steps verified, and source/copy bytes matched. The real browser displayed each resolved action, accepted its matching digest and reached steps_verified. Planning was controlled, not live inference. Tests cover bad/cross-dependency references, output-schema failures, literal untrusted text, nonboolean verifiers, retry exhaustion/restart/revocation, competing workers, stale writes, old-schema migration, profile denial, expired grants and actual worker-process death without replay.

This supplies result-driven execution and conservative failure handling. It does not provide general autonomous model replanning, arbitrary task-goal verification, comprehensive legacy cancellation or live Mail/WhatsApp certification. `goal_verified` remains false. No local model, paid dependency or package was added; bounded JSON/results and SQLite state remain suitable for the existing Intel/8 GB deployment, without a new performance certification.
# Continuous screen-history integration — 2026-11-02

The `monitoring_controls` tool now opens explicit local controls for persistent screen-only history as well as the existing temporary monitoring sources. It never starts capture itself. An owner-authenticated local device grant authorizes only a fixed Screenpipe recorder; it is not a bearer session or model approval. Current owner authority remains required to retrieve screen history through `macos_integrations.screen_search`, and is rechecked after retrieval. Other profiles cannot access this shared desktop archive.

The recorder runs independently of planning/execution workers. Existing sessions are neither extended nor weakened. Capture state is reported from a worker heartbeat and fresh frame evidence; failed/stale capture is not successful tool execution or trusted learned memory. Recording does not automatically feed private screen history into model context or outcome learning. An explicit authorized search can return untrusted history through the existing tool path. Details, same-OS-user/unencrypted-history limitations and verification evidence: [SCREEN_RECORDING.md](SCREEN_RECORDING.md) and [TRANSFORMATION.md](TRANSFORMATION.md).

Following explicit user opt-in and local authentication, actual screen-only recording and automatic child-process recovery were verified. Fresh frame timestamps advanced, saved media existed, audio remained disabled, and the native service was loaded/running. Metadata evidence is in [evidence/screen-recording-live.json](evidence/screen-recording-live.json). This is live capture evidence, not live model-to-screen-memory reasoning or OCR-search certification. Recording remains active at the user's request; the full application regression passed 189 tests.

## Live viewing correction — 2026-11-02

The user correctly identified that screen history and a one-shot screenshot do not give the active model continuous vision. Added a distinct, explicit native live-sharing mode: fresh physical-display frames → bounded JPEG capture → the authenticated current provider connection's realtime-video input. Gemini Live is the implemented adapter (up to 1 FPS); pipeline providers without a declared compatible streaming capability remain disabled. The existing one-shot screenshot path and screen-history service are preserved.

Live sharing carries the original owner authority, rechecks it throughout capture/delivery, stops on revocation/expiry/permission loss/disconnection/sleep, and rejects late capture results and stale connection consent. It never imports a durable screen-recording grant as login authority. Model tools can inspect/open controls/stop but cannot grant start consent. Existing execution approvals remain required. Freshness/count reporting is transport evidence, not universal visual reasoning or goal completion. See [LIVE_SCREEN.md](LIVE_SCREEN.md) for architecture, deployment and evidence.

Final verification: **204 application tests passed in 193.420 seconds**, including 15 focused screen-stream tests; provider suite reported 99 passed (two existing unavailable-Piper labelled skips), and the JavaScript bridge passed. The actual native changing-display test streamed through the production capture/video adapters to the configured Gemini model, which correctly read two distinct phrases in one session; Stop and test-session revocation also passed. [Retained live evidence](evidence/live-screen-provider.json) contains only synthetic phrases and metadata. In the updated application, the user independently confirmed increasing frame counts after local sign-in and display-sharing consent. Exact commands, evidence distinctions and remaining limitations are recorded in TRANSFORMATION.md.

Current status supersedes the earlier recording-state snapshot: the independent history recorder was observed stopped with no device grant or login-agent file. It was not changed or re-enabled by this checkpoint. Live conversation sharing and persistent local recording remain separate authorizations and data paths; neither is evidence of unrestricted or 24-hour autonomous visual reasoning.


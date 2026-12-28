# Zorvex transformation assessment

Assessment date: 2026-11-01. Owner: Zenith. Organization: AURVYN.

## Scope and evidence

The supplied workspace is already extracted; no ZIP was supplied. This is an initial repository assessment, not a completed exhaustive audit or release certification. Inventoried application directories and parsed 100 Python modules (30,896 lines excluding main.py and ui.py). Inspected startup, provider contracts, capability detection, memory storage, confirmation gating, and dashboard security paths. Bundled third-party binaries, every action implementation, private recordings, credentials, and production data have not been exhaustively inspected. Private data was not printed. Phase 0 remains open.

Existing baseline: `.venv/bin/python -m unittest discover -s tests -q` ran 67 tests: 65 passed, one failure, one error. PDF test lacks pypdf; editor navigation expects /var while implementation resolves /private/var. Startup import (`.venv/bin/python -c 'import main'`) passed. Full interactive launch, microphone, external providers, network pairing, and actual computer actions remain unverified. Tests use mocks and temporary stores; passing tests do not certify hardware functionality.

## Existing architecture and functionality inventory

| Area | Existing implementation | Assessment |
| --- | --- | --- |
| Core | main.py, asyncio live session and Qt UI thread | Large orchestration module, macOS startup guard |
| Interface | ui.py, avatar, workspace widgets; dashboard static HTML | Native desktop plus browser companion, not native mobile |
| Intelligence | Gemini Live; providers/base.py, registry, engine_pipeline, llm_auto | Reusable provider contracts adapting to Live-shaped events |
| Voice | audio devices, echo guard, barge-in, STT/TTS providers, wake word | Implementations present; real latency and interruption unverified |
| Memory | long_term.json; history.sqlite3; vault.py | Split stores; history encryption exists, long-term JSON reads plaintext |
| Automation | action discovery, TOOL contracts, plugins, confirm and undo | Broad real integrations; permissions need centralized review |
| Knowledge | web search, document/PDF processing | Provider and dependency-dependent; citation accuracy unverified |
| Monitoring | proactive engine, background monitors, reminders | Existing scheduling paths; availability and persistence need validation |
| Devices | dashboard pairing, bearer sessions, WebSockets | Pairing is not an owner/profile authorization system |
| Integrations | macOS accessibility, Apple tools, VS Code, browser, optional bundled tools | Strong host coupling; each adapter needs capability contracts |
| Identity | Prompt/configuration identity and dashboard pairing | No verified unified owner login, role isolation, or recovery |
| Synchronization | Remote dashboard access | No verified replicated memory, offline queue, or conflict protocol |

## Critical weaknesses and privacy assessment

1. main.py rejects non-macOS hosts. Removing that guard alone would misrepresent platform support.
2. UI and orchestration are large coupled modules. Extract services behind existing call sites incrementally.
3. Long-term memory and history have different storage/security models. Owner-private retrieval needs an authenticated principal at every boundary, not a prompt instruction.
4. Local vault key is stored beside encrypted data. It protects casual inspection, not compromise of the user's filesystem. OS key-store wrapping and encrypted backup/recovery require explicit design.
5. Dashboard startup calls firewall configuration automatically. This can change host security settings; replace with explicit local authorization before enabling remote exposure. No firewall changes were performed during this work.
6. Dashboard bearer and remembered-device state live in process memory. Ownership, profile roles, device-specific revocation, replay controls and established WebSocket reauthorization require review before remote use is certified.
7. A plaintext API configuration path exists. Contents were not disclosed; secret-store migration must preserve existing credentials without printing them.
8. Existing confirmation gate is UI-issued and reusable. Coverage across filesystem, terminal, messaging, plugins and remote requests needs audit; model-controlled arguments must never grant authority.
9. Dependencies are loosely constrained and optional packages vary. No reproducible, validated multi-platform installation matrix yet.
10. Permission probe failures previously left desktop capabilities enabled. Fixed in this increment with fail-closed defaults and atomic validation of boolean probe results.

## Target architecture and migration decision

Preserve Python, Qt, provider adapters, action contracts and working desktop integrations. Introduce a headless application service layer shared by the native UI and authenticated companion API. Do not build a second independent backend database.

Core owns lifecycle and request context. Identity authenticates principals; Security authorizes resource operations and issues narrowly scoped approvals. Intelligence uses existing provider adapters. Personality builds configurable style separately from immutable owner identity. Memory owns versioned records and Life Graph edges. Voice owns stream lifecycle and interruptions. Automation plans, authorizes, executes and verifies registered tools. Device Runtime reports probed capabilities and platform adapters. Synchronization transports authorized versioned changes. Knowledge stores provenance and citations. Integration Layer owns external connectors. Interface consumes service state. Monitoring owns durable jobs, heartbeat state and quiet-hour policy.

Every service call carries principal, device, correlation ID and deadline. Every tool result records actual status (success, failure, partial, unavailable), evidence and audit ID. External content is data, never an authority source. Prompts cannot override permissions.

Evolve existing SQLite history into the canonical transactional store using numbered migrations, backups and rollback rehearsals. Import legacy JSON only after validation and owner approval for any destructive operation; retain source files until migration is verified. Encrypt sensitive payloads; keep search indexes within the same privacy boundary. Add profile-scoped reads and versioned graph edges before semantic retrieval. Do not silently infer that a speaker is Zenith.

Installed mode uses platform adapters. Portable mode uses explicit launchers and portable data locations with host permission setup; it is not bootable. A Linux boot image is a separate milestone requiring drivers, signed updates, storage recovery and hardware certification. Browser companions are the initial mobile/TV access path.

## Phased implementation and acceptance gates

| Phase | Deliverable | Required validation |
| --- | --- | --- |
| 0 | Complete source/action/dependency audit; reproducible baseline | Interactive launch, provider tests, JS tests, documented failures |
| 1 | Service contracts and migration ADRs | Existing desktop workflows remain operational |
| 2 | Zenith bootstrap, modern password hash, sessions, roles, recovery, devices | Guest denial, expiry, logout, revocation, recovery and lockout tests |
| 3 | Unified encrypted memory, graph, versions and export | Restart, correction, deletion, backup restoration and isolation tests |
| 4 | Personality configuration independent of identity | Language/style tests and immutable ownership checks |
| 5 | Voice stream lifecycle and capability fallback | Physical microphone, speaker, interruption and multilingual trials |
| 6 | Central authorized tool execution | Approval forgery, injection, traversal and result-verification tests |
| 7 | Headless runtime plus supported host adapters | macOS/Windows/Linux installation and capability matrix |
| 8 | Authenticated synchronization with offline queue | Two-device pairing, conflict, restart and revocation tests |
| 9 | Research provenance and document pipeline | Real source/citation checks and malformed document tests |
| 10 | Durable monitoring and quiet hours | Offline, missed-job, restart and notification tests |
| 11 | UI bound to real services | Accessibility, responsive browser and end-to-end workflow tests |
| 12 | Security hardening and secure updates | Threat-model review, dependency checks, recovery drills |
| 13 | Performance budgets | Measured latency, CPU and memory on representative devices |
| 14 | Release validation | All user acceptance criteria demonstrated on supported devices |

Security boundaries apply throughout; phase 12 is not permission to defer authentication. No phase is marked complete here.

## Dependencies and compatibility

Existing virtual environment uses Python 3.14. Qt, sounddevice/PortAudio, Google SDK, FastAPI/uvicorn and cryptography are existing integration surfaces. Optional STT/TTS models, PDF libraries, browser tooling, native accessibility frameworks and vendor credentials require separate verification. pypdf is missing from this environment. Dependency resolution and upstream support have not been externally verified. Avoid indiscriminate upgrades; build a lock from a clean tested installation and validate per OS. No new dependency was added for this increment.

Achievable in software: authenticated profiles, durable authorized memory, personality settings, explicit approvals, verifiable tool results, audit logs, browser companions and synchronization protocol. Hardware/service dependent: low-latency local models, microphone echo handling, biometrics, wake word, host accessibility, smart-device APIs and always-on execution. Native iOS background operation, TV installation and secure boot cannot be promised from desktop code. Offline operation needs installed local models and cannot provide live web results.

## Implemented increment

core/platform_support.py now defaults capabilities to false and validates the entire permission snapshot before publishing it. Unsupported hosts, exceptions, incomplete snapshots and non-boolean values remain unavailable. Valid mixed permissions remain accurately represented. Five regression tests pass in tests/test_platform_support.py. This reports capability honestly; it is not a substitute for authorization at tool execution.

Next engineering work: finish phase 0, resolve baseline test/dependency issues, remove automatic firewall mutation behind explicit authorization, then implement and integrate identity before exposing private memory through additional interfaces.

# Checkpoint 01 — stabilization and verification

Date: 2026-11-01. This checkpoint supersedes the initial baseline results above. **Automated baseline passes; live desktop acceptance remains blocked/unverified.** No next transformation phase was started.

## Root causes and minimal changes

- Editor navigation failure was a test portability defect, not an application defect. `core/editor_bridge.py:open_path` deliberately calls `resolve(strict=True)`. On this Mac, temporary paths under `/var` canonicalize to `/private/var`. The test expected the unresolved spelling. Updated only the expected path to `path.resolve(strict=True)`; it still asserts the exact argument vector, spaces, line number and `--goto` flags. No assertion removed or relaxed.
- PDF error was a dependency declaration defect plus an incomplete environment: `office_documents` imports `pypdf`, but requirements only declared the distinct `PyPDF2` package. Added and installed `pypdf==6.21.4`. Initial download failed because restricted network DNS was unavailable; authorized installation outside that restriction succeeded. PDF order/bounds tests now pass unchanged.
- Capability status defaults remain denied. Complete boolean snapshots are validated before publishing flags. Added denied, null, missing-field, non-boolean and missing-framework coverage.
- Found an additional execution-boundary defect: `computer_control` used truthiness for permission values, allowing malformed strings or integer 1 to pass. Changed both accessibility and screen-recording checks to require literal `True`. Regression tests prove denied, malformed, unavailable and throwing probes do not invoke `_computer_control`. Exceptions return failed outcomes. No broad tool authorization redesign was attempted.
- Unsupported-host capability reporting remains disabled. This does not certify every legacy automation path: some retain platform-specific behavior outside this reporter. The reporter supplies model/UI information, not a global authorization boundary.

## Exact validation commands and results

Run from the repository root:

```sh
.venv/bin/python -m pip install pypdf
.venv/bin/python -m unittest discover -s tests -q
.venv/bin/python -m providers._tests
node --test tests/test_editor_bridge.js
.venv/bin/python -m pip check
.venv/bin/python -m pip freeze --all > docs/architecture/checkpoint-01-environment.txt
.venv/bin/python -u main.py
```

- Main suite: **74 tests passed**, exit 0. No skips introduced.
- Providers: initial run failed binding its localhost mock HTTP server (`PermissionError: Operation not permitted`). Authorized rerun with local socket access: **99 reported passed, 0 failed**, exit 0. The existing suite labels two unavailable Piper checks as `PASS ... (skipped)`; these are **not verified Piper functionality**. Printed connection-error tracebacks exercise intentional failure scenarios. Providers use mock services and do not establish real cloud or physical audio operation.
- JavaScript bridge: **1 test file passed**, exit 0; harness reports execution, output, exit codes, duplicate delivery, tokens, workspace trust, timeout and cancellation checks.
- `pip check`: no broken installed requirements. This checks installed metadata, not availability of every optional feature.
- Environment snapshot records exact installed distributions. It is a reproduction aid for this Python 3.14/macOS environment, **not a portable lock or a verified clean-install build**. Fresh installation and Windows/Linux validation remain outstanding.

## Actual runtime observations

`main.py` was actually launched, not merely imported. It aborted with exit 134 during native Qt startup, after pasteboard creation errors and invalid macOS `hiservices-xpcservice` connections. Evidence is consistent with restricted desktop-service access; an unrestricted native launch has not isolated the cause, so this is not claimed to be a proven application defect. Full frontend/backend startup, provider connection and voice were not verified by that launch.

A separate frontend initialization/event-loop check succeeded using the real UI in offscreen mode:

```sh
QT_QPA_PLATFORM=offscreen .venv/bin/python -u - <<'PY'
from PyQt6.QtCore import QTimer
from ui import ZorvexUI
from core.platform_support import detect
ui = ZorvexUI('face.png')
print('UI constructed; capability snapshot:', detect())
QTimer.singleShot(2000, ui._app.quit)
ui.root.mainloop()
print('UI event loop exited normally')
PY
```

The UI constructed and event loop exited normally. The actual macOS probe returned accessibility=false, screen_recording=false, focus=false with permission guidance. No permission was granted and no privileged input action was performed. Offscreen rendering is not verification of visible layout, native interaction, microphone or speakers. Runtime warnings: non-UTF-8 process locale (Qt selected UTF-8), deprecated pynvml and unavailable preferred stereo-channel properties.

Dashboard backend initialization and route smoke check:

```sh
.venv/bin/python - <<'PY'
from fastapi.testclient import TestClient
from dashboard.server import DashboardServer
server = DashboardServer()
with TestClient(server.app) as client:
    assert client.get('/').status_code == 200
    assert client.post('/api/command', json={'text':'verification only'}).status_code == 401
    assert client.post('/api/revoke-devices').status_code == 401
print('Dashboard initialized; root served; unauthenticated command and revocation rejected')
PY
```

This uses the real in-process ASGI app; it does not call `serve`, expose network ports or modify firewall settings. It does not establish working LAN pairing, TLS, WebSockets or an active assistant backend. Starlette emitted a TestClient/httpx deprecation warning.

## Security review: confirmed gaps and corrections

- **Transport correction:** the module introduction claims mandatory TLS, but `_ssl_enabled()` and serving logic make HTTPS opt-in. Plain HTTP and plaintext commands are supported. Do not rely on the earlier introductory statement as evidence of transport protection.
- **Session revocation gap:** `/ws` validates tokens at connection time but does not revalidate each received command. Clearing token dictionaries does not close established sockets. Remote revocation/expiry cannot currently be certified. Phone audio and all long-lived channels require the same review.
- **Role boundary gap:** revoke-devices checks a bearer session, not an owner/admin role. A paired client is not a verified Zenith principal. Unified owner authentication, recovery, role-scoped sessions and guest isolation remain unimplemented/unverified.
- **Host security mutation:** `serve()` invokes automatic firewall configuration. This requires explicit authorization design. We did not invoke that path or change host security settings. A fully unrestricted launch must account for this side effect before testing remote service startup.
- **Local protection:** encrypted history uses a neighboring key; plaintext long-term JSON and configuration storage remain separate protection concerns. No secrets were printed, migrated or changed. Keychain integration, encrypted recovery and scoped memory access remain outstanding.
- **Sync:** browser remote control is not authorized memory synchronization. Device identities, replay protection, per-device revocation, versioned conflict handling and offline queues are future work, not present capabilities.
- **Prompt versus authorization:** ownership prose is not access control. UI confirmation and OS permission checks are useful existing controls, but universal least-privilege enforcement has not been demonstrated.

## Compatibility, blockers and next step

macOS-only startup and PyObjC/native desktop adapters remain. No Windows/Linux execution was attempted; dependency wheels, OS-specific permission APIs and UI/audio integration need separate validation. Physical audio, TCC permissions, local model assets, live provider access, visible frontend behavior and multi-device pairing remain unverified. Piper was absent in the provider suite.

Checkpoint result: the two original baseline problems are resolved without weakening tests; permission reporting and the audited input-dispatch boundary have regression coverage. Complete live operation and release readiness are **not** established. Finish native runtime verification in an authorized desktop session, with firewall startup behavior controlled, before treating stabilization as fully accepted. Recommended next implementation work, after checkpoint review: secure remote transport/session enforcement and explicit firewall authorization, followed by unified owner authentication and profile isolation. Do not add synchronization or expose more private memory before those boundaries exist.

# Checkpoint 02 — security and native runtime gate (implementation record)

Native diagnosis: the original crash report identifies SIGABRT in `_RegisterApplication` → `GetCurrentProcess` → AppKit menu-bar/context initialization → `NSApplication.sharedApplication` → Qt platform integration → QApplication. A minimal QApplication-only process reproduced exit 134 under restricted desktop-service access, without loading Zorvex code. The actual native Zorvex frontend then opened (`isVisible=True`) and ran its event loop successfully outside that restriction. This establishes an environmental desktop-service restriction, not a need to replace Qt. Actual permission state in that run: Accessibility denied, Screen Recording allowed. No permissions were modified. Repeatable native check: `.venv/bin/python scripts/verify_native_runtime.py` in an authorized desktop session; it asserts the Cocoa backend and visible window. This does not start cloud/audio/network services.

Security implementation in progress: a single Zenith identity and durable hashed sessions share the existing history SQLite database using additive, versioned tables. Local enrollment is explicit; no password is supplied by the application. Dashboard pairing/remembered-device routes no longer grant authority. Owner login protects both native startup and the companion perimeter. Non-owner access is denied rather than routed into shared private stores. True separate profile stores and resource-level authorization remain unfinished; owner-only operation is not equivalent to full multi-profile isolation.

## Implemented security behavior

- `core/owner_auth.py`: one authoritative `zenith` row; enrollment cannot overwrite it. Scrypt uses N=131072, r=8, p=1, a random 32-byte salt and a 32-byte derived key. Passwords are length bounded, never stored plaintext, and compared with a constant-time comparison. Five failures lock login for five minutes; persistent account throttling complements HTTP client throttling. The 14-character minimum is enforced on enrollment.
- Sessions use random 256-bit bearer secrets; only SHA-256 digests are stored. Maximum lifetime is one hour. Logout revokes one session; revoke-all revokes every session including the caller. State survives restart. Auth tables are additive `*_v1` tables in history.sqlite3; no existing records are migrated or deleted. New database files are created mode 0600, and existing database permissions are tightened. This is filesystem protection, not encrypted full-database storage or protection from a process running as the same OS user.
- `main.py`: requires owner password before constructing the main workspace or starting the assistant worker. Cancelling/failed authentication starts no assistant. A timer ends the native app when its session expires or is revoked; exiting revokes that session. This is an unlocked owner session, not reliable speaker identification, and a nearby speaker is not individually authenticated.
- Dashboard password login uses `/api/owner-login`; UI uses the same identity store. No insecure bootstrap HTTP route, default password or automatically generated owner password exists. Old PIN/QR auto-login/device-token routes no longer authenticate. The remote QR now points to the owner login page. This intentionally invalidates the previous insecure pairing workflow; trusted-device enrollment remains future work.
- All nonpublic dashboard routes are protected by the owner boundary. Existing private file listings/downloads, uploads, wake and command operations require a valid owner session. The shared command channel cannot be entered with a guest/family identity or a forged profile header. These tests prove denial at the perimeter; they do **not** prove row-level separation between two authenticated profiles, because those profiles/stores are not implemented.
- Both command and audio WebSockets require a valid session. Validation occurs on receives and sends, and an independent 100ms watcher terminates idle revoked/expired connections. Reconnection with the old token fails. Queued remote commands/audio carry session tokens; the relay rechecks validity before forwarding. Already-executing external operations are not rolled back by revocation.
- Production mode is default and requires HTTPS/WSS. `serve()` requires certificate and key files, rejects missing TLS configuration, disables proxy-header trust and has no HTTP fallback or automatic firewall mutation. It binds loopback by default. Explicit development mode permits HTTP only with a loopback bind; arbitrary bind addresses are rejected in development. TLS errors from uvicorn still fail startup. No production certificate or host firewall change was performed.
- Uploads now use exclusive file creation, avoiding overwrite/following a pre-existing dangling symlink. Download symlinks/paths outside the upload directory are rejected; listings omit symlinks. A pre-existing socket leak in local-IP discovery, exposed by the new tests, was fixed using a context manager.

## Setup and deployment contract

The owner must choose the real password locally; it has not been invented or enrolled during this task:

```sh
.venv/bin/python -m core.owner_auth
.venv/bin/python main.py
```

Existing enrollment cannot be overwritten by rerunning the command. No recovery/reset shortcut is implemented. Keep a protected backup; a designed recovery mechanism remains required before release. No MFA/biometric integration is claimed.

Production: leave `ZORVEX_DEPLOYMENT` unset or set it to `production`; provision a certificate and private key at `config/certs/zorvex.crt` and `config/certs/zorvex.key` with restricted key permissions. To expose the server deliberately, set `ZORVEX_BIND_HOST` to the intended interface (for example `0.0.0.0`); clients must trust the configured certificate. HTTP proxy termination is not supported by this deployment contract. Development only:

```sh
ZORVEX_DEPLOYMENT=development ZORVEX_BIND_HOST=127.0.0.1 .venv/bin/python main.py
```

Development retains owner authentication and is not a remote production option. Browser sessions are held in sessionStorage; tokens used in WebSocket/download URLs remain a logging exposure consideration. Do not publish request URLs containing bearer tokens. Production log redaction and stronger browser token handling remain security follow-up work.

## Test and runtime evidence

Exact commands:

```sh
.venv/bin/python -m unittest discover -s tests -q
.venv/bin/python -m providers._tests
node --test tests/test_editor_bridge.js
.venv/bin/python -m pip check
.venv/bin/python -m py_compile main.py ui.py core/owner_auth.py dashboard/security.py dashboard/server.py
.venv/bin/python scripts/verify_native_runtime.py
```

The security tests use temporary databases and the real FastAPI/ASGI boundary with HTTPS/WSS scopes. They cover duplicate-owner prevention, wrong passwords/lockout, hashed persistence across instances, expiry, logout/global revocation, disabled legacy pairing, denied non-owner resource/automation requests, session-tagged command queues, production HTTP refusal, insecure development binding refusal, missing production TLS files, both socket revocation/reconnection paths, idle expiry, forged sessions and escaping file symlinks. The native check is a separate real Cocoa run, not a mocked test and not offscreen.

Native frontend successfully ran twice with desktop-service access, both times reporting Accessibility=false and Screen Recording=true. These results establish native window/event-loop initialization only. No real password was enrolled; the full authenticated voice/provider/automation session was not started. Therefore authenticated end-to-end desktop operation, real LAN HTTPS/WSS, and remote-device behavior remain unverified.

## Unresolved acceptance items and security findings

**Checkpoint gate remains partially unmet.** Resource-level profile isolation is not implemented. Memory JSON, tasks, projects and local action modules remain legacy owner stores, and direct internal calls do not carry principal contexts. The new boundary denies non-owner access rather than inventing segregated guest data. A full review/migration of those call sites is needed before family/guest profiles can be enabled. The assistant's authenticated owner session still has broad desktop authority, subject to existing confirmations and OS permissions; it is not per-tool least privilege.

Owner login is not MFA, recovery, OS-keychain integration or cross-device identity synchronization. Persistent login lockout can be abused for denial of service; administrative recovery and rate-limit tuning need design. Long-term memory/configuration encryption remains unfinished. SQLite tables are versioned additively but there is not yet a general migration runner. Production certificate provisioning and deployment on Windows/Linux remain unverified. Native macOS must run within an authorized interactive desktop session; Accessibility denial continues to disable supported privileged control paths.

No unrelated features or subsequent transformation phase were started. Next work remains inside this gate: principal-aware service/resource boundaries and true profile storage isolation, recovery/MFA design, and a real enrolled-owner end-to-end session with explicit user-supplied credentials and appropriately configured TLS. The native startup issue itself needs an execution-environment correction, not a code bypass.

Final results for this checkpoint: **87 main tests passed** (22.314 seconds, exit 0); provider suite **99 reported passed, 0 failed** (exit 0, with the same two existing unavailable-Piper checks labelled skipped internally); JavaScript bridge **1 test file passed**, no skips/failures; `pip check` reported no broken requirements; compilation passed. Native Cocoa verification exited 0 twice. The final UI-only owner-login label/countdown adjustment was compilation-checked after these suite runs. Starlette TestClient/httpx and pynvml deprecation warnings remain; neither was suppressed. No new third-party dependency was added.

# Checkpoint 03 — profile isolation implementation record

The inspected legacy paths use owner-global JSON/configuration, shared SQLite tables and host filesystem paths. These cannot be exposed to guests by changing a frontend profile selector. Added a real isolated resource service and API in the canonical history database; legacy stores remain explicitly owner-only. No records or files were moved or deleted.

Ownership model: Zenith is the sole administrative identity. Profiles are owner-created UUID records, never administrative accounts. Owner-authenticated delegation issues a random hashed bearer bound to exactly one immutable profile, a read-only/read-write permission and the issuing owner session. Both parent and delegated sessions must remain valid. Disabling a profile or revoking/expiring its parent invalidates its sessions and active sockets. A profile cannot create profiles, issue sessions, revoke the owner's sessions, or enter owner command/audio/file endpoints. Profile IDs in request bodies/headers do not select authority.

Schema: additive `profiles_v1`, `profile_sessions_v1`, `profile_resources_v1` tables and profile/category index. Every new resource has a server-assigned ID, profile foreign ownership relationship enforced in service queries, category, encrypted payload and optimistic revision. Resource lookup/update/delete always includes the authenticated profile and category. Mutations revalidate session validity within an immediate transaction. No ambient/current-profile global variable is used, supporting concurrent sessions. IDs are opaque UUIDs, not user filesystem paths.

The resource service provides persistent encrypted records for memory, conversation, tasks, automation definitions, projects, generated artifacts, preferences and integration configuration. These are actual CRUD resources, **not evidence that a task runs, an integration connects, or legacy engines use this storage**. Binary file upload/download is implemented with encrypted storage, a 700000-byte upload limit and no host-path input. It cannot read owner uploads or another profile's files. Arbitrary host-file and desktop execution remain unavailable to delegated profiles.

## API and authorization contract

| Endpoint | Required authority | Behavior |
| --- | --- | --- |
| POST /api/profiles | Owner session | Creates profile from name; server generates ID |
| POST /api/profiles/{id}/sessions | Owner session | Issues profile delegation; `writable` defaults false |
| DELETE /api/profiles/{id} | Owner session | Disables profile and invalidates its sessions; retains data |
| POST /api/profile/logout | Profile session | Revokes that delegated session |
| GET/POST /api/profile/resources/{kind} | Profile session | Lists its resource IDs/revisions or creates encrypted payload |
| GET/PUT/DELETE /api/profile/resources/{kind}/{id} | Profile session | Reads/updates/deletes only its own resource; mutation requires current revision |
| POST /api/profile/files | Writable profile session | Stores raw binary upload encrypted |
| GET /api/profile/files/{id} | Profile session | Downloads only owned file bytes |
| WSS /ws/profile | Profile session | Reads own resource lists/records; rejects fields attempting profile switching |

HTTP sessions use `Authorization: Bearer ...`. The profile WebSocket currently uses a token query parameter like the existing owner sockets; log-redaction/token handling concerns from checkpoint 02 still apply. Administrative session issuance returns `Cache-Control: no-store`. Delegated sessions must be delivered over a trusted channel by the owner; this is explicit delegation, not independent profile password authentication or automatic identity recognition. There is no GUI profile selector yet. Profile tokens do not satisfy `OwnerAuth.valid` and cannot unlock native owner startup.

`POST` resource bodies use `payload`; updates use `payload` and `revision`; deletes use `revision`. Session scope, never a body/header profile ID, selects the row ownership. Unsupported resource categories fail. Payloads are capped at 1 MiB. Binary files are stored as encrypted base64 payloads, so the smaller binary cap accounts for encoding overhead. File names/paths are not used to resolve host filesystem access.

Profiles reference the immutable owner row; sessions reference profiles and issuing owner sessions; resources reference profiles. SQLite foreign-key enforcement is enabled on auth/service connections, with cascading deletion of delegated sessions when parent sessions are revoked. Admin mutations and resource operations revalidate authorization inside write transactions. Read-only permissions are immutable per session; changing a grant requires revocation and a new session. Existing owner sessions retain their prior format.

## Audit of legacy resources and execution boundaries

- `memory/history.py`, `memory/memory_manager.py`: existing history and long_term.json remain owner-only; no guest retrieval is wired to them. Profile memory/conversation use the new encrypted resource API. Legacy memory recall is not yet profile-aware.
- `actions/reminder.py`, `actions/background_monitor.py`, `actions/project_runner.py`: persisted jobs, host reminder scripts and monitor state remain owner-only. Profile tasks/automation records do not execute or schedule jobs. Enabling their execution requires a principal-carrying scheduler and isolated worker.
- `actions/projects.py`, `actions/modeling.py`: owner project tables/directories and model artifacts remain at existing locations. Profile project/artifact data is isolated through the new service; legacy generators are not exposed to delegates.
- `memory/config_manager.py`, provider configuration and connected integration actions: global configuration and credentials remain owner-only. Profile preference/integration configuration records are isolated and encrypted, but are not passed to live integrations. No shared provider secrets are returned by the profile API.
- Existing dashboard upload directory, owner command WebSocket and owner phone audio are inaccessible to profile sessions. Profile uploads use independent owned database records; file IDs cannot resolve arbitrary paths.
- The legacy action system still relies on an authenticated owner runtime and OS permissions rather than per-tool principals. It has not been certified safe for delegated execution. Nothing in this checkpoint routes profile requests through that shared owner session.

**Scope distinction:** genuine isolated data storage and API access now exist. Complete migration/integration of every legacy engine into a multi-profile runtime does not. This remains a material unmet part of the overall security-completion objective; do not enable guest voice, host automation or shared-model conversation context until principal propagation is implemented end to end.

## Recovery and optional MFA assessment

No reset endpoint, default password, security question or owner-identity replacement was added. Recovery should require a previously enrolled, offline high-entropy recovery secret (stored only as a verifier, single-use, with owner session invalidation), or a deliberately provisioned hardware-backed credential. Enrollment and recovery must prove existing owner authority, audit changes, and protect encrypted-data recovery separately from login recovery. A recovery mechanism must be tested for replay, concurrency, lockout and device revocation before release. Optional MFA should prefer verified platform/passkey credentials with explicit enrollment and removal authorization. Neither recovery nor MFA is implemented or claimed verified here. A database/key backup is disaster-recovery material, not an authentication bypass.

## Migration and rollback

This checkpoint adds tables; it does not import or duplicate legacy owner contents. New profiles start empty. Existing owner files, JSON, tasks, projects and configurations keep their authoritative owner-only boundary. Do not infer their ownership from a user-provided profile name. A later migration must explicitly map resources to authenticated profiles and verify every adapter before enabling profile execution.

Before deployment, stop writers and back up history.sqlite3 together with its matching vault key and legacy JSON/configuration. Restoring the database without its matching encryption key cannot recover ciphertext. No destructive migration was run. Downgrading code should leave the new tables/resources intact but will make them unavailable; disable the companion service during rollback because older builds may restore insecure pairing/transport behavior. Do not drop the new tables as a rollback shortcut. This is additive v1 schema initialization, not a general migration framework. Previously created copies of these table names with a different schema are not automatically upgraded.

## Verification commands and actual runtime scope

```sh
.venv/bin/python -m unittest discover -s tests -q
.venv/bin/python -m providers._tests
node --test tests/test_editor_bridge.js
.venv/bin/python -m pip check
.venv/bin/python -m py_compile core/profiles.py dashboard/profile_api.py dashboard/security.py core/owner_auth.py dashboard/server.py
.venv/bin/python scripts/verify_native_runtime.py
```

`tests/test_profiles.py` adds two real profile sessions and verifies every resource category against cross-profile read/update/delete, encrypted on-disk payloads, forged profile headers/body fields, read-only grants, optimistic revisions, concurrent sessions, non-owner admin denial, inaccessible owner files/tools/voice, active socket switching rejection, disable/revoke/expiry effects, binary file round trips/size limits and missing encryption-key fail-closed behavior. Temporary databases contain test-only credentials. Existing tests were not weakened or skipped.

The audio test authenticates a real ASGI WebSocket, sends PCM bytes, verifies exact bytes and session token in the backend queue, and verifies connection closure after owner revocation. Profile sessions cannot open the owner audio endpoint. This validates authorization and queue ingress, **not live speech recognition/synthesis**. The providers suite uses mock services. No user password was enrolled and no authenticated live provider session was started; microphone → cloud/local model → physical speaker operation remains blocked on a locally authenticated owner runtime and available configured voice services.

Native Cocoa verification passed again: real visible frontend, normal event-loop exit, Accessibility=false, Screen Recording=true. No OS permission changed. Production LAN TLS/WSS with a physical second device remains unverified. The new profile API was exercised in-process with HTTPS/WSS ASGI scopes, not represented as a network deployment test.

Final checkpoint results: **98 main tests passed** in 31.224 seconds (exit 0); provider suite **99 reported passed, 0 failed**, with the same two existing Piper checks unavailable/skipped internally; JavaScript bridge **1 test file passed**, no failures/skips; `pip check` found no broken requirements; compilation passed; native Cocoa runtime check exited 0. Starlette/httpx and pynvml deprecation warnings remain visible. No third-party dependency was added.

Checkpoint status: isolated profile data APIs and their security tests are implemented; full security completion is **not** claimed. Remaining blockers are principal-aware integration of legacy engines, independent profile authentication if desired beyond explicit delegation, recovery/MFA implementation, and authenticated live end-to-end voice/device verification. No unrelated feature development or later transformation phase was started.

# Checkpoint 04 — execution authorization and recovery work log

Inspected native runtime/tool dispatch, action registry, persistent command runner, owner/profile sessions, profile resource APIs, and ASGI authorization. The architecture still has legacy owner-context engines and independent host schedules; this is not an exhaustive certification of all integrations.

Added `core/authorization.py`: immutable bound principal (profile, admin, write permission), session token excluded from repr, checks against current durable session state, and a guarded async factory that rechecks on execution and cancels on revocation/expiry. Dashboard HTTP/WebSocket boundary uses this policy to distinguish owner and delegated profile endpoints. Native startup binds its authenticated owner token to this context; the full async runtime is guarded, and model tool dispatch rejects missing or revoked authority before recording/performing the request. Action registry calls made by that runtime recheck before and after handler execution and pass authority explicitly to capable handlers. Tool-request logs no longer print argument values, which may contain credentials or private content. Tool-result logging is still legacy and needs a separate sensitive-output review.

The tracked `project_runner` thread receives the same immutable bound authority, checks before launch and polls during subprocess execution. Revocation kills the tracked process group and records `revoked`. This does not undo prior effects or guarantee control of deliberately detached child processes. Legacy direct internal function calls remain trusted Python APIs; this is not an OS sandbox. Profile sessions are explicitly denied host command execution. This is an owner execution hardening change, **not profile-capable automation support**. Scheduled OS reminders, recurring monitors and other integration-specific background threads are not yet universally converted; do not claim every engine has adopted the contract.

Local recovery is implemented through `python -m core.owner_auth recovery-code` and `python -m core.owner_auth recover`. Issuance requires current password reauthentication. A random 256-bit code is shown once locally for offline storage; only its SHA-256 verifier and 30-day expiry are persisted. Rotation invalidates the previous code. Recovery consumes the code and replaces the password hash transactionally, preserves the immutable Zenith owner ID and data, clears login lockout, revokes all owner sessions and cascades delegated-session revocation. There is no HTTP reset endpoint, guessed default, security question or identity replacement. Neither real recovery codes nor passwords were generated/read for the user during automated tests.

Recovery threat model: possession of the offline code authorizes password replacement; protect it like an offline key. Code theft is account takeover risk until expiry/rotation. Random guessing is infeasible at 256-bit entropy; compare verifiers in constant time. Atomic consumption prevents replay and concurrent recovery. Local same-user filesystem compromise remains outside this application's protection boundary. Recovery restores authentication, not missing vault keys or encrypted data. Additive `owner_recovery_v1` and `auth_audit_v1` tables record verifier/expiry and nonsecret event names/times. Optional MFA is **not implemented**. Before adding a factor, recovery must explicitly preserve/verify or securely replace that factor; the present password-only recovery flow must not be reused as an MFA bypass. No MFA assurance is claimed.

Live voice preflight: database inspection found no enrolled owner; only credential presence (not content) was checked and a Gemini credential is configured. The user volunteered to authenticate and speak locally. Requested local enrollment via the existing hidden-input CLI; awaiting confirmation before native authenticated launch. No password is requested in chat.

## Checkpoint 04 live verification — completed with user participation

The user enrolled the owner locally using hidden-input prompts; no password entered chat. Launched the actual `main.py` with macOS desktop-service access after enrollment. User authenticated in the local dialog. Runtime reported Core Audio input/output devices and `[Zorvex] Connected.` The first spoken output concerned restored conversation context, so it was **not** counted as microphone verification. A second, new challenge was requested: “Zorvex, repeat exactly: purple pineapple.” The user explicitly confirmed hearing that phrase repeated aloud. This is a real user-observed microphone → configured live provider → speaker check, not simulated PCM or a mocked provider test. No quantitative latency/recognition-quality measurement was made; the phrase was not independently present in stdout, so audible correctness is attributed to the user's observation.

Then verified there was exactly one active owner session and revoked that test session transactionally. The launched process exited normally (exit 0), and a subsequent query showed zero active owner sessions. This establishes active native-session shutdown on revocation in this run. No unrelated sessions were revoked. Expiration and socket shutdown also have automated coverage, but this physical run tested revocation, not waiting an hour for natural expiry.

Production dashboard startup rejected missing TLS certificate/key with a RuntimeError and no HTTP fallback. Local voice continued successfully. This exposed a remaining diagnostics issue: the background dashboard task reports an unhandled task exception rather than presenting a clean service-start failure lifecycle. No remote network voice/HTTPS/WSS deployment success is claimed. No certificate or firewall configuration was changed.

## Exact test commands and results

```sh
.venv/bin/python -m unittest discover -s tests -q
.venv/bin/python -m providers._tests
node --test tests/test_editor_bridge.js
.venv/bin/python -m pip check
.venv/bin/python -m py_compile core/authorization.py core/owner_auth.py dashboard/security.py main.py core/action_loader.py actions/project_runner.py
.venv/bin/python -u main.py
```

- **105 main tests passed**, 39.337 seconds, exit 0. Existing tests were not weakened or skipped.
- Provider suite: **99 reported passed, 0 failed**, exit 0. Two pre-existing Piper checks remain internally labelled skipped/unavailable; real Piper functionality is not certified.
- JavaScript bridge: **1 test file passed**, no failure or skip.
- `pip check`: no broken installed requirements. Compilation passed.
- New tests cover immutable bound authority, write/admin denial, revocation cancellation of an active async operation, expired-session rejection, a **real sleeping subprocess terminated by revocation**, guest host-process denial, recovery reauthentication, hash-only code storage, invalid-code denial, single use, rotation, expiry, concurrent recovery and cascading session invalidation.
- Actual owner voice run and native revocation shutdown: passed as described above. Automated provider tests still use mock services; they are not the basis for the physical voice claim.

## Remaining scope and security limitations

**Checkpoint 04 is not fully complete.** One common bound-authority contract now protects the audited owner runtime, dispatch and tracked command worker, but every legacy engine is not integrated. In particular:

1. Profile voice requires independent per-profile model/provider contexts, memory selection, tool capabilities and output routing. Delegated profiles remain denied access to the shared owner voice session. This denial is not represented as profile voice support.
2. Remote owner commands admitted into the shared model conversation do not retain their individual originating session through every later generated tool call. The native owner runtime token guards execution, not a full per-turn provenance chain. Remote session revocation blocks ingress/queued forwarding, but cannot retract already-admitted model context.
3. OS-scheduled reminders, recurring monitors, integration-created jobs, arbitrary plugin threads and detached external processes do not all retain/check bound authority. Tracked command-process termination is verified; general cancellation of all effects is not.
4. Profile integration configuration resources are encrypted and scoped, but live adapters still use owner-global configuration. Per-profile credential resolution and authorization for every integration action remain unimplemented. No cross-profile integration execution is enabled.
5. Core Python functions called directly by trusted local code remain outside the new runtime dispatch boundary. Arbitrary same-user code can access local files/database keys; there is no OS-level execution isolation.
6. Recovery is functional and tested for password-only owner authentication. MFA/passkeys are not implemented. Any future factor requires a reviewed enrollment, recovery and removal flow; do not advertise MFA based on the recovery implementation.
7. Existing sessionStorage/query-string token exposure, full tool-result logging, TLS provisioning, centralized audit coverage and graceful dashboard startup-failure reporting remain hardening work.

Migration/rollback: recovery/audit tables are additive and preserve existing owner/profile identities and resource data. Recovery intentionally changes the credential verifier and revokes sessions only when the user invokes it with a valid code; no real recovery was performed during this checkpoint. Back up database and matching encryption keys together. A downgrade may ignore new recovery/audit tables but must not restore old password verifiers or revive revoked sessions; keep remote services disabled when rolling back to earlier security behavior. No new dependency was added.

Stopped within checkpoint scope. No unrelated features or later transformation phase were started. Completing the remaining items requires integrating principal and per-turn provenance into the legacy engines, not relabelling owner-only restrictions as multi-profile execution.

# Checkpoint 05 — profile voice, integrations, recurring research and optional MFA

## Architecture and implemented paths

Added `core/profile_integrations.py`: Gemini credentials live in `profile_gemini_v1`, encrypted with the existing vault and indexed by authoritative profile ID. A writable delegated session configures explicit text/live model names and a credential. There is no owner-config fallback, cross-profile lookup parameter or credential-read HTTP endpoint. Each provider call uses a newly constructed client and checks the bound authority before use and before returning output. Provider failures returned by the HTTP API are sanitized. Same-OS-user filesystem compromise remains outside this boundary.

`/api/profile/integrations/gemini` configures the integration; `/api/profile/integrations/gemini/generate` performs an actual Gemini text request. `/ws/profile-voice` creates an independent live Gemini conversation per authenticated writable profile session. Audio ingress is bounded PCM (16 kHz mono, frames up to 65536 bytes); output is provider PCM. No owner history, resume token, global provider cache or owner tool declarations enter that conversation. It is a conversation-only profile voice engine; computer tools are deliberately absent, not silently executed as owner. Its immutable session token binds all input/output. Authorization is rechecked during streaming and by the common cancellation watcher; JSON profile-switch messages are not an accepted audio protocol. Existing owner voice is preserved.

Added `core/recurring.py`: a concrete recurring **Gemini research job** service. `recurring_v1` stores profile, hashed session reference, encrypted prompt/result, interval, due time, status and run count. Only writable profile sessions can create/cancel jobs; reads/results filter by authenticated profile. The worker resolves the original durable session reference, never an ambient active user. Parent expiry/revocation/profile disablement invalidates execution. Internal `SessionReference` objects are not accepted as serialized frontend credentials. Atomic claims prevent two workers taking the same scheduled job; cancellation/revocation stops the guarded async provider operation. Completion stores an encrypted result and schedules the next run. Failure is marked failed, not silently retried. Interrupted/running jobs after a hard crash are not blindly replayed; cancel/recreate after inspecting effects. Existing short-lived session limits still apply, so this is not an everlasting unattended authorization grant.

Job APIs: POST/GET `/api/profile/jobs`, GET/DELETE `/api/profile/jobs/{id}`. Run the explicit worker with `.venv/bin/python -m core.recurring`. The worker does not automatically start with the native app. Existing OS reminders, arbitrary shell schedules and legacy integration-specific jobs have not all been migrated to this service; their existence is not represented as authorized profile support.

## MFA and recovery

Implemented optional six-digit SHA1 TOTP with a 30-second step and ±1-step acceptance, following [RFC 6238](https://www.rfc-editor.org/rfc/rfc6238). New `owner_mfa_v1` holds an encrypted random 160-bit secret, activation state, last accepted counter and pending-enrollment expiry/attempt count. Pending setup requires password reauthentication, expires after five minutes and locks after five failed confirmations. Proof of a generated code is required before activation. Activation revokes all sessions and pre-MFA recovery codes. Accepted counters are consumed atomically to prevent replay, including concurrent logins. Login rate limiting applies to wrong passwords and wrong/missing factors. Native and browser login now accept OTPs; disabled MFA preserves existing password-only behavior.

Local operations:

```sh
.venv/bin/python -m core.owner_auth mfa-enroll
.venv/bin/python -m core.owner_auth recovery-code
.venv/bin/python -m core.owner_auth mfa-disable
.venv/bin/python -m core.owner_auth mfa-lost
```

Enrollment shows the secret only locally for entry into an authenticator. No user factor was enrolled automatically. Ordinary removal requires password plus a fresh OTP. Lost-device removal requires BOTH the current password and a previously issued high-entropy offline recovery code; it consumes that code and revokes all sessions. Password recovery alone retains the enabled factor and consumes its recovery code, so it cannot be chained into a factor bypass. Losing the password, factor and adequate recovery material is intentionally not resolved with a security question or support backdoor. TOTP is not phishing-resistant MFA; passkeys/hardware factors remain unimplemented. Clock accuracy matters. Replay prevention means a code already used for enrollment/login cannot immediately be reused for another operation.

## Live isolated-profile voice evidence

With explicit user authorization, `scripts/verify_profile_voice.py` authenticated the owner locally, created a verification profile/delegation and explicitly provisioned that profile with the configured Gemini key. It used the new profile integration service with actual Core Audio microphone/speaker streams and a fresh live provider conversation. No synthetic audio or mocked provider was used. The user confirmed hearing the newly spoken challenge “silver mango” repeated. The process counted **1,546,240 input bytes and 1,077,302 output bytes**, exited 0, and reported verification-profile disablement, stored credential removal and test-session revocation. The private log contained no exception trace. This is a real native-adapter E2E test of the profile service; it is **not** a physical second-device HTTPS/WSS test. Audible content correctness is user-observed; no latency/quality benchmark is claimed.

The actual Gemini Live provider operation verifies profile credential use and audio processing. The text-generation endpoint and recurring worker are separately covered by integration/unit tests; their text-model provider operation has not yet been live-certified. No authenticator-device MFA enrollment was performed on the user's real account; algorithm/lifecycle tests are not described as that physical test.

## Checkpoint 05 verification continuation

The earlier complete regression run passed 113 tests. Two additional tests were added for concurrent TOTP replay/rate limiting and read-only/cross-profile recurring-job results. The subsequent process handle was lost during the conversation continuation and its log lacked a final result; it is not counted as a completed run. A fresh complete regression run was started. Temporary authenticator-device verification was explicitly requested by the user and launched in a disposable database through `scripts/verify_mfa_device.py`; real owner credentials and MFA configuration are unchanged.

## Deployment and audit boundaries

Production still requires configured TLS and explicit network binding. The profile voice socket expects binary 16 kHz mono PCM and emits provider PCM; it is not yet wired into the existing native profile-selection UI. The real native verification adapter exercises the same profile service directly. Profile integration configuration must supply its own credential and explicit text/live model names. Secrets are encrypted locally but not hardware-backed. The recurring worker is an explicit separate process; jobs cannot outlive their issuing authorization by silently inheriting another session. A dedicated long-lived, revocable scheduler-grant design remains outstanding.

Authorization audit: API routes and WebSockets choose owner versus profile authority server-side; profile voice/integration operations use immutable session-bound contexts; recurring jobs resolve their original hashed session references. Owner tool dispatch and tracked commands retain checkpoint 04 guards. Recovery preserves active MFA on password reset, while lost-factor removal requires current password plus an offline code. Native/browser login both verify enabled MFA. Existing owner-context OS schedules, non-Gemini integrations, plugin threads and remote-to-model turn provenance remain incompletely converted. No claim is made that every legacy engine is profile-safe. Existing owner functionality was retained rather than exposing it to profile tokens.

Migration: `owner_mfa_v1`, `profile_gemini_v1` and `recurring_v1` are additive tables. Back up the SQLite database and matching vault key together before deployment. No legacy jobs or credentials were migrated automatically. Downgrades that ignore MFA enforcement must not be deployed against an MFA-enabled account; keep services disabled rather than restoring password-only access. Worker recovery after a hard crash is deliberately conservative: inspect/cancel/recreate claimed jobs, do not automatically replay unknown provider effects. No third-party dependency was added.

Final complete regression result: **115 tests passed in 78.280 seconds**. This includes concurrent OTP replay/rate limiting and cross-profile recurring-result denial. Provider suite previously completed with **99 reported passes**, retaining two pre-existing unavailable-Piper checks. JavaScript bridge passed one test file; dependency and compilation checks passed.

The first real authenticator-device enrollment attempt failed with `Invalid, expired or locked enrollment`; it is not counted as a pass. Disposable test credentials were used and real account settings were unchanged. The verification script was improved to display local retry guidance within the existing five-attempt/five-minute limits; a fresh disposable enrollment was launched. No production verification rule or test assertion was weakened.

# Phase 06 — Stage 1 intelligence planning foundation

Authentication implementation frozen at user request; MFA/device verification stopped. Earlier unsuccessful temporary authenticator checks are not upgraded to success. See `docs/architecture/INTELLIGENCE_CORE.md` for the current architecture assessment, reuse decisions, five-stage roadmap, Intel 8 GB resource constraints and Stage 1 boundaries.

Added model-independent planning/assessment contracts and an additive owner-authenticated `/api/intelligence/plan` endpoint. Reuses existing provider tier routing, action declarations, lexical owner memory retrieval and bound authorization. Plans propose tool steps and verification criteria but cannot execute, approve or claim completed work. Working context is bounded and source-attributed; explicit trusted memory-write helper reuses existing stores. No authentication rule, credential, MFA setting or existing frontend contract changed. No dependencies added; no Stage 2–5 implementation started.

Stage 1 is a tested foundation, not a claim that semantic memory, outcome learning, comprehensive capability routing or autonomous reasoning loops are complete. These limitations and provider cancellation behavior are documented in the assessment. Unit/API tests use controlled model responses; real temporary-file memory tests verify actual persistence/retrieval. No mock inference test is labelled live-model E2E.

Verification: `.venv/bin/python -m unittest discover -s tests -q` passed **121 tests** in 73.204 seconds. After adding two additional context/persistence tests, `.venv/bin/python -m unittest discover -s tests -p test_intelligence.py -q` passed **all 8 intelligence tests** (six overlap with the complete run). No implementation changed between those runs. `.venv/bin/python -m providers._tests` reported **99 passed, 0 failed**, with its existing unavailable-Piper checks; `node --test tests/test_editor_bridge.js` passed one test file; compilation of the new intelligence modules and server passed. Full end-to-end planning with a live configured provider has not been performed. Test fixtures do not validate live inference quality. Existing assertions were not weakened.


## Stage 1 completion verification — 2026-11-02

Completed the three scoped continuations without changing authentication or starting Stage 2:

- Configured-provider planning retains existing FAST/SMART routing, strict schemas and proposed-only metadata. Provider failures do not create plans. HTTP deadlines, sanitized unavailable responses and invalid-plan rejection are explicit. Added profile planning through its separately configured encrypted Gemini integration, never owner credentials or owner tools.
- Added authorized concept-expanded TF-IDF relevance ranking across owner or profile records. Related vocabulary can match without exact overlap. Isolation is applied before ranking, with reauthorization afterward. No embedding model, shared index or new dependency is required.
- Added encrypted profile outcome history and concrete artifact verification. Failed/incomplete/unverified observations cannot become trusted knowledge. Successful lessons describe only bytes actually reopened and hash-checked at a specific resource revision. Those facts are retrievable in later planning. Model-generated success claims are rejected.

Implementation and limits: `core/intelligence/{__init__,retrieval,learning}.py`, `dashboard/intelligence_api.py`, `scripts/verify_live_planning.py`; full architecture details are in `docs/architecture/INTELLIGENCE_CORE.md`. Table `intelligence_outcomes_v1` is additive, with authoritative profile ownership and encrypted payloads using the existing vault. Back up database and key together; a downgrade can ignore this table without rewriting existing data. Authentication files, rules, credentials and MFA configuration were not changed by this continuation.

### Commands and exact evidence

Run from `/Users/harshit./Documents/Zorvex`:

```sh
.venv/bin/python -m unittest discover -s tests -q
.venv/bin/python -m unittest discover -s tests -p 'test_intelligence*.py' -q
.venv/bin/python -m providers._tests
node --test tests/test_editor_bridge.js
.venv/bin/python -m pip check
.venv/bin/python -m py_compile core/intelligence/__init__.py core/intelligence/learning.py core/intelligence/retrieval.py dashboard/intelligence_api.py scripts/verify_live_planning.py
.venv/bin/python scripts/verify_live_planning.py
```

- Complete regression: **130 tests passed in 78.345 seconds**, exit 0. Log: `/tmp/zorvex-stage1-final-regression.log`.
- Final focused intelligence suite: **16 tests passed in 18.894 seconds**. This includes one API isolation/failure test added after full-suite discovery (15 tests overlap). No production implementation changed between these runs. Log: `/tmp/zorvex-stage1-final-focused.log`. Total distinct tests covered: 131; this is not a claim that one complete run executed 131 tests.
- Provider suite: **99 reported passed, 0 failed**. Two existing Piper availability checks are labelled `piper installed (skipped)` by that suite; live Piper is not certified. Log: `/tmp/zorvex-stage1-completion-providers.log`.
- JavaScript bridge: **1 test file passed**, 0 failures/skips. Dependency check: **No broken requirements found** (cache-permission warning only). Python compilation passed.
- **Actual configured-provider check passed** after local authentication: `LIVE_PLAN_VALIDATED steps= 4 completed= False`, recorded in `/tmp/zorvex-stage1-live-planning-retry.log`. No tools or private memory retrieval were used, and the test session is revoked in the script's `finally` block. The first actual response failed with `Invalid step ID`; only prompt instructions were clarified before retry. No validator or assertion was weakened. Qt reported a locale warning but returned the validated plan.

Unit coverage uses controlled provider responses for empty output, exceptions, timeouts, malformed JSON/schema, and proposed-only results. Integration coverage uses real temporary encrypted databases/file resources for scope denial, revocation, hash mismatch/match, history reopening, untrusted-success rejection and future planning context. The API integration test checks authenticated profile context, ignores a supplied foreign profile ID, returns 504/503/422 for timeout/failure/invalid output and denies revoked access. Inference is controlled in those tests. Only the separate locally authenticated provider run is live inference evidence; it verifies native dialog → configured routing → schema validation, not browser E2E or autonomous execution.

### Remaining limitations and deployment requirements

Semantic coverage is bounded by the small concept vocabulary and scan/context budgets; arbitrary paraphrases and large-archive completeness are not claimed. Relevance is not truth. Learning proves a narrow historical artifact fact, not general task success or correctness of the expected digest supplied by a caller. No automatic outcome instrumentation of legacy engines, generalized verifier, owner artifact verifier or autonomous reflection loop was introduced.

Profile planning currently supports the existing Gemini profile integration and needs explicit profile credentials/model configuration; it has no live text-planning certification in this continuation. Owner live evidence covers the configured provider only, not all adapters. Synchronous inference can finish after the HTTP caller times out; no local tool is executed and returned results require authorization. Existing provider routing can collapse exhausted timeouts into an empty/unavailable result. Global inference concurrency limits remain outstanding. For the Intel MacBook Air with 8 GB RAM, no local model is loaded; cloud inference is separate from local retrieval and hashing. Very large owner stores are still loaded before candidate truncation.

Existing HTTPS/WSS deployment requirements, same-OS-user threat boundary and previously documented legacy engine gaps remain. Outcome profile/status/time metadata remains visible in the local SQLite database; encrypted payloads require the preserved vault key. No paid dependency was introduced; configured provider usage may incur its existing charges. No frontend execution UI, agent worker or Stage 2 component was added. Stop at Stage 1.


# Execution continuation — WhatsApp desktop and Apple Mail (2026-11-02)

User authorized proceeding beyond Stage 1, selected WhatsApp desktop + Apple Mail, and later explicitly deferred live model-to-tool verification. Authentication/MFA code and existing authorization rules remain unchanged.

Implemented a persistent owner task runner (`core/intelligence/runtime.py`), tool adapters and input-schema checks (`tools.py`), private text-document creation/read-back (`documents.py`), native Mail and WhatsApp draft adapters (`communications.py`), a native `task_assistant` action, authenticated execution APIs and a dashboard Tasks view. See INTELLIGENCE_CORE.md's execution continuation for architecture and exact boundaries.

Tasks retain the original session encrypted alongside its hash; the unchanged authorization service checks it before and during execution. Each nontrivial action is individually approved against immutable stored inputs. Model arguments cannot grant approval. Profile sessions cannot use shared owner desktop accounts. Results and history are encrypted; session tokens are excluded from responses. Claiming is transactional, cancellation is explicit, deadlines stop awaited async operations and uncertain effects are never blindly retried. Restart recovery conservatively marks interrupted work; it does not silently repeat commands.

Independent adapter evidence permits `steps_verified`, not universal task completion: `goal_verified` remains false. Raw legacy success strings stay unverified. Document tests perform actual exclusive file writes, reopen bytes and compare hashes; existing files cannot be overwritten. Mail supports reviewed inbox-header reads, drafts and send requests through fixed AppleScript with argv data. A send request never proves delivery. WhatsApp supports reviewed draft opening in the installed desktop app, not verified sending or chat reading. No live private account access or message send occurred.

Initial runtime tests exposed that internal SessionReference values work for profile jobs but are not accepted by owner authentication. Fixed the runtime to retain an encrypted originating token and use the unchanged validator. No authentication rule was relaxed. All focused tests subsequently passed. The new table `intelligence_tasks_v1` is additive; existing data is untouched. Protect its encrypted bearer tokens by backing up/protecting the database and vault key together. Task documents are private local files, not encrypted by this adapter.

## Verification commands and results

```sh
.venv/bin/python -m unittest discover -s tests -q
.venv/bin/python -m unittest discover -s tests -p test_intelligence_runtime.py -q
.venv/bin/python -m providers._tests
node --check /tmp/zorvex-tasks-script.js
node --test tests/test_editor_bridge.js
.venv/bin/python -m pip check
.venv/bin/python -m py_compile core/intelligence/*.py actions/task_assistant.py dashboard/execution_api.py scripts/verify_live_execution.py
/usr/bin/osacompile -o /tmp/zorvex-mail-adapter.scpt /tmp/zorvex-mail-adapter.applescript
```

Final complete application regression: **146 tests passed in 90.817 seconds**, exit 0 (`/tmp/zorvex-runtime-final-regression.log`). Includes 15 new runtime tests for approval, exact-step matching, multi-step actual observation, profile denial, revoked origin grants, cancellation, timeout, revocation during an async action, interruption recovery, strict input rejection, API authentication, encrypted token non-exposure, fixed-source Mail invocation, WhatsApp draft encoding, real document creation/read-back, overwrite refusal and path traversal denial. Planning is controlled in these tests; communication subprocesses are mocked. These are not live Mail/WhatsApp or live model E2E evidence. Earlier intermediate runs: 11 runtime tests passed after fixing session binding; 13 focused tests passed before the two document tests were added; 142 main tests passed before the last four tests.

JavaScript task-page syntax passed; editor bridge **1 test file passed**, 0 failures/skips. `pip check`: no broken requirements. Compilation of changed Python modules passed. Static inspection confirmed `/Applications/WhatsApp.app` and `/System/Applications/Mail.app`; WhatsApp registers the `whatsapp` scheme. Mail adapter compilation passed against macOS after the restricted compiler run failed to access system services/dictionary. Compilation does not exercise permissions, accounts or actual sending.

The first provider regression attempt could not bind its local HTTP test server (`PermissionError: Operation not permitted`); this is an environment restriction, not a passing run. It was rerun with local-server access. Final provider result is recorded below when complete.

Live verification was deferred by the user. `scripts/verify_live_execution.py` uses local owner login and actual configured inference to select only a harmless system-information tool; it has not been executed in this continuation. Actual Mail/WhatsApp operations and dashboard visual/native voice interaction with the new runtime remain unverified.

## Unfinished work and blockers

This is a usable execution increment, **not completion of the entire autonomous OS**. Missing verified WhatsApp sending/inbox driver, actual Mail account/Automation-permission checks, universal tool output verifiers, profile-safe desktop integrations, autonomous goal verification, result-dependent plan adaptation, safe idempotent retries, automatic crash recovery leases and complete background-effect cancellation remain open. Existing legacy handlers may need native UI context/services and cannot all be forcibly cancelled; this is explicitly not a claim that all discovered tools work in a background runtime. A running synchronous planning request can outlive an HTTP deadline; check stored tasks before retrying. No broad success or delivery claim is derived from accepting a command.

Use the dashboard Tasks button after login or the native task_assistant action after restarting Zorvex. Review exact inputs on each approval. No live message, private inbox query, destructive operation, new paid dependency or security change was performed during development. Preserve existing database/key backups before deployment; on rollback, leave new task data unused rather than replaying interrupted actions.

Final provider rerun: `.venv/bin/python -m providers._tests` reported **99 passed, 0 failed**, exit 0 (`/tmp/zorvex-runtime-providers-final.log`). Its two existing unavailable-Piper checks remain internally labelled skipped; no live Piper claim. The local-server restriction was resolved for the test rerun without modifying code or weakening assertions. Mail's unchanged AppleScript compiled successfully with access to macOS application services; the earlier restricted compilation failure was environmental.

# Execution consistency and integration audit — 2026-11-02

The user requested checking tool usability and consistency across the complete integration paths. Latest findings and evidence are in [TOOL_INTEGRATION_AUDIT.md](TOOL_INTEGRATION_AUDIT.md), with a reproducible inventory in TOOL_INTEGRATION_AUDIT.json. This supersedes assumptions that declaration/registration alone demonstrates functionality.

Repaired late task creation after HTTP planning timeout, cancellation during attempt persistence, worker death from damaged records, swallowed legacy exceptions/empty-success substitution in tracked dispatch, failure-state misclassification, native nested context omissions, missing native result-to-conversation notification/resume, and dashboard conversation-page replacement. Added serialized/stale-safe polling, connection labels, sanitized malformed-input handling, finite/bounded validation and consistent fail-closed availability. The old action `run` contract is preserved; authentication/MFA code was not changed.

Actual safe dispatch observed **38 registered adapters, four exercised successfully**: system information, existing current-time action, document creation and document read. These used the real registry and temporary owner/storage, with controlled planning. The actual browser performed login → stored task review → explicit approval → real document write/read-back → verified state, then closed/reopened Tasks while preserving the conversation. The native Cocoa frontend opened and exited normally without microphone/model startup. Native probe: Accessibility unavailable, Screen Recording available; restricted audit probe: both unavailable. These are process-specific permission observations, not universal claims about the user's installed builds. No personal account was read and no message was sent. Live provider-to-tool execution remains deferred at the user's request.

The report explicitly retains blockers: most adapters lack verifiers/live checks; static plan inputs lack result binding/replanning; legacy threads/child effects lack universal cancellation; inline native tools/plugin dispatch remain separate; task goals remain unverified; private memory/learning is not an implicit runtime bridge; Mail account/Automation and WhatsApp sending/inbox operation remain unverified/incomplete. No universal-autonomy claim is made.

## Final audit verification results

- `.venv/bin/python -m unittest discover -s tests -q`: **158 passed in 102.823 seconds**, exit 0, `/tmp/zorvex-consistency-verified-regression.log`. This final run includes the native completion callback assertions and every implementation change in this audit. Earlier intermediate complete runs passed 156 tests and then 158 tests before the final callback update; the result above is authoritative.
- `.venv/bin/python -m unittest discover -s tests -p test_intelligence_runtime.py -q`: **27 passed in 31.722 seconds** in the intermediate focused run; the final complete run also covers their updated assertions.
- `.venv/bin/python -m providers._tests`: **99 reported passed, 0 failed**, exit 0, `/tmp/zorvex-consistency-providers.log`. Its two pre-existing unavailable-Piper checks remain internally labelled skipped; no live Piper claim.
- `.venv/bin/python scripts/audit_execution.py docs/architecture/TOOL_INTEGRATION_AUDIT.json`: exit 0; four actual safe adapter observations reached steps_verified. Controlled planner; no live inference/private account content. Log: `/tmp/zorvex-consistency-audit.log`.
- `.venv/bin/python scripts/verify_native_runtime.py`: native Cocoa window visible, event loop exited normally, exit 0. Log: `/tmp/zorvex-consistency-native.log`.
- Browser verification used an isolated loopback fixture (`/tmp/zorvex_ui_audit_server.py`) with the real DashboardServer, disposable owner/storage and a controlled pre-created document plan. Actual UI login/approval/file execution/history and conversation preservation passed. Evidence: `docs/architecture/evidence/tool-execution-browser.jpg`. Browser tab closed, fixture server stopped with exit 0, temporary database/documents cleaned up. This is a browser→API→real local-tool check, not live-provider→tool E2E.
- `node --test tests/test_editor_bridge.js`: **1 test file passed**, 0 failed/skipped. Extracted scripts from app.html/tasks.html passed `node --check`; compiled Python modules passed `py_compile`. `.venv/bin/python -m pip check`: no broken requirements (cache-permission warning only).

No tests were skipped, weakened or replaced to conceal a failure in the main suite. Live model, microphone-to-new-task-runtime, Mail account and WhatsApp sending checks were not performed; prior deferred live verification remains deferred. Application authentication/MFA implementation and real account configuration were preserved.

# Stronger execution baseline — 2026-11-02

Implemented verified result references, concrete review-bound inputs, output-schema validation, bounded explicitly safe retries, transactional worker leases with stale-write fencing, automatic detection of interrupted claims, and native continuation across another worker's execution. Details and upgrade/rollback constraints are in INTELLIGENCE_CORE.md's baseline reinforcement section.

Actual workflow: create `flow-source.md` → read the filename from the verified create result → create `flow-copy.md` using the verified read text. The real registry/temporary owner/real files produced **three verified steps and matching bytes**. A real browser exercised all three approvals; the copy review displayed the observed text and submitted its matching digest. Screenshot evidence: `docs/architecture/evidence/resolved-workflow-approval.jpg` and `docs/architecture/evidence/result-driven-workflow.jpg`. This is local tool/UI integration with controlled planning, not live-provider inference or private account access.

Safety behavior: only declared dependencies from the same task can supply data; both source outputs and destination inputs are validated. Missing/invalid/unverified/truncated results stop progress. Nonboolean verifier output cannot certify success. Consequential actions receive resolved-input approval. Writes, messages, unknown failures and uncertain timeouts are not automatically retried. Safe retries have persisted counts/backoff and never exceed three attempts. Revocation and expiry remain authoritative through the unchanged authentication service.

`intelligence_tasks_v1` gains claim/lease/due columns. Live claims exclude overlapping tracked invocations; expired claims become interrupted, with no automatic replay. Fencing rejects stale completion writes. A subprocess test actually exits its worker during a claimed step; the next poll recovers the state without invoking the step again. This is not OS-level termination of detached legacy effects. Old pending reviews are rebuilt; stop old workers before upgrade. Older positional INSERT implementations require a compatible rollback writer or a carefully reviewed pre-upgrade backup. Preserve the matching vault key and avoid replaying post-backup effects.

Verification commands:

```sh
.venv/bin/python -m unittest discover -s tests -q
.venv/bin/python -m unittest discover -s tests -p test_intelligence_dataflow.py -q
.venv/bin/python -m providers._tests
.venv/bin/python scripts/audit_execution.py docs/architecture/TOOL_INTEGRATION_AUDIT.json
.venv/bin/python -m py_compile core/intelligence/*.py actions/task_assistant.py dashboard/execution_api.py scripts/audit_execution.py
node --check /tmp/zorvex-strong-tasks.js
node --check /tmp/zorvex-strong-app.js
node --test tests/test_editor_bridge.js
.venv/bin/python -m pip check
```

Final application suite: **174 tests passed in 141.624 seconds**, exit 0, `/tmp/zorvex-strong-final-regression.log`. The prior 158-test baseline was preserved and 16 new dataflow/recovery tests added. An intermediate 173-test run also passed before the final native competing-worker assertion. Initial focused intelligence run: 43 passed; initial dataflow run: 12 passed before migration/profile/expiry/notification additions. The final complete run includes every new assertion.

Provider suite: **99 reported passed, 0 failed**, exit 0, `/tmp/zorvex-strong-providers.log`; two existing unavailable-Piper checks remain internally labelled skipped. Audit script: exit 0, four individual real local operations plus the three-step dependent workflow (`/tmp/zorvex-strong-operations.log`). No tests were weakened. JavaScript syntax, bridge, dependency and compilation checks are recorded with their final completion below.

The temporary browser server uses loopback-only development mode and disposable credentials/storage; no personal accounts or production credentials were used. Live model-to-tool and communication verification remains deferred. Existing native/legacy direct invocation is preserved. Remaining gaps include general replanning/goal verification, adapter-wide output contracts, detached-effect cancellation, profile-safe desktop integrations and actual Mail/WhatsApp operation. No authentication/MFA implementation, paid dependency or new local model was introduced.

Final supporting checks: both extracted frontend scripts passed `node --check`; the editor bridge passed **1 test file**, with 0 failures/skips. `pip check` found no broken requirements (cache-permission warning only). Python compilation passed. The final main/provider processes both exited 0. The disposable browser tab was closed, its loopback server exited 0, and its temporary account/database/documents were cleaned up. Screenshots retain only synthetic test content.
# Continuous screen-history increment — 2026-11-02

User requested a 24/7 screen-recording capability. Implemented a separate opt-in, screen-only Screenpipe service and native controls; see [SCREEN_RECORDING.md](SCREEN_RECORDING.md) for the concrete operating policy, privacy boundaries, start/stop instructions and rollback. No authentication/MFA implementation was changed. No recording has been enabled during development.

The local owner must explicitly authorize a persistent device recording setting. This setting is distinct from a login session and does not authorize tool execution or reading history. It intentionally persists after session expiry/app closure; Stop and owner recovery/factor changes invalidate it. The worker is fixed to screen-only capture, bounded retries, native permission enforcement and storage limits. It starts at macOS graphical login using its own launch-agent label and archive/port, preserving existing Screenpipe setups. Saved data is local Screenpipe storage, **not Zorvex-vault-encrypted media**; its localhost API is reachable by other local processes. These boundaries are stated before activation. Model invocations can open controls but cannot supply local consent or credentials.

The existing screen-history tool now checks owner authority before and after access and denies profile sessions. Once the managed archive exists, queries target it instead of silently switching to an unrelated Screenpipe archive. No profile-level desktop-history isolation or unconditional 24/7 uptime is claimed. Mac sleep/shutdown, native permissions, private-window exclusions, capture failures and storage limits can interrupt recording.

Verification so far: native Cocoa controls opened with unchecked consent and disabled Start, then closed normally (`.venv/bin/python scripts/verify_screen_controls.py`, `/tmp/zorvex-screen-controls-native.log`). Initial 13 focused tests passed in 18.463 seconds; intermediate full regression passed 187 tests in 134.493 seconds. Tests use real temporary encrypted grants/owner databases and an actual harmless child-process stop, with controlled recorder/service responses. They are not live screen-capture evidence. JavaScript bridge: 1 test file passed, no failures/skips; `pip check`: no broken requirements. Final expanded regression results follow below.

Readiness command (bundled binary through `SCREENPIPE_CLI`, clean temporary cwd): `screenpipe doctor`, exit 1, `/tmp/zorvex-screenpipe-readiness.log`. The restricted process reported missing Screen Recording, Microphone and Accessibility, failed its system-audio probe, ffmpeg available, and default port 3030 occupied/unavailable. This general-purpose probe includes audio checks, which are not requirements for the new screen-only service. Its process-specific result is not proof that the installed desktop or login agent has the same permissions. Screenpipe MCP health initially reported no reachable backend. No private screenshot/OCR query was performed. Actual capture, login restart, day-scale retention and live search require a separately approved native run.

## Final automated verification for screen history

- `.venv/bin/python -m unittest discover -s tests -q`: **189 passed in 142.046 seconds**, exit 0; `/tmp/zorvex-screen-recording-complete-regression.log`. Includes all final implementation changes and 15 screen-recording regression tests. Earlier 187-test runs were intermediate evidence only.
- `.venv/bin/python -m unittest discover -s tests -p test_screen_recording.py -q`: **15 passed in 21.025 seconds**, exit 0; `/tmp/zorvex-screen-recording-focused-final2.log`. Adds immediate shutdown on unexpected audio and bounded, redirect-rejecting health access.
- `.venv/bin/python -m providers._tests`: **99 reported passed, 0 failed**, exit 0; `/tmp/zorvex-screen-recording-providers.log`. The suite's two existing unavailable-Piper checks remain internally labelled skipped; live Piper is not certified.
- `node --test tests/test_editor_bridge.js`: **1 test file passed**, no failures/skips. `.venv/bin/python -m pip check`: no broken requirements; cache-permission warning only.
- `.venv/bin/python -m py_compile core/screen_recording.py core/screen_recording_ui.py core/monitoring.py actions/monitoring.py actions/macos_integrations.py scripts/verify_screen_controls.py`: passed. The bundled binary accepted the generated recording options with `--help`, exit 0; help did not start capture.
- Pre-activation local status: **stopped, enabled=false**. Native controls verified; live recording, OCR retrieval, reboot/login recovery, long-duration operation and retention remain unverified. Activation requires local owner consent and any necessary macOS permission. No private capture was used as automated-test evidence.

## Authorized live activation and recovery verification

The user explicitly selected **Enable and verify now**, then locally authenticated. The initial controls launch was prevented by an automatic-approval usage-limit error before execution; the later authorized retry succeeded. The separate native login agent started real screen capture despite the earlier restricted-shell permission result.

Final live result supersedes the pre-activation stopped state above: **enabled=true, recording, Screenpipe healthy, audio status and capture mode disabled**. Fresh frame timestamps advanced from 18:56:14 to 18:58:59 Asia/Kolkata on 2026-11-02. Nine actual media files / 644,356 bytes existed at the first content-free observation. The controlled graceful termination of only the managed recorder replaced its PID and produced fresh frames automatically on attempt two. The supervisor's launch agent was loaded/running, with login startup configured. User controls remain open; recording remains active as requested.

Reproducible metadata evidence: [evidence/screen-recording-live.json](evidence/screen-recording-live.json). These observations used fixed-port `/health`, the existing status file, media file metadata, exact-command matching of the managed process, and `launchctl print gui/<uid>/com.zorvex.screen-recording`. No screenshots/OCR content, audio or credentials were read. A single recorder sample was 177.2 MiB RSS / 17.4% CPU over one second, not a long-run performance claim. Initial aggregate health was degraded only by a UI-event recorder warning; final aggregate health was healthy after recovery.

This verifies actual native capture and managed child recovery. It does not verify a full 24-hour run, reboot/login recovery, seven-day retention deletion, OCR-search quality or capture during sleep/shutdown. Those limits and the explicit persistent device-grant / local plaintext-history boundary remain documented in SCREEN_RECORDING.md. No production code changed during live activation; the 189-test final regression remains applicable.

# Live screen-to-model correction — 2026-11-02

Root cause: `screen_process` delivered one screenshot per tool invocation, the model's self-description explicitly prohibited continuous sight, and Screenpipe history was never connected to the conversation's video-input stream. The user's report was an actual missing integration, not a recording-permission failure.

Implemented `core/live_screen.py`, native Share/Stop controls and exact-connection binding in main.py/ui.py; updated model self-knowledge and the local-observability prompt. The adapter uses fresh native MSS capture and `send_realtime_input(video=...)`, not repeated completed text/image turns or archived images. It sends at most 1 FPS, preserves source/display identity and current owner authority, cancels late results, disallows profile access and stops on session/permission/connection changes. No auth/MFA implementation changed. Full behavior, limits and activation instructions are in [LIVE_SCREEN.md](LIVE_SCREEN.md).

## Final automated and native verification

- `.venv/bin/python -m unittest discover -s tests -q`: **204 tests passed in 193.420 seconds**, exit 0. This is the final combined regression, superseding the intermediate 203-test run (142.804 seconds).
- `.venv/bin/python -m unittest discover -s tests -p test_live_screen.py -q`: **15 passed in 17.568 seconds**. Tests use real temporary owner/profile/session databases and controlled capture/provider sinks. Coverage includes changing frames, pacing, permission denial/loss, profile denial, expiry/revocation during pending work, late capture cancellation, no overlapping native capture, malformed/oversized frames, provider failure, sleep, reconnect consent and realtime-video routing. The real native dispatcher rejects model-requested start and revoked sessions. No tests were weakened; controlled tests are not presented as live-provider evidence.
- `.venv/bin/python -m providers._tests`: **99 reported passed, 0 failed**, exit 0; two existing unavailable-Piper checks remain internally labelled skipped. No live Piper claim.
- `node --test tests/test_editor_bridge.js`: **1 test file passed**, no failures/skips.
- `.venv/bin/python -m pip check`: no broken requirements. `.venv/bin/python -m py_compile core/live_screen.py main.py ui.py scripts/verify_live_screen.py scripts/verify_native_runtime.py`: passed. Existing deprecation/locale/cache warnings remain.
- `.venv/bin/python scripts/verify_native_runtime.py`: actual Cocoa window/event loop passed, with Share live screen off and disabled before connection. Screen Recording true and Accessibility false were observed for that process. This UI check did not start microphone, capture or inference.

Original logs were `/tmp/zorvex-live-screen-complete-regression.log`, `/tmp/zorvex-live-screen-integration.log`, `/tmp/zorvex-live-screen-providers.log` and `/tmp/zorvex-live-screen-native.log`. These temporary files were no longer available at final documentation review. Results above record the completed executions; durable live evidence is linked below.

## Actual changing-screen and application result

The user authorized the native changing-screen/provider test and authenticated locally. `.venv/bin/python scripts/verify_live_screen.py` completed successfully against the configured **models/gemini-3.1-flash-live-preview**. Actual native MSS frames of a full-screen test display were streamed in the same provider session. The model returned **ORANGE RIVER 603** at frame count 3 and **BLUE HARBOR 845** at frame count 9, exactly matching the changing display. Neither phrase was included in the text prompts. Stop prevented further frames, and revoking only the test session stopped sharing. No microphone, private memories or tools were opened by the harness. Evidence: [evidence/live-screen-provider.json](evidence/live-screen-provider.json).

The updated native application was launched with `.venv/bin/python main.py`. Following local sign-in and explicit Share live screen approval, the user confirmed **“Yes, the frame count is increasing.”** This verifies the application's continuous frame delivery; the separate live-provider check verifies recognition of changing screen content. No claim is made that the model sees every brief change, continuously narrates, completes arbitrary visual tasks, or supports full-motion video. The implemented rate is at most 1 FPS; connection loss, session expiry/revocation, permission loss, sleep or Stop ends sharing. Other provider adapters and day-scale use remain unverified. Authentication/MFA is unchanged and no paid dependency was added.

At final metadata review, the independent Screenpipe history recorder was **stopped**, with no recording device grant or login-agent file present. This checkpoint did not stop or re-enable it. Earlier successful recording/recovery evidence remains valid for that earlier run; live sharing does not enable history recording or silently export its archive. No unrelated transformation work was started.


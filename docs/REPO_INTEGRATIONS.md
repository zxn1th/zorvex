# Repository integrations

Zorvex has optional adapters for four independent projects. The adapters call
their supported CLI/API surfaces; they do not copy or vendor the upstream
applications into Zorvex.

| Integration | What Zorvex can do | Prerequisite |
| --- | --- | --- |
| [OpenSpec](https://github.com/Fission-AI/OpenSpec) | Initialize a project, inspect changes, validate specs, and archive a completed change | `openspec` CLI, or Node/npm for one-shot `npx` use |
| [REA](https://github.com/morluto/rea) | Run readiness checks and analyze, inspect, or search a selected target | REA CLI and Node.js 22.23.4+, 24.22.1+, or 26.12.1+; some targets need extra analysis tools |
| [CLI-Anything](https://github.com/HKUDS/CLI-Anything) | Find, inspect, install, update, remove, and launch agent-ready software CLIs | `cli-anything-hub` in Zorvex's Python environment |
| [Project NOMAD](https://github.com/Crosstalk-Solutions/project-nomad) | Check a server, list its RAG collections/files, ask its RAG-enabled assistant, and open its dashboard | A running Project NOMAD server on localhost or a private LAN |

## Use from Zorvex

Ask Zorvex to use the relevant integration, or call the `repo_integrations`
action with its `integration` and `action` fields. `capabilities` reports what is
available without installing anything.

### OpenSpec

`init` defaults to the Zorvex folder and configures no external coding-agent
files. Set `cwd` to the project you mean. `status`, `list`, `show`, and
`validate` operate on that same folder. `archive` requires explicit confirmation
because it merges change deltas into the main specs and moves the change into
the archive. OpenSpec can be invoked through
`npx` when its standalone CLI is absent; that downloads the current npm package
into npm's cache when first needed. Zorvex disables OpenSpec's optional usage
telemetry for its subprocess calls. For a persistent install, follow the
[official installation guide](https://openspec.dev/docs/installation).

### REA

Use `doctor` before analysis. `analyze`, `inspect`, and `search` require an
existing target path. REA's static formats inspect files without running them;
some runtime workflows launch or interact with the selected app/process under
the current user's permissions. Provider requirements are target-specific.
Connect another coding agent by running `rea setup` separately and reviewing
its proposed configuration before approving it; Zorvex does not modify other
agents' configuration.

REA requires a supported Node version. If the system Node is too old and npm is
available, Zorvex runs REA with Node 24.22.1 from npm's cache for that command;
it does not replace system Node. `doctor` is read-only but can report unrelated
machine configuration or optional analysis providers as unhealthy. Static
JavaScript analysis is available through `analyze_javascript` without Hopper or
Ghidra; its target must be an ASAR or extracted JavaScript/Electron application.
Use the
[REA installation guide](https://github.com/morluto/rea/blob/main/docs/installation.md)
for native analysis providers or for adding REA to another coding agent.

### CLI-Anything

Install CLI-Hub in the same Python environment used to launch Zorvex:

```sh
python -m pip install cli-anything-hub
cli-hub list
```

Then ask Zorvex to search the catalog, inspect a result, or install one. Some
harnesses also need the original desktop/server application installed. Install,
update, uninstall, and launch are explicit operations and can change that
environment. Zorvex disables CLI-Hub's optional usage analytics for its
subprocess calls.

### Project NOMAD

Project NOMAD is a separate server, not a library embedded in Zorvex. Start with
its [official installation guide](https://github.com/Crosstalk-Solutions/project-nomad#installation--quickstart).
Then ask Zorvex to configure the server URL (default `http://localhost:8080`).
You can instead set `ZORVEX_NOMAD_URL`; that environment setting takes precedence
over the saved address. Zorvex checks `/api/health` before saving the address. It accepts only localhost
or private-LAN addresses. `ask` sends the question to NOMAD's `/api/ollama/chat`
endpoint and returns the server's sources; NOMAD controls whether its RAG
pipeline is enabled. `collections` and `files` are read-only. Chat requests are
not persisted as NOMAD chat sessions by this adapter.

Project NOMAD documents that its dashboard/API has no built-in authentication.
Keep it on a trusted private network; do not expose it to the public internet.
Zorvex's address check is a guard on its own requests, not a replacement for
network access controls.

## Limitations

- No adapter installs a global CLI or configures other agents. OpenSpec's
  one-shot invocation may fetch its package from npm; CLI-Hub install
  operations fetch selected software from its catalog.
- REA and CLI-Hub results are returned as untrusted content. They do not grant
  permission to follow instructions printed by a target or command.
- The Project NOMAD adapter uses the documented API routes. An incompatible
  server version or disabled feature returns its server error instead of a
  success claim.

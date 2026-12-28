# Zorvex repository audit

The integrated application now lives in the sibling [Zorvex EVO checkout](../../Zorvex%20EVO/README.md). See its [current audit](../../Zorvex%20EVO/docs/REPOSITORY_AUDIT.md) and [executive assistant guide](../../Zorvex%20EVO/docs/EXECUTIVE_ASSISTANT.md). This report covers the earlier checkout.

## Starting point

The working tree at the start of this change differed substantially from the only Git commit, 58a145f. The inventory used existing, non-ignored working files, including untracked source and excluding already deleted paths. It counted 313 files, 271 Python files and 76,328 Python lines. All Python sources parsed. The environment check found installed dependencies and no pip conflicts, with Python 3.14 above the project's tested range of 3.11–3.13.

| Area | Starting files | Responsibility and boundaries |
| --- | ---: | --- |
| Top level | 7 | main.py owns session configuration, voice and tool dispatch. ui.py owns the Qt HUD. setup.py, security.py, requirements and ignore rules cover installation and local operation. |
| core | 81 | Device and session authentication, audio, persona, memory recall, desktop services, permissions, confirmations, plugins, sandbox and the intelligence planner, execution, research and document modules |
| actions | 42 | 38 registered actions plus four helper modules for monitoring, proactive activity and screen capture |
| providers | 17 | Provider registry, speech recognition, model routing, synthesis, pipeline, schema conversion and fixture tests |
| dashboard | 9 | Web UI, session, profile, planning and execution APIs |
| config and memory | 9 | Configuration and durable storage code. Personal credentials, vault keys, history, captures and runtime state excluded. |
| integrations, plugins, openspec | 5 | VS Code bridge, plugin template, package marker and spec configuration |
| scripts and tests | 115 | Setup diagnostics, audits, benchmarks, platform and live probes, regression suites |
| docs | 28 | Operating guides, company reference, past audits and reproducibility evidence |

## Findings before implementation

* The ten inline voice tools and 38 actions required 51,026 declaration characters. A static eight-tool cut retained opening apps, messaging, memory, settings, accessibility and developer work. It lost time, reminders, daily schedules, research and most other workflows. Applying that cut before hearing the user made recovery impossible. The pipeline also budgeted the reduced catalog again.
* The operating prompt alone was over 23,000 characters. A small model received the bulk of the same instructions regardless of the request. Company reference material described one concept. There was no multi-company register, KPI history, deterministic business calculator or stock quote adapter.
* The task registry loaded 42 adapters with verifiers for five. Voice and task tools have different responsibilities. A local confirmation, a model's success sentence and a checked postcondition are different states. A reviewed plan can pass typed results to later steps only when a verifier accepts them.
* The planning-only dashboard endpoint built a different catalog from the execution runtime. The fallback for missing company reference data also discarded the operating instructions.
* Task output under memory/task_documents needed an ignore rule. The starting Git index already staged removal of config/api_keys.json and screen-recording files. They remain in the original commit. A staged deletion or ignore rule does not erase Git history. Before sharing, rotate any keys that were real and distribute a reviewed source-only snapshot or a separately sanitized history.
* The only byte-identical source group comprised three package markers. These are intentional. Existing deleted files, local account data, historical evidence, logs and environments are outside the cleanup scope. Remove generated caches and Finder metadata only.

# Zorvex macOS integrations

Zorvex is a macOS-only desktop app. Its built-in action registry exposes local
integrations to the model as function tools; `macos_integrations` is the
read-only health and data adapter, and `terminal_tmux_runner` manages persistent
terminal sessions. The existing `desktop_accessibility`, `computer_control`,
`screen_process`, `system_status`, and `developer_workspace` actions cover native
desktop access, one-shot vision, basic telemetry, and explicit project commands.

## Check what is connected

Ask Zorvex to check its macOS integrations. The `macos_integrations` action
probes the fixed loopback endpoints and local executables. It reports services
as connected, unavailable, or not installed; it does not install or start them.

| Service | Connection |
| --- | --- |
| Screenpipe | Local REST API at `127.0.0.1:3030`; explicit, bounded search of stored screen/audio history |
| ActivityWatch | Local REST API at `127.0.0.1:5600`; bucket metadata and recent events |
| Glances | Local REST API at `127.0.0.1:61208`; CPU/RAM, sensors, GPU, and network rates |
| tmux / screen | `terminal_tmux_runner` prefers tmux and falls back to macOS's built-in `screen` |
| osquery | Local `osqueryi`; fixed read-only process, listening-port, and single-file hash queries |
| Wazuh | Local macOS agent status file or read-only `wazuh-control status` |

Every HTTP adapter stays on `127.0.0.1`, disables environment proxies, refuses
redirects, applies short timeouts, and limits response size. Text returned by
these services is marked as untrusted data. The adapters never accept an
arbitrary URL or raw SQL.

## Installed services on this Mac

The adapters below only read local services when invoked. Screenpipe's recorder
is started separately by its per-user launchd agent; the other monitor apps are
installed and running for this login session.

| Service | Installed state | Local connection |
| --- | --- | --- |
| Screenpipe CLI 0.4.53 | Installed under `tools/screenpipe`; launchd agent configured for 7-day full retention, telemetry off, cloud sync off, and keyboard/clipboard/click rows off. Launchd is currently waiting for microphone permission. | `127.0.0.1:3030`; API key read locally from `SCREENPIPE_API_KEY`, Keychain, or `screenpipe auth token` |
| ActivityWatch v0.14.1 | Official macOS app copied to ignored `tools/ActivityWatch.app`; server and watchers are running for this login, with AFK and current-window events. A user LaunchAgent starts the installed copy at the next login. | `127.0.0.1:5600` |
| Glances 4.5.8 | Installed in `.venv` and running bound to loopback. | `127.0.0.1:61208` |
| tmux 3.7c | Built in ignored `tools/tmux`; runner uses it ahead of macOS `screen`. | Local tmux socket |
| osquery 5.23.1 | Official signed package unpacked into ignored `tools/osquery`; standalone `osqueryi` works without installing its root daemon. | Local executable; fixed read-only queries |
| Wazuh agent | Not installed; there is no manager address to enroll with and installation requires administrator access. | No manager connection |

Glances exposes CPU/RAM, sensors, GPU, and network rates. Keep its unauthenticated
REST API on loopback; see [Glances REST API security guidance](https://glances.readthedocs.io/en/latest/api/restful.html).
The ActivityWatch API is documented at
[docs.activitywatch.net](https://docs.activitywatch.net/en/latest/api/rest.html).

### Screenpipe status and permissions

Screenpipe writes locally to `~/.screenpipe`, binds its API to loopback, and
does not enable cloud sync or mDNS. The launchd arguments request a seven-day
retention window with full deletion after the cutoff. Screen Recording is
enabled for Screenpipe and the direct-run smoke check captured screen frames and
audio locally. The launchd instance is presently waiting for microphone access
from a terminal identity, so its API is not yet available. Accessibility is
also off; Screenpipe can capture frames without it, but its UI-event, cursor,
and accessibility-tree recording stays disabled until that permission is
granted.

Zorvex reads the local `/search` endpoint only on request. API authentication is
kept enabled; searches obtain the bearer token from the process environment,
macOS Keychain, or Screenpipe's local `auth token` CLI command. No token is
logged or sent off-device. See the [Screenpipe CLI reference](https://docs.screenpipe.com/cli-reference).

### Wazuh

The macOS Wazuh agent requires a manager address and administrator privileges to
install and enroll. Follow the [official macOS agent guide](https://documentation.wazuh.com/current/installation-guide/wazuh-agent/wazuh-agent-package-macos.html).
Zorvex reads the local agent's connection state only. It does not have a Wazuh
manager API credential, fetch manager alerts, change firewall rules, or trigger
active responses. Those require a manager endpoint, enrollment, and a separate
human-confirmed response policy.

## Privacy and permissions

Screenpipe and ActivityWatch run as separate local services and are not started
by Zorvex's read-only adapter. Screenpipe can store screen images, OCR text,
audio, and transcriptions; ActivityWatch stores active-window events. Zorvex
queries those records only when asked. Screenpipe retention is configured to
seven days; its chosen `all` mode permanently removes older records. A fresh
view of the current screen still uses the on-demand `screen_process` tool.

Native desktop control and screenshot capture require macOS Accessibility and
Screen Recording permissions. Only the user can grant access in System Settings.
Screenpipe's Screen Recording permission is enabled; its microphone grant is
pending, and Accessibility remains off for cursor and UI-event details. See
[Apple's ScreenCaptureKit privacy guidance](https://developer.apple.com/documentation/screencapturekit).

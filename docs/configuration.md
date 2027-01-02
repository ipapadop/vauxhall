<!--
SPDX-FileCopyrightText: 2026 Yiannis Papadopoulos <2738325+ipapadop@users.noreply.github.com>
SPDX-License-Identifier: MIT
-->

# Configuration

Vauxhall needs no configuration when the broker runs on the same machine as
the dashboard and the agents. Everything below is optional.

## Files and precedence

| Component | File | Sections |
| --- | --- | --- |
| Dashboard | `vauxhall_dashboard.json` | `mqtt`, `logging`, `dashboard` |
| Hooks | `vauxhall_hooks.json` | `mqtt`, `logging` |

The hooks read only
`~/.config/vauxhall/vauxhall_hooks.json` (on Windows,
`%USERPROFILE%\.config\vauxhall\`). They run in the agent's workspace, and a
`vauxhall_hooks.json` there, for example one in a cloned repository, could
otherwise send telemetry and your broker password to any broker. A hook that
finds one ignores it and prints a warning on stderr.

`VAUXHALL_*` environment variables still apply, wherever they come from,
including an agent's project settings in the workspace (such as the `env` of
Claude Code's `.claude/settings.json`). Settings that can set environment
variables can also register hooks that run any command, so trust a
workspace's agent settings the way you trust its code.

The dashboard looks for its file in two places and uses only the first one it
finds:

1. The current directory.
2. `~/.config/vauxhall/`.

The files are not merged: a file in the current directory hides the per-user
file entirely. For each field, an environment variable overrides the file,
which overrides the default. See `vauxhall_dashboard.json.example` and
`vauxhall_hooks.json.example` for complete files with every default.

## Fields

| Section | Field | Environment variable | Default | Valid values |
| --- | --- | --- | --- | --- |
| `mqtt` | `host` | `VAUXHALL_MQTT_HOST` | `localhost` | Non-empty string |
| `mqtt` | `port` | `VAUXHALL_MQTT_PORT` | `1883` | Integer 1–65535 |
| `mqtt` | `keepalive` | `VAUXHALL_MQTT_KEEPALIVE` | `60` | Integer 0–65535; at least 1 with `tls`. Hooks always use 1 (see [integrations.md](integrations.md#python-client)). |
| `mqtt` | `tls` | `VAUXHALL_MQTT_TLS` | `false` | Boolean |
| `mqtt` | `ca_certs` | `VAUXHALL_MQTT_CA_CERTS` | empty (system trust store) | Absolute path of a readable file; needs `tls` |
| `mqtt` | `username` | `VAUXHALL_MQTT_USERNAME` | empty (none) | String |
| `mqtt` | `password_file` | `VAUXHALL_MQTT_PASSWORD_FILE` | empty (none) | Absolute path of a readable file holding the password; needs `username` |
| `mqtt` | `certfile` | `VAUXHALL_MQTT_CERTFILE` | empty (none) | Absolute path of a readable client certificate; needs `keyfile` and `tls` |
| `mqtt` | `keyfile` | `VAUXHALL_MQTT_KEYFILE` | empty (none) | Absolute path of the client certificate's unencrypted key; needs `certfile` |
| `logging` | `level` | `VAUXHALL_LOGGING_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR`, or `CRITICAL` |
| `dashboard` | `port` | `VAUXHALL_DASHBOARD_PORT` | `8080` | Integer 1–65535 |
| `dashboard` | `debug` | `VAUXHALL_DASHBOARD_DEBUG` | `false` | Boolean (`true`/`false`, `1`/`0`, or `yes`/`no`) |
| `dashboard` | `window_title` | `VAUXHALL_DASHBOARD_WINDOW_TITLE` | `Vauxhall Agent Dashboard` | Non-empty string |
| `dashboard` | `width` | `VAUXHALL_DASHBOARD_WIDTH` | `1000` | Integer 320–16384 |
| `dashboard` | `height` | `VAUXHALL_DASHBOARD_HEIGHT` | `800` | Integer 320–16384 |
| `dashboard` | `stale_threshold` | `VAUXHALL_DASHBOARD_STALE_THRESHOLD` | `120` | Integer 1–86400 seconds |
| `dashboard` | `pending_update_limit` | `VAUXHALL_DASHBOARD_PENDING_UPDATE_LIMIT` | `500` | Integer 1–10000 |
| `dashboard` | `max_active_agents` | `VAUXHALL_DASHBOARD_MAX_ACTIVE_AGENTS` | `100` | Integer 1–1000 |
| `dashboard` | `max_payload_bytes` | `VAUXHALL_DASHBOARD_MAX_PAYLOAD_BYTES` | `65536` | Integer 1024–1048576 bytes |
| `dashboard` | `agent_denylist` | Not settable via environment variable | `[]` | List of agent names |
| `dashboard` | `graphics_backend` | `VAUXHALL_DASHBOARD_GRAPHICS_BACKEND` | `auto` | `auto`, `vulkan`, `opengl`, or `software`; see [Graphics backend](#graphics-backend) |

Invalid values (malformed JSON, non-object sections, wrong types, out-of-range
values, or unparsable environment values) stop the dashboard at startup. The
error names the environment variable or file path, the field, the value, and
the expected constraint. Hooks print the error to stderr and still return valid
protocol JSON. See [remote-deployment.md](remote-deployment.md) for how to reach
a remote broker safely.

### MQTT credentials and TLS

With `tls` on, the client verifies the broker's certificate chain and host
name against `ca_certs`, or the system trust store when it is empty. There is
no option to skip verification.

The password is never a configuration field, so it can't be committed with a
`vauxhall_hooks.json` or shown in the settings dialog. Set it with the
`VAUXHALL_MQTT_PASSWORD` environment variable, or put it in the file named by
`password_file`, whose trailing newline is ignored. The environment variable
wins when both are set. Both need `username`.

### Graphics backend

`dashboard.graphics_backend` chooses how the window draws the page:

| Value | Effect |
| --- | --- |
| `auto` | Vulkan on Linux, where the OpenGL default can leave the window blank on Wayland. Qt's own choice elsewhere: Metal on macOS, Direct3D on Windows. |
| `vulkan` | Vulkan on every platform. |
| `opengl` | OpenGL, Qt's default on Linux. |
| `software` | No GPU: adds `--disable-gpu` to the embedded browser's flags. Slower, but works without a usable GPU. |

Before choosing Vulkan, the dashboard checks that a Vulkan driver reports a
device. If none does, it logs `Vulkan is not available` and lets Qt choose.

If you set `QSG_RHI_BACKEND` yourself, the dashboard leaves the graphics setup
to you and ignores this setting. See
[troubleshooting.md](troubleshooting.md#dashboard-startup) for a blank window.

### Launched agents

An agent started with **New agent…** runs in a tmux session of its own, or in a GNU
Screen session if tmux isn't installed:

- It gets the dashboard's environment, without its `VAUXHALL_*` and Qt
  variables. A tmux server that already runs keeps its own environment instead,
  so an agent can miss a variable, or a `PATH` entry, that the dashboard has.
- In GNU Screen, it doesn't get `COLORTERM`, because Screen garbles 24-bit
  colors.
- Its hooks therefore don't get a broker that you set for the dashboard with
  `VAUXHALL_MQTT_*`. Put the hooks' settings in
  `~/.config/vauxhall/vauxhall_hooks.json`.
- Its shell must understand `&&`, as bash, zsh, and fish 3 or newer do.
- The dashboard shows only sessions launched on the same machine, known by its
  machine ID, and with the same `TMUX_TMPDIR`. Each combination has a session
  list of its own, so if either changes, running agents disappear from the
  dashboard; see
  [troubleshooting.md](troubleshooting.md#launched-agents-and-terminals).

### Other environment variables

| Variable | Used by | Meaning |
| --- | --- | --- |
| `VAUXHALL_TUNNEL_SESSION` | Hooks | The terminal session the agent runs in. The dashboard sets it for agents it launches; don't set it yourself. See [integrations.md](integrations.md#telemetry-schema). |
| `VAUXHALL_SESSION_ID` | Hooks | Session ID to use when the agent's hook event has neither a session ID nor a transcript path. Without any of the three, the hook skips the event. Set it per session, not once in a shell profile: sessions of one agent that share it share one card, even in different workspaces. |

`dashboard.port` is the port of the dashboard's own UI server, which listens
only on `127.0.0.1`. It is unrelated to the MQTT port. If another program
holds the port, the dashboard logs an error and exits rather than load that
program's page.

### Saving configuration from code

`vauxhall.core.config_store` saves configuration for the settings dialog and
for other tools:

- `save_user_config(filename, config_type, changes)` always writes the per-user
  file `~/.config/vauxhall/<filename>`. It merges the changes into the existing
  file, keeps other keys, removes values equal to their defaults, validates the
  result with the same loader the dashboard or hooks use, and replaces the file
  atomically.
- `field_sources(filename, config_type)` reports whether each field comes from
  an environment variable, a file, or its default, and whether saving can
  change it.

A dashboard field can't be saved when an environment variable sets it, or
when a `vauxhall_dashboard.json` exists in the current directory, because that
file hides the per-user file entirely. The hooks file is checked without the
saving process's environment variables, because hooks run in the agents'
environments: it must be valid on its own, and a variable such as
`VAUXHALL_MQTT_HOST` doesn't make its fields read-only. Unknown or read-only fields, malformed files, and
invalid values raise `ConfigurationError` and leave the file unchanged.

## Settings dialog

The ⚙️ toolbar button opens a dialog with one row per field. Each row shows
where the value comes from (default, file, or environment) and has a reset
button. Fields set by an environment variable, and every field when a
`vauxhall_dashboard.json` exists in the current directory, are read-only.
Values are checked as you type and again when saving; if anything is invalid,
nothing is saved.

Saved changes take effect as follows:

| When | Fields |
| --- | --- |
| Immediately | `logging.level`, `dashboard.stale_threshold`, `dashboard.max_active_agents`, `dashboard.max_payload_bytes`, `dashboard.agent_denylist` |
| After reconnecting to the broker | `mqtt.host`, `mqtt.port`, `mqtt.keepalive`, `mqtt.tls`, `mqtt.ca_certs`, `mqtt.username`, `mqtt.password_file`, `mqtt.certfile`, `mqtt.keyfile` |
| After restarting Vauxhall | `dashboard.port`, `dashboard.debug`, `dashboard.window_title`, `dashboard.width`, `dashboard.height`, `dashboard.pending_update_limit`, `dashboard.graphics_backend` |

Lowering `max_active_agents` removes the least recently seen surplus cards
right away. When the broker's `host`, `port`, `keepalive`, `tls`, or `ca_certs` in the
dialog differ from the ones the hooks use, including after a reset,
**Also update hooks configuration** saves the differing values to
`~/.config/vauxhall/vauxhall_hooks.json`, even if the dashboard's own values
are unchanged. The user name, password file, and client certificate are never copied,
because the dashboard and the hooks should use different broker identities. Both
files are validated before either is written. The hooks file is validated
without the dashboard's environment variables, so a dashboard that gets `tls`
from `VAUXHALL_MQTT_TLS` cannot write `ca_certs` to a hooks file that lacks
`tls`. This restriction does not affect hooks that receive `VAUXHALL_MQTT_*`
variables or run on another host. The option is disabled, with the reason
shown, when the hooks file is malformed or invalid on its own.

### Denylisted agents

Each card's ⋮ menu has **Add agent to denylist**, which adds the agent's name
(not its workspace or session) to `dashboard.agent_denylist` and saves it
through the same settings pipeline. A denylisted agent's telemetry is dropped
before it reaches the dashboard, so no card for it is created; any of its
cards already on screen are removed immediately. The settings dialog lists
denylisted agents, each with a **Remove** button, below the regular fields.
Like any other field, the denylist is read-only, with the buttons disabled
and a reason shown, when a `vauxhall_dashboard.json` in the current directory
takes precedence over the per-user file.

Denylisting an agent also hides the terminals of the ones you
[launched](../README.md#launching-agents), and the dashboard then refuses to
open, control, end, or launch that agent. Agents that already run keep
running. To get their terminals back, remove the name from the denylist.

## Remembered view

The dashboard keeps view preferences in `~/.config/vauxhall/dashboard_state.json`,
separate from the configuration files. It writes this file itself; you don't
need to edit it.

- **Theme, sort order, history state filter, attention first, and notify** are
  saved half a second after you change them, or right away when the dashboard
  closes. A change you make before the saved preferences load is kept. The
  search text is not saved.
- **The last directory chosen for Install Hooks… or New agent…** is saved when
  you choose it. The picker opens there, or at your home directory once it no
  longer exists.
- **Window size, position, and maximized state** are saved when the dashboard
  closes. A saved size replaces `dashboard.width` and `dashboard.height`, which
  only set the size on first start. A size outside their limits (320 to
  16,384 pixels) is saved as the nearest limit. A saved position is used only
  if the window's top edge would still be on a connected screen. A maximized
  window keeps the normal size and position it had when the dashboard started,
  so if you move it to another monitor before maximizing, it reopens on the
  first one.
- **Theme on first paint**: the theme is also kept in the page's local storage,
  so the dashboard starts with the right theme before the state file is read.

Unknown keys and invalid values are ignored. An unreadable or corrupt file is
logged and treated as empty.

Separately, `~/.config/vauxhall/dashboard_cards.json` keeps each card's
identity (agent and session ID) with its latest workspace, last known state,
env, and last-seen time, so the grid is redrawn on the next start; a restored card shows no
activity log until its agent reports again. The dashboard saves this file 500 ms
after a card is added, updated, or removed, or immediately when the dashboard
closes. **Clear** and **Clear Stale** remove the matching cards from this file
too. No prompt, message, command, error, token, or history content is ever
written here; see [privacy.md](privacy.md#retention).

## Files Vauxhall writes

| Path | Written by | Contents |
| --- | --- | --- |
| `~/.config/vauxhall/vauxhall_dashboard.json` | Settings dialog | Changed dashboard settings |
| `~/.config/vauxhall/vauxhall_hooks.json` | Settings dialog, when **Also update hooks configuration** is checked | Changed hook MQTT settings |
| `~/.config/vauxhall/dashboard_state.json` | Dashboard | Theme, sort order, history filter, attention first, notify, window geometry |
| `~/.config/vauxhall/dashboard_cards.json` | Dashboard | Card identities (agent, session ID), with latest workspace, last known state, env, last-seen time |
| `~/.config/vauxhall/dashboard.lock` | Dashboard, while it runs | Its process ID, host name, and program name, so a second dashboard is refused |
| `~/.config/vauxhall/terminals-<hash>.json`, with `.lock` files | Dashboard, for launched agents | Each session's handle, directory, session name, agent, and linked card (agent, session ID); the dashboard removes the entry after the session ends |
| `diavlos-session-*` directories in the system temporary directory | diavlos, for launched agents | Session files; removed with the record |
| `<workspace>/.vauxhall-venv/` | `vauxhall-hook-install` | The isolated environment the hooks run from |
| `.claude/settings.local.json`, `.codex/hooks.json`, `.gemini/settings.json` | `vauxhall-hook-install` | Hook registrations, with a `.bak` copy of the file (`{}` if there was none); an existing `.bak` is never replaced |
| `vauxhall-*` directories in the system temporary directory | Hooks | Tool start times and partial assistant messages; see [privacy.md](privacy.md#on-disk) |

Each JSON file above is replaced atomically. A file in `~/.config/vauxhall`
that is a symlink, for example into a dotfiles repository, has its target
replaced, and the link is kept. A symlinked agent settings file in a
workspace is replaced by a regular file instead, because a cloned repository
could point the link at any of your files.

Telemetry content (prompts, messages, commands, tool arguments, errors,
tokens, duration, activity history) is never written to disk by Vauxhall;
see [privacy.md](privacy.md).

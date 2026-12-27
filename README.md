<p align="center">
  <a href="https://github.com/ipapadop/vauxhall">
    <img src="vauxhall/dashboard/ui/logo.svg" width="150" alt="Vauxhall Logo">
  </a>
</p>

# Vauxhall Agent Dashboard

Vauxhall is a desktop dashboard that shows what your coding agents are doing.
It has built-in hooks for Claude Code, Codex, and Gemini CLI, and any other
agent can report to it through a small Python client or plain MQTT. The hooks
publish telemetry to an MQTT broker, and the dashboard shows each agent
session as a card in a grid.

> [!IMPORTANT]
> Vauxhall is **alpha** software. Interfaces can change between minor
> releases, the default MQTT connection has no authentication or encryption,
> and the hooks publish prompts and commands. Read
> [Known limitations](#known-limitations) and [docs/privacy.md](docs/privacy.md)
> before using it with sensitive work.

<p align="center">
  <img src="docs/dashboard.png" width="900"
       alt="The Vauxhall dashboard showing six agent session cards: a Claude Code session thinking, a Claude Code session waiting for input, a Codex session waiting for input, an idle Codex session, a Gemini CLI session in error, and a Gemini CLI session waiting for input. The waiting Claude Code card and the idle Codex card have a terminal button.">
</p>

## Features

- **Live state**: Cards indicate their current state through color: green for
  Acting and Thinking, amber for Waiting for Input (and Input Required), red
  for Error, and unaccented for Idle.
- **Session-aware cards**: Cards are keyed by agent and session ID, so
  concurrent sessions in one workspace stay separate. A session that changes
  directory keeps its card, which updates to show the latest path. A session
  ended by `/clear`, or left for another by Claude Code's `/resume`, is removed,
  because the agent continues under another session ID. The dashboard keeps up to
  100 cards by default, evicting the least recently seen card at capacity.
- **Activity log**: Each card shows its last 5 events, including agent messages,
  with `[HH:mm:ss]` timestamps, token and duration badges for the latest
  operation, and a LOCAL or REMOTE badge.
- **Activity pane**: Clicking a card opens a resizable pane with a timeline of
  its last 20 events. Each event has a bar colored by state (blue Thinking,
  green Acting, amber Waiting, red Error, gray Idle) sized by time spent in that
  state. For the newest event, the timer counts live alongside any duration
  reported by the tool. Durations measure frontend arrival time, so events
  delivered together appear instantaneous. The pane updates live, supports
  filtering by state and text, and pauses auto-scroll while hovered.
- **Search and sort**: Filter cards by agent name or workspace path, and sort by
  name, recent activity, status, or latest token count. An **Attention first**
  checkbox ranks cards in an error or waiting state before the rest, on top
  of whatever sort is chosen.
- **Fleet summary**: A bar under the header shows the total card count, how
  many need attention, how many are stale, and the combined tokens across
  every card's last operation.
- **Notifications**: A **Notify me** checkbox, off by default, shows a
  desktop notification each time a card starts needing attention (moves into
  an error or waiting state).
- **Stale detection**: Cards show a "last seen" timer and turn gray after the
  stale threshold (120 seconds by default). **Clear Stale** removes them.
- **Copy workspace**: The activity pane's **Copy path** button copies the
  card's raw workspace path. The workspace path on each card is a button that
  opens the pane, so it works from the keyboard.
- **Per-agent menu**: A card's ⋮ button can hide that card until its next
  event, or add the agent to a denylist saved in the dashboard configuration.
  The dashboard drops telemetry for denylisted agents and removes their
  cards until they are removed from settings.
- **Install hooks**: **Install Hooks…** picks a local workspace, shows which
  agents it uses and which already have hooks, and installs or reinstalls
  the ones you tick; see [Installing agent hooks](#installing-agent-hooks).
- **Launch agents and use their terminals** (Linux with tmux): **New agent…**
  starts Claude Code, Codex, or Gemini CLI in a directory you choose. The
  agent's card gets a `>_` button that opens its terminal, where you can
  watch it, or take control and answer it. **End agent…** in the card's ⋮
  menu stops it; closing the dashboard doesn't. See
  [Launching agents](#launching-agents).
- **Keyboard and screen reader support**: Every control is a real button or a
  labeled form control. The activity pane and settings dialog are native dialogs
  that close on Escape and return focus to the control that opened them; in a
  terminal you control, Escape goes to the agent. The
  connection line is a live region, focus is always visible, and card movement
  and the pane's opening animation stop when the system requests reduced
  motion.
- **Settings**: The ⚙️ button opens a settings dialog that saves to
  `~/.config/vauxhall/`, applies most changes without a restart, and can also
  update the hooks configuration.
- **Remembered view**: The theme, sort order, history state filter, attention
  first and notify checkboxes, and window size, position, and maximized state
  are restored the next time the dashboard starts.
- **Claude Code, Codex, and Gemini CLI hooks**: Installers register hooks that
  report prompts, assistant messages, tool activity, permission waits, tool
  outcomes (completed, failed, cancelled, or result unavailable), and idle
  state. Tool results are never published. Text fields are limited to 4,096
  characters per event; longer text ends with an ellipsis, except Gemini CLI's
  `args` object, which is omitted when oversized. Workspace paths over 4,096
  characters preserve their start, end, and a SHA-256 hash.
- **Safe handling**: Telemetry is validated and size-limited, rendered as text,
  and never turned into shell commands. Hooks always return valid protocol JSON,
  even when telemetry fails.

## First run

This path runs everything on one machine and ends with a test card on the
dashboard. It takes a few minutes, most of it downloading Qt.

**1. Install and start Mosquitto**, the MQTT broker, with its command-line
clients:

```bash
# macOS
brew install mosquitto && brew services start mosquitto
# Debian and Ubuntu (the package starts the broker as a service)
sudo apt install mosquitto mosquitto-clients
# Windows: run the installer from https://mosquitto.org/download/
```

Mosquitto 2 listens only on `localhost:1883` by default, which is what
Vauxhall expects. Keep it that way; see [docs/privacy.md](docs/privacy.md).

**2. Install Vauxhall** with [pipx](https://pipx.pypa.io/), which puts the
`vauxhall` and `vauxhall-hook-install` commands on your `PATH`:

```bash
pipx install "vauxhall[dashboard] @ git+https://github.com/ipapadop/vauxhall.git"
```

**3. Start the dashboard:**

```bash
vauxhall
```

The status line at the top shows `Connected to Agent Fleet` once it reaches
the broker.

**4. Send a test event** from another terminal:

```bash
mosquitto_pub -h localhost -q 1 -t vauxhall/agents/Hello/activity -m '{"schema_version": 1, "agent": "Hello", "workspace": "/tmp/hello", "session_id": "first-run", "state": "Thinking", "details": {"status": "It works"}}'
```

A green **Hello** card appears with `It works` in its activity log. On
Windows, save the JSON to `hello.json` and run
`mosquitto_pub -h localhost -q 1 -t vauxhall/agents/Hello/activity -f hello.json`
from the Mosquitto installation directory.

**5. Connect an agent.** In a project you work on with Claude Code, Codex, or
Gemini CLI, install the hooks for the agents you use and restart them:

```bash
cd /path/to/project
vauxhall-hook-install claude codex gemini
```

The installer creates `.vauxhall-venv` in the project; add it to
`.gitignore`. Codex also asks you to trust the new hooks: open `/hooks` in
Codex. Start a session and its card appears on the dashboard.

If a step doesn't work, see [docs/troubleshooting.md](docs/troubleshooting.md).

## Installation

Vauxhall is installed from GitHub for now; it isn't on PyPI yet. Every install
command below needs Git. To install a release or another branch, tag, or
commit, add `@<ref>` to the URL, for example
`git+https://github.com/ipapadop/vauxhall.git@v0.1.0`.

| Machine | Install |
| --- | --- |
| Dashboard | `pipx install "vauxhall[dashboard] @ git+https://github.com/ipapadop/vauxhall.git"` |
| Agents only | `pipx install "vauxhall[hooks] @ git+https://github.com/ipapadop/vauxhall.git"` |

The `hooks` extra installs only `paho-mqtt`. Without pipx, install either one
with `pip` into a virtual environment of your own. From a clone, run
`pip install ".[dashboard]"` or `pip install ".[hooks]"`. Each GitHub release
also carries a wheel and a source archive, with a `SHA256SUMS` file to check
them.

**The dashboard's download is large.** The desktop window runs on Qt through
PySide6, a download of about 260 MB on Linux and Windows and 450 MB on macOS,
and about 670 MB once installed. Machines that only run agents need just the
`hooks` extra, which is under 1 MB.

## Compatibility

Requirements:

- Python 3.11, 3.12, 3.13, or 3.14 (hooks only)
- An MQTT broker, such as [Mosquitto](https://mosquitto.org/) 2

| | Dashboard | Hooks |
| --- | --- | --- |
| Python | 3.11 - 3.13 | 3.11 - 3.14 |
| Linux | glibc 2.28+ on x86-64, glibc 2.39+ on ARM64 | any |
| macOS | 12 or newer, Intel or Apple silicon | any |
| Windows | 10 or newer, x86-64 or ARM64 | any |

Launching agents and their terminals need Linux and
[tmux](https://github.com/tmux/tmux) 2.1 or newer. The dashboard install includes
[diavlos](https://github.com/ipapadop/diavlos), which manages the sessions, on
Linux with Python 3.11 to 3.13. Everything else works without them.

The hooks depend only on `paho-mqtt`, which is pure Python, so they run
anywhere a supported Python does. The dashboard's reach is narrower because
`pyloid` pins `pyside6==6.9.2`, which ships binary wheels only for the
platforms above, and supports Python up to 3.13; on 3.14 the `dashboard`
extra installs nothing. CI runs the full test suite on Python 3.11 to 3.13 on
Linux and on Python 3.13 on macOS and Windows, the suite without the
dashboard tests that need Pyloid on Python 3.14 on Linux, and starts the
packaged dashboard on all three.

| Agent | Integration | Settings file written | Needs |
| --- | --- | --- | --- |
| Claude Code | Built in | `.claude/settings.local.json` | A release with command hooks, including `MessageDisplay`, `PostCompact`, and `StopFailure` |
| Codex | Built in | `.codex/hooks.json` | A release with the stable `hooks` feature, including `Interrupt` and `SubagentStart` |
| Gemini CLI | Built in | `.gemini/settings.json` | A release with hooks, including `AfterModel` and `PreCompress` |
| Anything else | `publish()` or raw MQTT | None | Python 3.11+, or any MQTT client |

The hooks follow each agent's documented hook format. An agent release
without one of the events still works, without that event's updates. The
release notes record the agent versions each Vauxhall release was checked
with.

## Usage

### Running the dashboard

Run `vauxhall`, or `uv run vauxhall` from a source checkout. Clicking a card
opens its activity pane; the ⚙️ button opens the settings dialog. See
[docs/configuration.md](docs/configuration.md) for every setting.

### Installing agent hooks

Run the installer from the agent's workspace, naming each agent to install:

```bash
# One agent
vauxhall-hook-install claude

# Several agents at once, sharing one hooks environment
vauxhall-hook-install claude codex gemini
```

The agents are `claude`, `codex`, and `gemini`; at least one is required.

To install from the dashboard instead, click **Install Hooks…** and choose
the workspace. The dialog lists each agent: agents whose config directory
(`.claude/`, `.codex/`, or `.gemini/`) exists and that have no Vauxhall hooks
start ticked, and agents that already have them can be ticked to reinstall.
**Install** runs `vauxhall-hook-install` in that directory and shows its
output as it runs; **Choose another directory…** installs into the next
workspace without closing the dialog. The picker opens at the last chosen
directory. The workspace must be on the dashboard's machine.

The installer recreates `.vauxhall-venv` in the workspace and installs
Vauxhall into it from the same source as the running copy: the same Git
commit, local directory, or wheel file, or otherwise the matching PyPI
release. Agents named in one command share that environment, so it is built
once however many you install. The installer then registers hooks that run
the installed hook module, so the hooks don't run code from a source
checkout. If building the environment fails, for example because pip can't
reach the package, the installer shows pip's error, puts back the previous
`.vauxhall-venv` if there was one, and changes no settings. A copy of the
environment left by an interrupted install is put back or removed on the
next run. Before
changing an existing hook or settings file, the installer backs it up and
validates it. Every named agent's settings are validated before the
environment is built, so an invalid file leaves them all unchanged and exits
with an error. Reinstalling replaces only Vauxhall's own handlers and writes
each file atomically, preserving unrelated settings and hooks. For Claude Code
the installer writes `.claude/settings.local.json`; restart Claude Code or open
`/hooks` to apply the hooks. For Codex, open `/hooks` after installing to
review and trust the new project hooks. For Gemini CLI, trust the workspace folder
when prompted so Gemini runs the hooks.

Run the installer again to enable assistant messages in existing workspaces.
Claude Code and Gemini CLI report completed messages during a turn. Codex
reports its final reply from the `Stop` hook and reads interim commentary from
its local session record when a later hook runs. Codex interim messages are
best effort because the record format can change and writes may lag hook events.

See [docs/integrations.md](docs/integrations.md) for event mappings, manual
configuration, the telemetry schema, and integrating other agents.

### Launching agents

On Linux with tmux, **New agent…** starts an agent on the dashboard's machine:

1. Choose the directory, then the agent. Install its hooks there first, or its
   card shows no activity. Reinstall hooks that an older version of Vauxhall
   installed, or the agent gets a second card without a terminal.
2. The agent's terminal opens in the activity pane. Agents often ask to trust a
   new directory first: click **Take control** and answer.
3. When the agent's hooks report, its card replaces the `No telemetry yet`
   card. The `>_` button opens the terminal again.

A terminal opens view-only. After **Take control**, every key goes to the
agent, including Escape and Tab; Ctrl+Shift+F6 or **Release keyboard** leaves
the terminal, and **Release control** makes it view-only again.

Closing the pane or the dashboard leaves the agent running in its tmux
session, and the next start of the dashboard finds it. To stop it, quit it in
its terminal, or choose **End agent…** in the card's ⋮ menu.

- Only agents started with **New agent…** get a terminal.
- The dashboard connects to one terminal at a time, only while it shows it.
  Opening a terminal resizes the agent's tmux window to the pane.
- Launched agents don't get the dashboard's `VAUXHALL_*` variables; see
  [docs/configuration.md](docs/configuration.md#launched-agents).
- After a new conversation in Codex, or a `/clear` while the dashboard is
  closed, the terminal button stays on the earlier card. A session resumed in a
  second launched terminal stays linked to the first while that one runs.
- The **Terminal** tab and the **End agent…** dialog name the launched agent,
  its directory, and its terminal. Check them if others can publish to your
  broker; see [docs/integrations.md](docs/integrations.md#telemetry-schema).
- Launching Gemini CLI hasn't been checked with a real Gemini CLI.

See [docs/troubleshooting.md](docs/troubleshooting.md#launched-agents-and-terminals)
if an agent doesn't start or its terminal is missing.

### Monitoring agents on other machines

Keep the broker on the dashboard machine's loopback interface and forward it
to each agent machine over SSH. [docs/remote-deployment.md](docs/remote-deployment.md)
has the commands.

### Simulating agents

To try the dashboard without real agents, publish mock telemetry from a source
checkout:

```bash
uv run python scripts/simulate_agent.py -n 5 -t 20
```

- `-n`, `--num-agents`: Number of concurrent agents (default 1).
- `-t`, `--num-transitions`: Events per agent (default 5).
- `--host`, `--port`: The broker (default `localhost:1883`). The simulator
  ignores the hooks' configured broker, `VAUXHALL_MQTT_HOST`, and
  `VAUXHALL_MQTT_PORT`, so mock telemetry reaches another broker only when
  you name it here; the hooks' credentials and TLS settings still apply.

## Uninstalling

### Hooks

In each workspace where you installed hooks:

1. **Remove the handlers** from the agent's settings file:
   `.claude/settings.local.json`, `.codex/hooks.json`, or
   `.gemini/settings.json`. Delete every handler whose `command` ends with
   `-m vauxhall.hooks.<agent>.telemetry_hook`, then any matcher group or event
   left empty. On Windows, the installer's commands start with
   `powershell.exe -NoProfile -NonInteractive -EncodedCommand`. If the `.bak`
   next to it holds only `{}`, the installer created the file, and you can
   delete the file instead. Codex's installer also added a top-level
   `"description"`, which you can delete.
2. **Remove the hook environment**: `rm -rf .vauxhall-venv`, or
   `Remove-Item -Recurse -Force .vauxhall-venv` in PowerShell. Do this after
   step 1; otherwise the agent reports a failing hook on every event.
3. **Restart the agent.** Delete the `.bak` backups once you no longer need
   them. The installer never replaces an existing backup, so a reinstall
   keeps the original settings.

### Vauxhall

```bash
pipx uninstall vauxhall
rm -rf ~/.config/vauxhall   # settings and remembered view
```

End agents that you launched from the dashboard first; uninstalling doesn't
stop them. Their session list, `~/.local/state/diavlos`, is shared with
`diavlos-cli`, so delete it only if you don't use that.

Temporary files are in `vauxhall-*` directories in the system temporary
directory; see [docs/privacy.md](docs/privacy.md#on-disk).

## Privacy and security

The hooks publish your prompts, shell commands, assistant messages, tool names,
and workspace paths, and Gemini CLI's hook publishes the complete input of
every tool call. Anyone who can connect to the broker can read all of it.
Tool output is never published. The dashboard keeps telemetry content in
memory only; it saves each card's identity and last known state, not its
content, to disk so the grid survives a restart; see
[docs/privacy.md](docs/privacy.md#retention). The dashboard can type only into
agents it launched, and never stores, logs, or publishes terminal output.

- Use the unauthenticated `localhost:1883` default for local development only.
- Reach remote agents over SSH, as in
  [docs/remote-deployment.md](docs/remote-deployment.md); never expose the
  broker on a network.
- [docs/privacy.md](docs/privacy.md) lists every field each integration
  publishes, where data is kept, and how to limit it.

Report vulnerabilities through the repository's
[security advisories](https://github.com/ipapadop/vauxhall/security/advisories).

## Known limitations

- **Alpha**: while the version is `0.x`, a minor release can break
  compatibility; see the [versioning policy](docs/releasing.md#versioning-policy).
- **MQTT is unauthenticated by default.** Remote agents need an SSH tunnel or
  a broker configured for TLS and passwords; see
  [docs/remote-deployment.md](docs/remote-deployment.md).
- **No per-field privacy controls**, and the Gemini CLI hook publishes whole
  tool inputs (issue #3).
- **Not on PyPI yet**; install from GitHub.
- **No uninstall command**; hooks are removed by hand, as above.
- **Agent gaps**: Claude Code has no interrupt event and hooks don't see token
  counts; Codex doesn't report Bash exit codes to hooks, so those calls show
  `result unavailable`, and its interim messages are best effort; Gemini CLI
  can't tell identical overlapping tool calls apart, so their durations may
  be swapped. See [docs/integrations.md](docs/integrations.md).
- **LOCAL/REMOTE badge**: built-in hooks don't send `env`, so the badge is
  inferred from the workspace path, and remote workspaces under `/home` show
  LOCAL. A card linked to an agent launched from the dashboard shows LOCAL
  unless its events report another `env`.
- **Card content isn't stored**: a card's activity log and history are lost
  when the dashboard exits; only its identity and last known state persist
  across restarts, never prompt, message, command, error, token, or history
  content. See [docs/privacy.md](docs/privacy.md#retention).
- **Terminals** are for agents launched from the dashboard, on Linux with tmux.
  Their output isn't exposed to screen readers.
- **Dashboard platforms** are limited to those PySide6 6.9.2 supports, and Qt
  is a large download.

## Documentation

| Document | Contents |
| --- | --- |
| [docs/integrations.md](docs/integrations.md) | Telemetry schema, states, each agent's event mapping and manual setup, and publishing from other agents |
| [docs/configuration.md](docs/configuration.md) | Configuration files, environment variables, precedence, defaults, and the settings dialog |
| [docs/privacy.md](docs/privacy.md) | Every field collected, retention, and broker exposure |
| [docs/remote-deployment.md](docs/remote-deployment.md) | Monitoring agents on other machines over SSH |
| [docs/troubleshooting.md](docs/troubleshooting.md) | Broker, dashboard, hook, and trust problems |
| [docs/comparison.md](docs/comparison.md) | How Vauxhall compares with similar agent dashboards |
| [docs/releasing.md](docs/releasing.md) | Versioning and compatibility policy |
| [CHANGELOG.md](CHANGELOG.md) | Changes in each release |
| [CONTRIBUTING.md](CONTRIBUTING.md) | Setup, checks, and the rules for commits, pull requests, and the changelog |
| [AGENTS.md](AGENTS.md) | Architecture, project structure, the dashboard's behavior contract and internals, and the rules for developing and releasing Vauxhall |

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) to set up the project, check a change,
and submit it. [AGENTS.md](AGENTS.md) has the architecture, project structure,
and the rules for developing, testing, and releasing Vauxhall.

## License

MIT

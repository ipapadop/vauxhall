<!--
SPDX-FileCopyrightText: 2026 Yiannis Papadopoulos <2738325+ipapadop@users.noreply.github.com>
SPDX-License-Identifier: MIT
-->

# Troubleshooting

Two tools find most problems. `mosquitto_sub`, which ships with Mosquitto,
shows every message that reaches the broker:

```bash
mosquitto_sub -h localhost -t 'vauxhall/agents/#' -v
```

And every hook can be run by hand, with debug logging, from the workspace:

```bash
echo '{"hook_event_name": "Stop", "session_id": "test", "cwd": "'"$PWD"'"}' |
  VAUXHALL_LOGGING_LEVEL=DEBUG \
  .vauxhall-venv/bin/python -P -m vauxhall.hooks.claude.telemetry_hook
```

It prints `{}` on stdout and logs to stderr either
`Successfully sent telemetry ...` or `Failed to connect telemetry client ...`.
Replace `claude` with `codex` or `gemini` to run the other hooks.

## Broker connection

**The dashboard's status line keeps retrying.** The dashboard can't reach the
broker at `mqtt.host`:`mqtt.port` (`localhost:1883` by default).

- Check that Mosquitto is running: `mosquitto -v` in a terminal, or
  `systemctl status mosquitto` if it runs as a service.
- Check that something listens on the port: `ss -ltn | grep 1883` on Linux,
  `lsof -iTCP:1883 -sTCP:LISTEN` on macOS, or
  `Get-NetTCPConnection -LocalPort 1883` in PowerShell.
- If the broker is on another machine, it listens only on that machine's
  loopback, as it should. Use an SSH tunnel as described in
  [remote-deployment.md](remote-deployment.md).

**Mosquitto says `Address already in use`.** Another broker, often the system
service installed with the package, already has the port. Use that one, or stop
it first.

**Hooks report `Failed to connect telemetry client`.** The same checks apply
on the agent machine. The hooks read their own configuration, not the
dashboard's: check `VAUXHALL_MQTT_HOST` and `VAUXHALL_MQTT_PORT`, then
`~/.config/vauxhall/vauxhall_hooks.json`. A `vauxhall_hooks.json` in the
workspace is ignored, with an `Ignoring ...` warning on stderr; move its
settings to the per-user file. If the dashboard's settings dialog changed the broker, check
**Also update hooks configuration** to copy the change to the hooks.

## Dashboard startup

**`No matching distribution found for pyside6`** while installing. The
dashboard needs a platform that PySide6 6.9.2 ships wheels for; see the
[compatibility table](../README.md#compatibility). Intel Macs older than
macOS 12 and ARM64 Linux older than glibc 2.39 aren't supported. The hooks
install anywhere.

**`ModuleNotFoundError: No module named 'pyloid'`** when starting `vauxhall`.
The `dashboard` extra isn't installed, or Python is 3.14, where the extra
installs nothing because Pyloid supports only Python 3.13 and older. Install
the dashboard with Python 3.11 to 3.13, such as
`pipx install --python python3.13 "vauxhall[dashboard] @ git+https://github.com/ipapadop/vauxhall.git"`.

**The dashboard exits with a Qt error on Linux**, such as
`libEGL.so.1: cannot open shared object file` or
`Could not load the Qt platform plugin "xcb"`. Qt needs system libraries that
minimal installations lack. On Ubuntu 24.04 or Debian 13:

```bash
sudo apt install libegl1 libgl1 libgbm1 libnss3 libasound2t64 libdbus-1-3 \
  libxkbcommon0 libxkbcommon-x11-0 libxcb-cursor0 libxcomposite1 libxdamage1 \
  libxi6 libxkbfile1 libxrandr2 libxshmfence1 libxtst6
```

On older releases, install `libasound2` instead of `libasound2t64`. Run
`QT_DEBUG_PLUGINS=1 vauxhall` to see which library is missing. The dashboard
is a desktop window: it needs a graphical session, and doesn't run over plain
SSH.

**The dashboard window stays blank**, often with
`Compositor returned null texture` in the log. The page loaded (the log says
`Frontend signaled readiness`), but the window can't display it with the
current graphics backend. This happens with OpenGL on Linux under Wayland,
which is why the default, `auto`, uses Vulkan there. Try, in order:

1. Another [graphics backend](configuration.md#graphics-backend): set
   `dashboard.graphics_backend` to `vulkan`, or to `software` if the machine
   has no usable GPU. For one run:

   ```bash
   VAUXHALL_DASHBOARD_GRAPHICS_BACKEND=software vauxhall
   ```

2. On Linux under Wayland, the X11 compatibility layer (XWayland), which keeps
   the GPU:

   ```bash
   QT_QPA_PLATFORM=xcb vauxhall
   ```

3. Qt's and Chromium's own variables, which take precedence over the setting:
   `QSG_RHI_BACKEND` (`vulkan`, `opengl`, and on other platforms `metal`,
   `d3d11`, or `d3d12`), and `QTWEBENGINE_CHROMIUM_FLAGS`, which the dashboard
   adds after the flags Pyloid sets.

If the log says `Vulkan is not available`, the dashboard found no Vulkan
driver and let Qt choose; use `software` or XWayland.

**The dashboard crashes on a machine without a working GPU**, such as a
virtual machine or a remote desktop, often after
`Unable to initialize SkSurface` or `Context lost`. Set
`dashboard.graphics_backend` to `software`, as above.

**`aiohttp.server: Failed to create request handler with custom kwargs`**
repeats in the log. It is harmless: Pyloid passes aiohttp an option it doesn't
accept, and aiohttp continues without it.

**The dashboard stops with `Invalid configuration value`.** The message names
the environment variable or file, the field, the value, and what is expected.
Fix or remove that value; see [configuration.md](configuration.md).

**The dashboard exits with `Another Vauxhall Dashboard is already running`.**
Only one dashboard runs per user, because two would overwrite each other's
saved view and cards. Switch to the running one. If the process the message
names isn't a dashboard, as after a crash on another host sharing the home
directory, delete the `dashboard.lock` the message names.

**The dashboard exits with `Could not serve the dashboard UI on 127.0.0.1:8080`.**
Another program holds `dashboard.port`, the port of the dashboard's local UI
server. The dashboard refuses to load a page from a port it doesn't hold. Pick
a free one with `VAUXHALL_DASHBOARD_PORT=8181 vauxhall`.

## Hooks

**No card appears for an agent.**

1. Run `mosquitto_sub` as above and use the agent. If messages appear, the
   dashboard isn't connected to the same broker.
2. If nothing appears, run the hook by hand as above.
3. If that works, the agent isn't running the hooks. Check the agent's
   settings file for handlers that run `vauxhall.hooks.<agent>.telemetry_hook`
   and restart the agent. Each agent reads its hooks at startup, and Codex
   also needs them trusted (see below).

**The hook logs `Skipping telemetry: no stable session identity is
available`.** The event had no session ID or transcript path. Set
`VAUXHALL_SESSION_ID` in the agent's environment to a value that is unique per
session. A value shared by two sessions of one agent, even in different
workspaces, merges them into one card.

**The hook command fails with `No such file or directory`.** The workspace
was moved, or `.vauxhall-venv` was deleted or built with a Python that has
since been removed. Run `vauxhall-hook-install <agents>` again in the
workspace; it rebuilds the environment and rewrites the commands.

**`vauxhall-hook-install` exits with an error about the settings file.** The
agent's settings file is not valid JSON, or has an unexpected structure. The
installer leaves every file unchanged; fix the file it names and run it again.
The installer also needs network access, to install Vauxhall into
`.vauxhall-venv` from PyPI, Git, or a local path.

**Cards appear but some events are missing.** Each hook has a 3-second timeout
and waits up to one second for the broker. On a slow link some events can be
dropped; the agent is never blocked. See the known gaps for each agent in
[integrations.md](integrations.md), for example that Claude Code has no
interrupt event.

## Launched agents and terminals

**New agent… says `Terminals need Linux`, `Terminals need tmux`, or
`Terminals need the diavlos package`.** Launching agents works only on Linux.
Install tmux 2.1 or newer with your package manager. The diavlos package comes with the
dashboard on Python 3.11 to 3.13; reinstall Vauxhall if it is missing. Restart
the dashboard afterwards.

**A launch fails with `Diavlos needs tmux 2.1 or later`.** Install a newer tmux.

**Every launch fails with `can't find session: vauxhall-<agent>-<id>`.** Your
tmux configuration probably sets `destroy-unattached` or `exit-unattached`.
A launched session starts with no terminal attached, so either option ends it
before the agent starts. Remove the option from `~/.tmux.conf`, and turn it off
in a tmux server that already runs:

```bash
tmux set-option -g destroy-unattached off
tmux set-option -g exit-unattached off
```

**The terminal shows `claude: not found`**, or the same for another agent. The
program isn't on the `PATH` of the shell in tmux. A tmux server that was
already running keeps the environment it started with. Fix the `PATH` in your
shell's startup file, then end the session and launch again. An agent that you
start by hand in that terminal doesn't get linked to the card.

**The card keeps saying `No telemetry yet`.** Open its terminal: the agent may
be asking to trust the directory or its hooks. If the agent also has a second
card, without a `>_` button, an older version of Vauxhall installed its hooks,
which don't report the terminal: reinstall them with **Install Hooks…** and
restart the agent. Otherwise its hooks aren't installed there, or can't reach
the broker: launched agents don't get the dashboard's `VAUXHALL_MQTT_*`
variables, so use `~/.config/vauxhall/vauxhall_hooks.json`.

**A card has no `>_` button.** Only agents started with **New agent…** have a
terminal. For a launched agent:

- If a `No telemetry yet` card stays beside this one, an older version of
  Vauxhall installed the agent's hooks. Reinstall them with **Install Hooks…**
  and restart the agent.
- If this card continues a launched agent's session, look for the button on
  that agent's earlier card: it stays there after a new conversation in Codex,
  and after a `/clear` while the dashboard was closed.
- If you resumed a session in a second launched terminal, its card keeps the
  first terminal while that one runs. Open the second from its own
  `No telemetry yet` card.

**The terminal says `The terminal has closed`.** The connection ended, for
example with tmux's detach key, but the agent may still run. Click
**Reconnect**.

**A running agent disappeared from the dashboard.** The agent still runs in
each of these cases.

*Its name is on the denylist.* The dashboard then hides its terminals and
doesn't open, control, or end them. Remove the name under **Denylisted Agents**
in the settings dialog, and its terminals return.

*The host name or `TMUX_TMPDIR` changed.* The dashboard lists only sessions
launched under its present ones. Restore the value, or end the agent with
`diavlos-cli`, which is in the `bin` directory of the dashboard's Python
environment. Run it on the machine where the agent runs, with the `TMUX_TMPDIR`
it was launched with. Anywhere else, `terminate` removes the record and
leaves the agent running:

```bash
diavlos-cli list
diavlos-cli terminate <handle>
```

*You renamed its tmux session*, for example with the prefix key and `$`. The
dashboard finds a session by its name, so it took the agent for ended and
removed its record. Renaming the session back doesn't restore it, and
`diavlos-cli` doesn't list it either. Use tmux itself: find the session with
`tmux list-sessions`, then `tmux attach -t <name>` or
`tmux kill-session -t <name>`.

*The tmux server's socket was deleted or unreachable*, even for a few seconds.
The record is gone here too, so use the same tmux commands; the session is
named `vauxhall-<agent>-<id>`. If the socket file was deleted, tmux can't be
reached until its server gets the `SIGUSR1` signal, which makes it create the
file again. These commands signal only your own tmux servers:

```bash
tmux list-sessions   # fails, but creates the socket's directory if it is missing
pkill -USR1 -u "$(id -u)" -x 'tmux: server'
tmux list-sessions
```

## Trust and permission prompts

- **Claude Code** reads hooks from `.claude/settings.local.json` at startup.
  Restart it, or open `/hooks` to review the registered hooks.
- **Codex** runs project hooks only after you trust them. Open `/hooks`,
  review the Vauxhall hooks, and trust them. Running the installer again
  changes the hook definitions, so Codex asks again.
- **Gemini CLI** ignores a workspace's `.gemini/settings.json`, including its
  hooks, in a folder it doesn't trust. Trust the folder when Gemini CLI asks.

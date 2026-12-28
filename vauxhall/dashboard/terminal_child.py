# SPDX-FileCopyrightText: 2026 Yiannis Papadopoulos <2738325+ipapadop@users.noreply.github.com>
# SPDX-License-Identifier: MIT

"""Create diavlos tmux sessions for agents, and attach a terminal to them.

The dashboard is a multithreaded Qt process, so it runs this module as a child
process, started with ``child_environment``:

- ``create REGISTRY AGENT DIRECTORY`` prints the handle of the new session.
- ``attach REGISTRY HANDLE`` needs a terminal as standard input, and to lead a
  session that has no controlling terminal yet.

``create`` exits with status 1 and a one-line reason on stderr when it fails.
``attach`` exits with the status of ``diavlos-cli attach``, which reports its own
errors, or with status 1 and a reason if it can't take the terminal. This module
needs diavlos, so import it only where terminals are available.
"""

import asyncio
import contextlib
import fcntl
import io
import os
import secrets
import shlex
import signal
import socket
import sys
import termios
from collections.abc import Mapping, Sequence
from pathlib import Path

from diavlos import (
    Diavlos,
    LocalTransport,
    SessionFactory,
    SessionRegistry,
    SessionType,
)
from diavlos.cli import RegistryFile
from diavlos.cli import main as diavlos_cli
from diavlos.command import Command

PROGRAMS: dict[str, str] = {"claude": "claude", "codex": "codex", "gemini": "gemini"}

# A creation can outlive the dashboard, and holds the registry lock. This is more
# than the dashboard's own limits together (``terminals.Timing``).
CREATE_LIMIT_SECONDS = 120

_COMMAND = [sys.executable, "-P", "-m", "vauxhall.dashboard.terminal_child"]

# Set by Pyloid or vauxhall.dashboard.graphics for the dashboard's own window,
# or by the tmux that the dashboard itself runs in.
_DROPPED_VARIABLES = frozenset(
    {
        "QSG_RHI_BACKEND",
        "QTWEBENGINE_CHROMIUM_FLAGS",
        "QTWEBENGINE_DICTIONARIES_PATH",
        "QT_QUICK_BACKEND",
        "TMUX",
        "TMUX_PANE",
    }
)


class DefaultServerTransport(LocalTransport):
    """Runs commands in the dashboard's own process, outside its enclosing tmux.

    In a dashboard that runs inside tmux, ``TMUX`` would point the commands at
    that tmux server, where the sessions of the child process look ended.
    """

    async def run(self, command: str | Command) -> str:
        """Run a command against the default tmux server.

        Args:
            command: The command to run.

        Returns:
            Its standard output.
        """
        return await super().run(f"unset TMUX TMUX_PANE; {self._resolve(command)}")


def child_environment(environ: Mapping[str, str]) -> dict[str, str]:
    """Return the environment for a child process of this module.

    A new tmux server keeps the environment of the process that starts it, so
    the child must not carry the dashboard's MQTT password or Qt settings.

    Args:
        environ: The dashboard's environment.

    Returns:
        The environment without the dashboard's own settings.
    """
    kept = {
        name: value
        for name, value in environ.items()
        if name not in _DROPPED_VARIABLES and not name.startswith("VAUXHALL_")
    }
    return {**kept, "TERM": "xterm-256color"}


def session_place(environ: Mapping[str, str]) -> list[str]:
    """Name the machine and the tmux server directory that an environment uses.

    diavlos records neither, so from another place, such as another machine
    with the same home directory, a running session looks ended.

    Args:
        environ: The environment that tmux commands run with.

    Returns:
        The host name and ``TMUX_TMPDIR``, which is empty when unset.
    """
    return [socket.gethostname(), environ.get("TMUX_TMPDIR", "")]


def create_argv(registry: Path, agent: str, directory: Path) -> list[str]:
    """Return the command that creates a session and starts an agent in it.

    Args:
        registry: The diavlos registry file.
        agent: A key of ``PROGRAMS``.
        directory: The agent's working directory.

    Returns:
        The command.
    """
    return [*_COMMAND, "create", str(registry), agent, str(directory)]


def attach_argv(registry: Path, handle: str) -> list[str]:
    """Return the command that attaches its terminal to a session.

    Args:
        registry: The diavlos registry file.
        handle: The session's handle.

    Returns:
        The command.
    """
    return [*_COMMAND, "attach", str(registry), handle]


def _agent_line(handle: str, program: str) -> str:
    """Return the line that starts an agent from the user's shell.

    The line is valid in bash, zsh, and fish. The shell exits only after the
    agent succeeds, so an error stays on screen. ``sh`` reports a missing
    program as "not found", unlike ``env``, whose "No such file or directory"
    could mean the working directory. It starts with a space for a startup file
    that asks for one key, such as zsh's compinit, which would take the first
    letter of the command.

    Args:
        handle: The session's handle, which the agent's hooks publish.
        program: The agent's program.

    Returns:
        The shell line.
    """
    variable = shlex.quote(f"VAUXHALL_TUNNEL_SESSION={handle}")
    script = shlex.quote(f"exec {shlex.quote(program)}")
    return f" env {variable} sh -c {script} && exit"


async def _discard(
    diavlos: Diavlos, handles: set[str], name: str, error: BaseException
) -> None:
    """End what a failed creation left behind.

    Args:
        diavlos: The entry point, whose registry is locked.
        handles: The handles that the creation recorded and didn't release.
        name: The name of the tmux session.
        error: The failure, which gets a note about a session left running.
    """
    for handle in handles:
        # A cancellation too: an interrupt during the cleanup ends only its
        # current step, and the session must still be ended or named.
        try:
            await diavlos.terminate_session(handle)
        except (Exception, asyncio.CancelledError):
            # diavlos records a cleanup before it starts, so it ends nothing
            # when the registry can't be written, such as on a full disk.
            kill = shlex.join(["tmux", "kill-session", "-t", f"={name}"])
            try:
                await diavlos.transport.run(kill)
            except (Exception, asyncio.CancelledError) as exc:
                reason = str(exc) or "interrupted"
                error.add_note(f"(tmux session {name} may still run: {reason})")


def _check_request(agent: str, directory: Path) -> None:
    """Reject an agent or directory that no session can start with.

    Args:
        agent: The agent key.
        directory: The agent's working directory.

    Raises:
        ValueError: If the agent is unknown or the directory can't be entered.
    """
    if agent not in PROGRAMS:
        msg = f"Unknown agent {agent!r}"
        raise ValueError(msg)
    # diavlos would start the session in the home directory instead.
    if not directory.is_dir() or not os.access(directory, os.X_OK):
        msg = f"Can't open the directory {str(directory)!r}"
        raise ValueError(msg)


async def _create(registry: Path, agent: str, directory: Path) -> str:
    """Create a tmux session and start an agent in it.

    Args:
        registry: The diavlos registry file.
        agent: A key of ``PROGRAMS``.
        directory: The agent's working directory.

    Returns:
        The session's handle.
    """
    name = f"vauxhall-{agent}-{secrets.token_hex(4)}"
    launched = {"agent": agent, "card": None, "place": session_place(os.environ)}
    async with RegistryFile(registry).locked() as sessions:
        existing = _handles(sessions)
        diavlos = Diavlos(LocalTransport(), SessionFactory(), sessions)
        try:
            session = await diavlos.create_session(
                SessionType.TMUX,
                session_name=name,
                workspace=str(directory),
                user_data={"vauxhall": launched},
            )
            with session:
                await session.run_cmd(_agent_line(session.handle_id, PROGRAMS[agent]))
                return session.handle_id
        except BaseException as exc:
            await _discard(diavlos, _handles(sessions) - existing, name, exc)
            raise


async def _create_or_explain(registry: Path, agent: str, directory: Path) -> str:
    """Create a session, and keep the notes of an interrupted creation.

    ``asyncio.run`` replaces the cancellation that an interrupt causes by a
    bare ``KeyboardInterrupt``, which would lose them.

    Args:
        registry: The diavlos registry file.
        agent: A key of ``PROGRAMS``.
        directory: The agent's working directory.

    Returns:
        The session's handle.

    Raises:
        InterruptedError: If the creation was interrupted.
    """
    try:
        return await _create(registry, agent, directory)
    except asyncio.CancelledError as exc:
        error = InterruptedError("Interrupted while creating the session")
        for note in getattr(exc, "__notes__", []):
            error.add_note(note)
        raise error from exc


def _handles(sessions: SessionRegistry) -> set[str]:
    """Return the handles of all recorded sessions, complete or not.

    Args:
        sessions: The registry.

    Returns:
        The handles.
    """
    return set(sessions.list_sessions(include_incomplete=True))


def _attach(registry: str, handle: str) -> int:
    """Attach the terminal on standard input to a session.

    The parent can't make it the controlling terminal: that takes a
    ``preexec_fn``, which is unsafe in a multithreaded process.

    Args:
        registry: The diavlos registry file.
        handle: The session's handle.

    Returns:
        The exit status.
    """
    fcntl.ioctl(0, termios.TIOCSCTTY, 0)
    # Forms in which argparse reads no value that starts with "-" as an option.
    return diavlos_cli([f"--registry={registry}", "attach", "--", handle])


def _reason(error: BaseException) -> str:
    """Return an error and its notes as one line.

    Args:
        error: The error.

    Returns:
        The line.
    """
    text = " ".join([str(error), *getattr(error, "__notes__", [])])
    return " ".join(text.split()) or type(error).__name__


def main(argv: Sequence[str] | None = None) -> int:
    """Run one command.

    Args:
        argv: The arguments, defaulting to those of the process.

    Returns:
        The exit status.
    """
    # Not argparse, which would read a path that starts with "-" as an option.
    arguments = sys.argv[1:] if argv is None else list(argv)
    try:
        match arguments:
            case ["create", registry, agent, directory]:
                workspace = Path(directory).absolute()
                _check_request(agent, workspace)
                # The dashboard ends a slow creation with SIGINT, which a
                # child inherits as ignored from a background shell job.
                signal.signal(signal.SIGINT, signal.default_int_handler)
                # diavlos reports a lock it waits for, and incomplete
                # rollbacks, on stderr, which must hold only the reason.
                with contextlib.redirect_stderr(io.StringIO()):
                    handle = asyncio.run(
                        _create_or_explain(Path(registry), agent, workspace)
                    )
                print(handle)
                return 0
            case ["attach", registry, handle]:
                return _attach(registry, handle)
            case _:
                pass
    except (Exception, KeyboardInterrupt) as exc:
        print(_reason(exc), file=sys.stderr)
        return 1
    print(
        "usage: terminal_child create REGISTRY AGENT DIRECTORY"
        " | attach REGISTRY HANDLE",
        file=sys.stderr,
    )
    return 2


def run() -> int:
    """Run the command of this process, which ends if a creation hangs.

    Returns:
        The exit status.
    """
    if sys.argv[1:2] == ["create"]:
        signal.alarm(CREATE_LIMIT_SECONDS)
    return main()


if __name__ == "__main__":
    sys.exit(run())

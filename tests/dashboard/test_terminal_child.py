# SPDX-FileCopyrightText: 2026 Yiannis Papadopoulos <2738325+ipapadop@users.noreply.github.com>
# SPDX-License-Identifier: MIT

"""Tests for creating and attaching to agent terminals, on a private tmux server."""

import asyncio
import fcntl
import json
import os
import pty
import select
import shlex
import shutil
import signal
import struct
import subprocess
import termios
import time
from collections.abc import Callable, Iterator
from contextlib import suppress
from pathlib import Path

import pytest
from diavlos import Diavlos, LocalTransport, SessionFactory, SessionStatus
from diavlos.cli import RegistryFile

from vauxhall.dashboard.terminal_child import (
    PROGRAMS,
    attach_argv,
    child_environment,
    create_argv,
    main,
)

WAIT_SECONDS = 15


def _wait_until(condition: Callable[[], bool], what: str) -> None:
    """Wait for a condition, failing the test when it never holds.

    Args:
        condition: The condition to poll.
        what: Description for the failure.
    """
    deadline = time.monotonic() + WAIT_SECONDS
    while not condition():
        assert time.monotonic() < deadline, f"timed out waiting for {what}"
        time.sleep(0.05)


def _write_script(path: Path, body: str) -> None:
    """Write an executable shell script.

    Args:
        path: The script file.
        body: The commands after the interpreter line.
    """
    path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    path.chmod(0o755)


class TerminalHost:
    """A private tmux server, registry, home, and ``PATH``."""

    def __init__(self, root: Path, tmux: str) -> None:
        """Name the locations.

        Args:
            root: Directory that holds everything.
            tmux: The real tmux program.
        """
        self.root = root
        self.programs = root / "bin"
        self.home = root / "home"
        self.registry = root / "state" / "sessions.json"
        self.real_tmux = tmux
        self.path = f"{self.programs}:{Path(tmux).parent}:/usr/bin:/bin"

    def agent(self, body: str, name: str = "claude") -> None:
        """Install a fake agent.

        Args:
            body: The commands it runs.
            name: The program name.
        """
        _write_script(self.programs / name, body)

    def fail_tmux(self, subcommand: str, first: str = ":") -> None:
        """Make a tmux subcommand fail.

        Args:
            subcommand: The subcommand that fails, or several separated by ``|``.
            first: A command to run before it fails.
        """
        real = shlex.quote(self.real_tmux)
        _write_script(
            self.programs / "tmux",
            f'case "$1" in {subcommand}) {first}; echo refused >&2; exit 1;; esac\n'
            f'exec {real} "$@"',
        )

    def tmux(self, *args: str) -> str:
        """Run the real tmux against the private server.

        Args:
            *args: The tmux arguments.

        Returns:
            Its standard output, empty when it fails.
        """
        return subprocess.run(
            [self.real_tmux, *args], capture_output=True, text=True, check=False
        ).stdout.strip()

    def create(self, directory: Path, agent: str = "claude") -> str:
        """Create a session in a real child process.

        Args:
            directory: The working directory.
            agent: The agent key.

        Returns:
            The handle.
        """
        result = subprocess.run(
            create_argv(self.registry, agent, directory),
            env=child_environment(os.environ),
            cwd=self.root,
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
        assert (result.returncode, result.stderr) == (0, "")
        return result.stdout.strip()

    def record(self, handle: str) -> dict:
        """Read one registry record.

        Args:
            handle: The session handle.

        Returns:
            The record.
        """
        return json.loads(self.registry.read_text(encoding="utf-8"))["sessions"][handle]

    def pane(self, handle: str) -> str:
        """Read the text of a session's pane, with wrapped lines joined.

        Args:
            handle: The session handle.

        Returns:
            The text.
        """
        name = self.record(handle)["data"]["session_name"]
        return self.tmux("capture-pane", "-p", "-J", "-t", f"={name}:")

    def status(self, handle: str) -> SessionStatus:
        """Ask diavlos for the status of a session.

        Args:
            handle: The session handle.

        Returns:
            The status.
        """
        sessions = RegistryFile(self.registry).read()
        diavlos = Diavlos(LocalTransport(), SessionFactory(), sessions)
        return asyncio.run(diavlos.session_status(handle))

    def handles(self) -> list[str]:
        """List every recorded session, complete or not.

        Returns:
            The handles.
        """
        return RegistryFile(self.registry).read().list_sessions(include_incomplete=True)

    def close(self) -> None:
        """End every session, then the tmux server."""
        (self.programs / "tmux").unlink(missing_ok=True)

        async def terminate_all() -> None:
            """Release each recorded session."""
            async with RegistryFile(self.registry).locked() as sessions:
                diavlos = Diavlos(LocalTransport(), SessionFactory(), sessions)
                for handle in sessions.list_sessions(include_incomplete=True):
                    await diavlos.terminate_session(handle)

        try:
            if self.registry.exists():
                self.registry.parent.chmod(0o700)
                asyncio.run(terminate_all())
        finally:
            self.tmux("kill-server")


@pytest.fixture
def host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TerminalHost]:
    """Provide a terminal host that never reaches the user's tmux server.

    Args:
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch fixture.

    Yields:
        The host.
    """
    tmux = shutil.which("tmux")
    if tmux is None:
        pytest.skip("tmux is not installed")
    result = TerminalHost(tmp_path, tmux)
    result.programs.mkdir()
    result.home.mkdir()
    # tmux starts login shells, whose system profile may replace PATH.
    export = f"export PATH={shlex.quote(result.path)}\n"
    for name in (".bash_profile", ".zshrc", ".config/fish/config.fish"):
        startup = result.home / name
        startup.parent.mkdir(parents=True, exist_ok=True)
        startup.write_text(export, encoding="utf-8")
    for name in ("TMUX", "TMUX_PANE", "ZDOTDIR", "XDG_CONFIG_HOME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("TMUX_TMPDIR", str(tmp_path))
    monkeypatch.setenv("HOME", str(result.home))
    monkeypatch.setenv("PATH", result.path)
    monkeypatch.setenv("SHELL", shutil.which("bash") or "/bin/sh")
    try:
        yield result
    finally:
        result.close()


def test_child_environment_drops_dashboard_settings() -> None:
    """The child gets no broker password, Qt setting, or enclosing tmux."""
    kept = {"PATH": "/bin", "HOME": "/home/me", "LANG": "C.UTF-8"}
    dropped = dict.fromkeys(
        (
            "VAUXHALL_MQTT_PASSWORD",
            "VAUXHALL_MQTT_HOST",
            "QTWEBENGINE_CHROMIUM_FLAGS",
            "QTWEBENGINE_DICTIONARIES_PATH",
            "QSG_RHI_BACKEND",
            "QT_QUICK_BACKEND",
            "TMUX",
            "TMUX_PANE",
        ),
        "x",
    )

    assert child_environment({**kept, **dropped, "TERM": "dumb"}) == {
        **kept,
        "TERM": "xterm-256color",
    }


@pytest.mark.parametrize("shell", ["bash", "zsh", "fish"])
def test_create_starts_the_agent_with_its_handle(
    host: TerminalHost, monkeypatch: pytest.MonkeyPatch, shell: str
) -> None:
    """The agent runs in its directory, knows its handle, and has no password.

    Args:
        host: The private terminal host.
        monkeypatch: Pytest monkeypatch fixture.
        shell: The user's shell.
    """
    program = shutil.which(shell)
    if program is None:
        pytest.skip(f"{shell} is not installed")
    monkeypatch.setenv("SHELL", program)
    monkeypatch.setenv("VAUXHALL_MQTT_PASSWORD", "hunter2")
    seen = host.root / "seen"
    host.agent(f"{{ pwd; env; }} > {seen}.tmp; mv {seen}.tmp {seen}; exec cat")
    workspace = host.root / "work space"
    workspace.mkdir()

    handle = host.create(workspace)

    _wait_until(seen.exists, "the agent to start")
    directory, *environment = seen.read_text(encoding="utf-8").splitlines()
    assert directory == str(workspace)
    assert f"VAUXHALL_TUNNEL_SESSION={handle}" in environment
    assert "hunter2" not in "\n".join(environment)
    assert "hunter2" not in host.tmux("show-environment", "-g")
    record = host.record(handle)
    assert record["user_data"] == {"vauxhall": {"agent": "claude", "card": None}}
    assert record["data"]["session_name"].startswith("vauxhall-claude-")


def test_a_missing_program_leaves_a_readable_terminal(
    host: TerminalHost,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The shell's error stays on screen.

    Args:
        host: The private terminal host.
        monkeypatch: Pytest monkeypatch fixture.
        capsys: Pytest output capture fixture.
    """
    monkeypatch.setitem(PROGRAMS, "claude", "vauxhall-no-such-agent")

    assert main(["create", str(host.registry), "claude", str(host.root)]) == 0

    handle = capsys.readouterr().out.strip()
    _wait_until(lambda: "not found" in host.pane(handle), "the shell's error")
    assert host.status(handle) is SessionStatus.ACTIVE


def test_the_session_ends_when_the_agent_exits_cleanly(host: TerminalHost) -> None:
    """A finished agent leaves no idle shell.

    Args:
        host: The private terminal host.
    """
    host.agent("exit 0", "gemini")

    handle = host.create(host.root, "gemini")

    _wait_until(
        lambda: host.status(handle) is SessionStatus.VANISHED, "the session to end"
    )


def test_attach_and_hangup_leave_the_session_running(host: TerminalHost) -> None:
    """A client in a dashboard inside tmux attaches, resizes, types, and detaches.

    Args:
        host: The private terminal host.
    """
    host.agent("exec cat")
    handle = host.create(host.root)
    controller, terminal = pty.openpty()
    client = None
    try:
        client = subprocess.Popen(
            attach_argv(host.registry, handle),
            stdin=terminal,
            stdout=terminal,
            stderr=terminal,
            env=child_environment({**os.environ, "TMUX": "/nonexistent,1,0"}),
            start_new_session=True,
        )

        def drained(condition: Callable[[], bool]) -> Callable[[], bool]:
            """Read the terminal before each check, so the client never blocks.

            Args:
                condition: The condition to check.

            Returns:
                The combined check.
            """

            def check() -> bool:
                """Drain the terminal, then check.

                Returns:
                    Whether the condition holds.
                """
                while select.select([controller], [], [], 0)[0]:
                    os.read(controller, 65536)
                return condition()

            return check

        _wait_until(drained(lambda: host.tmux("list-clients") != ""), "the client")
        # The resize signal reaches only the terminal's foreground process
        # group, so this also shows that attach took the controlling terminal.
        size = struct.pack("HHHH", 30, 101, 0, 0)
        fcntl.ioctl(controller, termios.TIOCSWINSZ, size)
        _wait_until(
            drained(
                lambda: (
                    host.tmux("list-windows", "-a", "-F", "#{window_width}") == "101"
                )
            ),
            "the resize",
        )
        os.write(controller, b"typed text\r")
        _wait_until(drained(lambda: "typed text" in host.pane(handle)), "the input")

        os.killpg(client.pid, signal.SIGHUP)
        client.wait(WAIT_SECONDS)
    finally:
        if client is not None and client.poll() is None:
            with suppress(ProcessLookupError):
                os.killpg(client.pid, signal.SIGKILL)
            client.wait()
        os.close(controller)
        os.close(terminal)

    _wait_until(lambda: host.tmux("list-clients") == "", "the client to leave")
    assert host.status(handle) is SessionStatus.ACTIVE


def test_attach_reports_a_missing_terminal(tmp_path: Path) -> None:
    """Without a terminal on standard input, attach fails with one line.

    Args:
        tmp_path: Pytest temporary directory.
    """
    result = subprocess.run(
        attach_argv(tmp_path / "sessions.json", "handle"),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 1
    assert len(result.stderr.splitlines()) == 1


@pytest.mark.parametrize(
    "name", [b"a#(touch x);$(touch y)", b"-a'b\"\n\xff"], ids=["commands", "bytes"]
)
def test_a_directory_with_shell_syntax_is_not_run(
    host: TerminalHost, name: bytes
) -> None:
    """Neither the shell nor tmux expands the working directory.

    Args:
        host: The private terminal host.
        name: The directory's name.
    """
    seen = host.root / "seen"
    host.agent(f"pwd > {seen}.tmp; mv {seen}.tmp {seen}; exec cat")
    workspace = host.root / os.fsdecode(name)
    workspace.mkdir()

    host.create(workspace)

    _wait_until(seen.exists, "the agent to start")
    assert seen.read_bytes() == os.fsencode(f"{workspace}\n")
    assert not [path for path in host.root.rglob("*") if path.name in {"x", "y"}]


@pytest.mark.parametrize("registry_writable", [True, False])
def test_a_failed_start_leaves_no_session(
    host: TerminalHost, capsys: pytest.CaptureFixture[str], *, registry_writable: bool
) -> None:
    """A session whose agent can't be started is ended, even on a full disk.

    Args:
        host: The private terminal host.
        capsys: Pytest output capture fixture.
        registry_writable: Whether the registry can still record the cleanup.
    """
    if not registry_writable and os.geteuid() == 0:
        pytest.skip("root ignores directory permissions")
    keeper = ["new-session", "-d", "-s", "keeper", "cat"]
    host.tmux(*keeper)
    state = shlex.quote(str(host.registry.parent))
    host.fail_tmux("send-keys", ":" if registry_writable else f"chmod 500 {state}")

    assert main(["create", str(host.registry), "claude", str(host.root)]) == 1

    output = capsys.readouterr()
    assert output.out == ""
    assert "refused" in output.err
    assert len(output.err.splitlines()) == 1
    assert host.tmux("list-sessions", "-F", "#{session_name}") == "keeper"
    if registry_writable:
        assert host.handles() == []


def test_a_session_that_cannot_be_ended_is_named(
    host: TerminalHost, capsys: pytest.CaptureFixture[str]
) -> None:
    """The error names a tmux session that may still run.

    Args:
        host: The private terminal host.
        capsys: Pytest output capture fixture.
    """
    host.fail_tmux("send-keys|kill-session")

    assert main(["create", str(host.registry), "claude", str(host.root)]) == 1

    error = capsys.readouterr().err
    name = host.tmux("list-sessions", "-F", "#{session_name}")
    assert f"tmux session {name} may still run" in error
    assert len(error.splitlines()) == 1


@pytest.mark.parametrize(
    ("agent", "directory", "reason"),
    [("other", ".", "Unknown agent"), ("claude", "gone\naway", "Can't open")],
)
def test_create_refuses_bad_arguments(
    host: TerminalHost,
    capsys: pytest.CaptureFixture[str],
    agent: str,
    directory: str,
    reason: str,
) -> None:
    """A bad agent or directory fails with one line and no session.

    Args:
        host: The private terminal host.
        capsys: Pytest output capture fixture.
        agent: The agent key.
        directory: The directory, relative to the host's root.
        reason: The start of the expected error.
    """
    path = str(host.root / directory)

    assert main(["create", str(host.registry), agent, path]) == 1

    error = capsys.readouterr().err
    assert error.startswith(reason)
    assert len(error.splitlines()) == 1
    assert not host.registry.exists()


def test_waiting_for_the_registry_keeps_the_error_to_one_line(
    host: TerminalHost,
) -> None:
    """The notice about a held lock isn't part of the reported reason.

    Args:
        host: The private terminal host.
    """
    host.registry.parent.mkdir()
    host.registry.write_text("not JSON", encoding="utf-8")
    lock = host.registry.with_name("sessions.json.lock")
    with lock.open("w") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        child = subprocess.Popen(
            create_argv(host.registry, "claude", host.root),
            env=child_environment(os.environ),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        with pytest.raises(subprocess.TimeoutExpired):
            child.wait(2)
    _, error = child.communicate(timeout=WAIT_SECONDS)
    host.registry.unlink()

    assert child.returncode == 1
    assert "is not a JSON file" in error
    assert len(error.splitlines()) == 1


def test_unknown_arguments_are_a_usage_error(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A malformed command line does nothing.

    Args:
        capsys: Pytest output capture fixture.
    """
    assert main(["destroy"]) == 2
    assert capsys.readouterr().err.startswith("usage:")

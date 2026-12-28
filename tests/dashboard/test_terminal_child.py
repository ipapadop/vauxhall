# SPDX-FileCopyrightText: 2026 Yiannis Papadopoulos <2738325+ipapadop@users.noreply.github.com>
# SPDX-License-Identifier: MIT

"""Tests for creating and attaching to agent terminals, on a private tmux server."""

import os
import pty
import select
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import termios
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path

import pytest
from diavlos import SessionStatus

from tests.dashboard.terminal_host import WAIT_SECONDS, TerminalHost, wait_until
from vauxhall.dashboard import terminal_child
from vauxhall.dashboard.terminal_child import (
    PROGRAMS,
    attach_argv,
    child_environment,
    create_argv,
    main,
)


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


def test_the_place_names_the_machine_and_the_tmux_directory() -> None:
    """An unset variable, for which tmux has a default, is recorded as empty."""
    machine = socket.gethostname()

    assert terminal_child.session_place({}) == [machine, ""]
    assert terminal_child.session_place({"TMUX_TMPDIR": "/run/t"}) == [
        machine,
        "/run/t",
    ]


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

    wait_until(seen.exists, "the agent to start")
    directory, *environment = seen.read_text(encoding="utf-8").splitlines()
    assert directory == str(workspace)
    assert f"VAUXHALL_TUNNEL_SESSION={handle}" in environment
    assert "hunter2" not in "\n".join(environment)
    assert "hunter2" not in host.tmux("show-environment", "-g")
    record = host.record(handle)
    place = [socket.gethostname(), str(host.root)]
    assert record["user_data"] == {
        "vauxhall": {"agent": "claude", "card": None, "place": place}
    }
    assert record["data"]["session_name"].startswith("vauxhall-claude-")


def test_create_survives_a_question_of_the_shell(host: TerminalHost) -> None:
    """A startup file that asks for one key doesn't eat the start of the command.

    Args:
        host: The private terminal host.
    """
    startup = host.home / ".bash_profile"
    with startup.open("a", encoding="utf-8") as file:
        file.write("read -r -n 1 -p 'Update now? [y/N] '\n")
    seen = host.root / "seen"
    host.agent(f"touch {seen}; exec cat")

    host.create(host.root)

    wait_until(seen.exists, "the agent to start")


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
    wait_until(lambda: "not found" in host.pane(handle), "the shell's error")
    assert host.status(handle) is SessionStatus.ACTIVE


def test_the_session_ends_when_the_agent_exits_cleanly(host: TerminalHost) -> None:
    """A finished agent leaves no idle shell.

    Args:
        host: The private terminal host.
    """
    host.agent("exit 0", "gemini")

    handle = host.create(host.root, "gemini")

    wait_until(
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

        wait_until(drained(lambda: host.tmux("list-clients") != ""), "the client")
        # The resize signal reaches only the terminal's foreground process
        # group, so this also shows that attach took the controlling terminal.
        termios.tcsetwinsize(controller, (30, 101))
        wait_until(
            drained(
                lambda: (
                    host.tmux("list-windows", "-a", "-F", "#{window_width}") == "101"
                )
            ),
            "the resize",
        )
        os.write(controller, b"typed text\r")
        wait_until(drained(lambda: "typed text" in host.pane(handle)), "the input")

        os.killpg(client.pid, signal.SIGHUP)
        client.wait(WAIT_SECONDS)
    finally:
        if client is not None and client.poll() is None:
            with suppress(ProcessLookupError):
                os.killpg(client.pid, signal.SIGKILL)
            client.wait()
        os.close(controller)
        os.close(terminal)

    wait_until(lambda: host.tmux("list-clients") == "", "the client to leave")
    assert host.status(handle) is SessionStatus.ACTIVE


def test_attach_reads_no_value_as_an_option(tmp_path: Path) -> None:
    """A registry path and a handle may start with "-".

    Args:
        tmp_path: Pytest temporary directory.
    """
    controller, terminal = pty.openpty()
    try:
        client = subprocess.Popen(
            attach_argv(Path("-r"), "-h"),
            stdin=terminal,
            stdout=terminal,
            stderr=subprocess.PIPE,
            cwd=tmp_path,
            env=child_environment(os.environ),
            text=True,
            start_new_session=True,
        )
        _, error = client.communicate(timeout=WAIT_SECONDS)
    finally:
        os.close(controller)
        os.close(terminal)

    assert client.returncode == 1
    assert "No session has the handle '-h'" in error
    assert (tmp_path / "-r.lock").exists()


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

    wait_until(seen.exists, "the agent to start")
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


def _interrupt_create(host: TerminalHost) -> tuple[int, str]:
    """Interrupt a real create while ``send-keys`` is slow.

    Args:
        host: The private terminal host, whose tmux touches ``sending``.

    Returns:
        The exit status and the standard error.
    """
    child = subprocess.Popen(
        create_argv(host.registry, "claude", host.root),
        env=child_environment(os.environ),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        wait_until((host.root / "sending").exists, "the agent's command")
        child.send_signal(signal.SIGINT)
        output, error = child.communicate(timeout=WAIT_SECONDS)
    finally:
        child.kill()
        child.wait()
    assert output == ""
    return child.returncode, error


def test_an_interrupted_create_leaves_no_session(host: TerminalHost) -> None:
    """An interrupt ends the session and its record, and says so in one line.

    Args:
        host: The private terminal host.
    """
    host.tmux("new-session", "-d", "-s", "keeper", "cat")
    host.fail_tmux(
        "send-keys", f"touch {shlex.quote(str(host.root))}/sending; sleep 60"
    )

    assert _interrupt_create(host) == (1, "Interrupted while creating the session\n")

    assert host.tmux("list-sessions", "-F", "#{session_name}") == "keeper"
    assert host.handles() == []


def test_an_interrupted_create_names_a_session_it_cannot_end(
    host: TerminalHost,
) -> None:
    """The reason for an interrupted create keeps the note about its session.

    Args:
        host: The private terminal host.
    """
    sending = f"{shlex.quote(str(host.root))}/sending"
    host.fail_tmux(
        "send-keys|kill-session",
        f'[ "$1" = kill-session ] || {{ touch {sending}; sleep 60; }}',
    )

    status, error = _interrupt_create(host)

    name = host.tmux("list-sessions", "-F", "#{session_name}")
    assert status == 1
    assert error.startswith("Interrupted while creating the session (tmux session ")
    assert f"tmux session {name} may still run" in error
    assert len(error.splitlines()) == 1


def test_an_interrupted_cleanup_names_the_session(host: TerminalHost) -> None:
    """An interrupt that arrives after a failed start doesn't hide the session.

    Args:
        host: The private terminal host.
    """
    sending = f"{shlex.quote(str(host.root))}/sending"
    host.fail_tmux(
        "send-keys|kill-session",
        f'[ "$1" = send-keys ] || [ -e {sending} ] || {{ touch {sending}; sleep 60; }}',
    )

    status, error = _interrupt_create(host)

    name = host.tmux("list-sessions", "-F", "#{session_name}")
    assert status == 1
    assert f"tmux session {name} may still run" in error
    assert len(error.splitlines()) == 1


def test_create_can_be_interrupted_when_the_dashboard_ignores_interrupts(
    host: TerminalHost,
) -> None:
    """A dashboard started in the background of a script ignores SIGINT.

    Args:
        host: The private terminal host.
    """
    host.fail_tmux(
        "send-keys", f"touch {shlex.quote(str(host.root))}/sending; sleep 60"
    )
    previous = signal.signal(signal.SIGINT, signal.SIG_IGN)
    try:
        assert _interrupt_create(host)[0] == 1
    finally:
        signal.signal(signal.SIGINT, previous)
    assert host.handles() == []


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


def test_a_create_that_hangs_ends_by_itself(host: TerminalHost) -> None:
    """After the dashboard has quit, nothing else would end it.

    Args:
        host: The private terminal host.
    """
    code = """
import sys
from vauxhall.dashboard import terminal_child

terminal_child.CREATE_LIMIT_SECONDS = 1
sys.exit(terminal_child.run())
"""
    argv = [sys.executable, "-c", code, "create", host.registry, "claude", host.root]
    with host.held_lock():
        result = subprocess.run(argv, check=False, timeout=WAIT_SECONDS)

    assert result.returncode == -signal.SIGALRM


def test_waiting_for_the_registry_keeps_the_error_to_one_line(
    host: TerminalHost,
) -> None:
    """The notice about a held lock isn't part of the reported reason.

    Args:
        host: The private terminal host.
    """
    host.registry.parent.mkdir()
    host.registry.write_text("not JSON", encoding="utf-8")
    with host.held_lock():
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

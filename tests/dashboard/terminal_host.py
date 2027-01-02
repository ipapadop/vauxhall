# SPDX-FileCopyrightText: 2026 Yiannis Papadopoulos <2738325+ipapadop@users.noreply.github.com>
# SPDX-License-Identifier: MIT

"""A private tmux server for tests that open agent terminals. Needs diavlos."""

import asyncio
import fcntl
import json
import os
import shlex
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from diavlos import (
    Diavlos,
    FileSessionRegistry,
    LocalTransport,
    SessionFactory,
    SessionStatus,
)
from diavlos.cli import RegistryFile

from vauxhall.dashboard.terminal_child import create_argv
from vauxhall.dashboard.terminals import child_environment

WAIT_SECONDS = 15


def wait_until(condition: Callable[[], bool], what: str) -> None:
    """Wait for a condition, failing the test when it never holds."""
    deadline = time.monotonic() + WAIT_SECONDS
    while not condition():
        assert time.monotonic() < deadline, f"timed out waiting for {what}"
        time.sleep(0.05)


def write_script(path: Path, body: str) -> None:
    """Write an executable shell script."""
    path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    path.chmod(0o755)


class TerminalHost:
    """A private tmux server, registry, home, and ``PATH``."""

    def __init__(self, root: Path, tmux: str) -> None:
        """Name the locations."""
        self.root = root
        self.programs = root / "bin"
        self.home = root / "home"
        self.registry = root / "state" / "sessions.json"
        self.real_tmux = tmux
        self.path = f"{self.programs}:{Path(tmux).parent}:/usr/bin:/bin"

    def agent(self, body: str, name: str = "claude") -> None:
        """Install a fake agent."""
        write_script(self.programs / name, body)

    def fail_tmux(self, subcommand: str, first: str = ":") -> None:
        """Make tmux subcommands fail, also those in a list of commands."""
        real = shlex.quote(self.real_tmux)
        pattern = "|".join(f'*" {name} "*' for name in subcommand.split("|"))
        write_script(
            self.programs / "tmux",
            f'case " $* " in {pattern}) {first}; echo refused >&2; exit 1;; esac\n'
            f'exec {real} "$@"',
        )

    @contextmanager
    def held_lock(self) -> Iterator[None]:
        """Hold the registry lock as another process would."""
        self.registry.parent.mkdir(exist_ok=True)
        with self.registry.with_name("sessions.json.lock").open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield

    @contextmanager
    def busy_session(self, handle: str) -> Iterator[None]:
        """Have a session as another process would, such as one that attaches."""
        code = (
            "import asyncio, sys\n"
            "from pathlib import Path\n"
            "from diavlos.cli import RegistryFile\n"
            "async def hold():\n"
            "    async with RegistryFile(Path(sys.argv[1])).session(sys.argv[2]):\n"
            "        print('held', flush=True)\n"
            "        sys.stdin.read()\n"
            "asyncio.run(hold())\n"
        )
        with subprocess.Popen(
            [sys.executable, "-c", code, self.registry, handle],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        ) as process:
            assert process.stdout is not None
            assert process.stdout.readline() == "held\n"
            yield

    def without_tmux(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Leave screen as the only program that keeps a terminal."""
        if shutil.which("screen") is None:
            pytest.skip("screen is not installed")
        others = self.root / "others"
        others.mkdir()
        for program in Path("/usr/bin").iterdir():
            if program.name != "tmux":
                (others / program.name).symlink_to(program)
        monkeypatch.setenv("PATH", f"{self.programs}:{others}")
        export = f"export PATH={self.programs}:{others}\n"
        (self.home / ".bash_profile").write_text(export, encoding="utf-8")

    def tmux(self, *args: str) -> str:
        """Run the real tmux against the private server."""
        return subprocess.run(
            [self.real_tmux, *args], capture_output=True, text=True, check=False
        ).stdout.strip()

    def create(self, directory: Path, agent: str = "claude") -> str:
        """Create a session in a real child process."""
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
        """Read one registry record."""
        return json.loads(self.registry.read_text(encoding="utf-8"))["sessions"][handle]

    def pane(self, handle: str) -> str:
        """Read the text of a session's pane, with wrapped lines joined."""
        name = self.record(handle)["data"]["session_name"]
        return self.tmux("capture-pane", "-p", "-J", "-t", f"={name}:")

    def status(self, handle: str) -> SessionStatus:
        """Ask diavlos for the status of a session."""
        sessions = RegistryFile(self.registry).read()
        diavlos = Diavlos(LocalTransport(), SessionFactory(), sessions)
        return asyncio.run(diavlos.session_status(handle))

    def handles(self) -> list[str]:
        """List every recorded session, complete or not."""
        return RegistryFile(self.registry).read().list_sessions(include_incomplete=True)

    def close(self) -> None:
        """End every session, then the tmux server."""
        (self.programs / "tmux").unlink(missing_ok=True)

        async def terminate_all() -> None:
            """Release each recorded session."""
            sessions = FileSessionRegistry(self.registry)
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
    """Provide a terminal host that never reaches the user's tmux server."""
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

# SPDX-FileCopyrightText: 2026 Yiannis Papadopoulos <2738325+ipapadop@users.noreply.github.com>
# SPDX-License-Identifier: MIT

"""Shared test fixtures."""

import os
import socket
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def isolated_home(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> Path:
    """Keep every test away from the real home and VAUXHALL_* variables.

    The dashboard reads and writes per-user files under ``~/.config/vauxhall``.
    ``HOME`` and ``USERPROFILE`` are set too, so hooks run as child processes
    don't read the real hooks file.

    Args:
        tmp_path_factory: Pytest temporary directory factory.
        monkeypatch: Pytest monkeypatch fixture.

    Returns:
        The temporary home directory.
    """
    home = tmp_path_factory.mktemp("home")
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    # The last two can move the diavlos session registry out of the home.
    for name in list(os.environ):
        if name.startswith("VAUXHALL_") or name in {
            "DIAVLOS_REGISTRY",
            "XDG_STATE_HOME",
        }:
            monkeypatch.delenv(name)
    return home


@pytest.fixture(autouse=True)
def isolated_tempdir(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> Path:
    """Keep hook state files out of the shared system temporary directory.

    The hooks record tool timings, assistant message chunks, and transcript
    cursors under ``tempfile.gettempdir()``, keyed by workspace and session, so
    one test's leftovers would otherwise reach another test using the same key.

    Args:
        tmp_path_factory: Pytest temporary directory factory.
        monkeypatch: Pytest monkeypatch fixture.

    Returns:
        The temporary directory standing in for the system one.
    """
    directory = tmp_path_factory.mktemp("systmp")
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(directory))
    return directory


@pytest.fixture
def isolated_cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Run a test in an empty working directory, so no configuration file is there.

    Args:
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch fixture.

    Returns:
        The empty working directory.
    """
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    return cwd


@pytest.fixture
def unsearchable_dir(tmp_path: Path) -> Iterator[Path]:
    """Return a directory inside a parent that can't be searched.

    ``Path.is_dir()`` raises ``PermissionError`` for it before Python 3.14.

    Args:
        tmp_path: Pytest temporary directory.

    Yields:
        The directory.
    """
    if os.name == "nt" or os.geteuid() == 0:
        pytest.skip("permission bits don't restrict this user")
    parent = tmp_path / "locked"
    inner = parent / "inner"
    inner.mkdir(parents=True)
    parent.chmod(0)
    yield inner
    parent.chmod(0o700)


@pytest.fixture
def free_port() -> int:
    """Return a loopback port that is free when asked.

    Returns:
        The port number.
    """
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@pytest.fixture
def listening_port() -> Iterator[int]:
    """Hold a loopback port with a listening socket, as another program would.

    Yields:
        The held port.
    """
    with socket.socket() as other:
        other.bind(("127.0.0.1", 0))
        other.listen()
        yield other.getsockname()[1]

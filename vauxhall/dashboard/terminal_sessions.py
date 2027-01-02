# SPDX-FileCopyrightText: 2026 Yiannis Papadopoulos <2738325+ipapadop@users.noreply.github.com>
# SPDX-License-Identifier: MIT

"""Read, link, and end the sessions in Vauxhall's own diavlos registry.

This module needs diavlos, so import it only where terminals are available.
"""

import asyncio
import logging
from collections.abc import Generator, Iterable
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from diavlos import (
    Diavlos,
    DiavlosError,
    FileSessionRegistry,
    SessionCleanupError,
    SessionFactory,
    SessionRegistry,
    SessionStatus,
)
from diavlos.cli import RegistryFile, SessionBusyError

from vauxhall.dashboard.terminal_child import DefaultServerTransport
from vauxhall.dashboard.terminal_links import Card, Terminal
from vauxhall.dashboard.terminals import TerminalError
from vauxhall.hooks.agents import INSTALLERS

logger = logging.getLogger(__name__)

# How long to wait for an attachment, which has its session only while it starts.
_BUSY_SECONDS = 5
_BUSY_POLL_SECONDS = 0.05


async def read_terminals(registry: Path) -> tuple[list[Terminal], list[str]]:
    """Read the launched sessions, without locking any.

    Args:
        registry: The registry file.

    Returns:
        The terminals, and the handles of the sessions to release. A session
        that a request failed to end is in both: its agent may still run.
    """
    sessions = RegistryFile(registry).read()
    terminals: list[Terminal] = []
    releasable: list[str] = []
    for handle in sessions.list_sessions(include_incomplete=True):
        record = sessions.get_session(handle)
        if record is None:
            continue
        if record["state"] == "creating":
            # Either a creation runs, and has the session until it is complete,
            # or it was killed and nothing else will end its session.
            releasable.append(handle)
            continue
        if record["state"] == "cleanup_pending":
            releasable.append(handle)
        else:
            try:
                status = await _status(sessions, handle)
            except Exception as exc:
                # No answer doesn't mean that the agent has ended.
                logger.debug("Could not check session %s: %s", handle, exc)
                status = SessionStatus.ACTIVE
            if status is SessionStatus.VANISHED:
                releasable.append(handle)
            if status is not SessionStatus.ACTIVE:
                continue
        terminal = _terminal(handle, record)
        if terminal is not None:
            terminals.append(terminal)
    return terminals, releasable


async def release(registry: Path, handles: Iterable[str]) -> dict[str, Exception]:
    """Release the sessions that have ended, or are half-made or half-ended.

    Args:
        registry: The registry file.
        handles: The candidates, which may have changed since they were read.

    Returns:
        The error for each session that couldn't be checked or released. One
        that another process has, such as an unfinished creation, isn't in it.
    """
    failures: dict[str, Exception] = {}
    for handle in handles:
        try:
            async with RegistryFile(registry).session(handle) as sessions:
                record = sessions.get_session(handle)
                if record is None:
                    continue
                if record["state"] != "active":
                    await _terminate(sessions, handle)
                elif await _status(sessions, handle) is SessionStatus.VANISHED:
                    # A session that the user renamed looks ended too, and its
                    # agent still runs.
                    await _terminate(sessions, handle, kill_children=False)
        except SessionBusyError:
            logger.debug("Not releasing session %s: in use", handle)
        except Exception as exc:
            failures[handle] = exc
    return failures


async def end(registry: Path, handle: str) -> None:
    """End a session and remove its record, unless it is already gone.

    Args:
        registry: The registry file.
        handle: The session's handle.

    Raises:
        TerminalError: If it can't be ended.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + _BUSY_SECONDS
    with _explained():
        while True:
            try:
                async with RegistryFile(registry).session(handle) as sessions:
                    await _terminate(sessions, handle)
                    return
            except SessionBusyError:
                if loop.time() >= deadline:
                    raise
            await asyncio.sleep(_BUSY_POLL_SECONDS)


def save_card(registry: Path, handle: str, card: Card | None) -> None:
    """Record the card of a session that still has a record.

    It doesn't lock the session, because the registry keeps a change that
    another process makes to the rest of the record meanwhile.

    Args:
        registry: The registry file.
        handle: The session's handle.
        card: The card.

    Raises:
        TerminalError: If it can't be saved.
    """
    with _explained():
        sessions = FileSessionRegistry(registry)
        record = sessions.get_session(handle)
        if record is None:
            logger.debug("Not saving the card of session %s: no such session", handle)
            return
        saved = None if card is None else [*card]
        sessions.set_user_data(handle, {**record["user_data"], "card": saved})


def _diavlos(sessions: SessionRegistry) -> Diavlos:
    """Return an entry point for the sessions of a registry.

    Args:
        sessions: The registry.

    Returns:
        The entry point.
    """
    return Diavlos(DefaultServerTransport(), SessionFactory(), sessions)


async def _status(sessions: SessionRegistry, handle: str) -> SessionStatus:
    """Ask tmux or screen about a session.

    Args:
        sessions: The registry.
        handle: The session's handle.

    Returns:
        The status.
    """
    return await _diavlos(sessions).session_status(handle)


def _terminal(handle: str, record: dict[str, Any]) -> Terminal | None:
    """Interpret a registry record.

    Args:
        handle: The record's handle.
        record: The record.

    Returns:
        The terminal, or ``None`` for an agent that this version doesn't know,
        or for a creation that was killed before diavlos saved the agent.
    """
    match record:
        case {
            "data": {"workspace": str(workspace)},
            "user_data": {"agent": str(agent), "card": saved},
        } if agent in INSTALLERS:
            match saved:
                case [str(name), str(session_id)]:
                    card = (name, session_id)
                case _:
                    card = None
            return Terminal(handle, INSTALLERS[agent].agent, workspace, card)
        case _:
            return None


@contextmanager
def _explained() -> Generator[None]:
    """Turn the errors of diavlos into the one that the worker reports.

    Raises:
        TerminalError: If diavlos fails.
    """
    try:
        yield
    except DiavlosError as exc:
        raise TerminalError(str(exc)) from exc


async def _terminate(
    sessions: SessionRegistry, handle: str, *, kill_children: bool = True
) -> None:
    """End a session in any state and remove its record.

    Args:
        sessions: The registry, which has the session's lock.
        handle: The session's handle.
        kill_children: Whether to end processes that outlive the terminal.

    Raises:
        TerminalError: If something of the session is left.
    """
    try:
        await _diavlos(sessions).terminate_session(handle, kill_children=kill_children)
    except SessionCleanupError as exc:
        # Its own message leaves out the reasons.
        reasons = "; ".join(str(failure.error) for failure in exc.failures)
        msg = f"{exc}: {reasons}"
        raise TerminalError(msg) from exc

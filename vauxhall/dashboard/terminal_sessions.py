# SPDX-FileCopyrightText: 2026 Yiannis Papadopoulos <2738325+ipapadop@users.noreply.github.com>
# SPDX-License-Identifier: MIT

"""Read, link, and end the sessions in Vauxhall's own diavlos registry.

This module needs diavlos, so import it only where terminals are available.
"""

import logging
from collections.abc import AsyncGenerator, Iterable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from diavlos import (
    Diavlos,
    DiavlosError,
    SessionCleanupError,
    SessionFactory,
    SessionRegistry,
    SessionStatus,
)
from diavlos.cli import RegistryFile

from vauxhall.dashboard.terminal_child import DefaultServerTransport
from vauxhall.dashboard.terminal_links import Card, Terminal
from vauxhall.dashboard.terminals import TerminalError
from vauxhall.hooks.agents import INSTALLERS

logger = logging.getLogger(__name__)


async def read_terminals(registry: Path) -> tuple[list[Terminal], list[str]]:
    """Read the launched sessions, without taking the registry lock.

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
            # Either a creation runs, and holds the lock until it is complete,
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
        The error for each session that couldn't be checked or released.
    """
    failures: dict[str, Exception] = {}
    async with _locked(registry) as sessions:
        for handle in handles:
            record = sessions.get_session(handle)
            if record is None:
                continue
            try:
                if (
                    record["state"] != "active"
                    or await _status(sessions, handle) is SessionStatus.VANISHED
                ):
                    await _terminate(sessions, handle)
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
    async with _locked(registry) as sessions:
        await _terminate(sessions, handle)


async def save_card(registry: Path, handle: str, card: Card | None) -> None:
    """Record the card of a session that still has a record.

    Args:
        registry: The registry file.
        handle: The session's handle.
        card: The card.
    """
    async with _locked(registry) as sessions:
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
    """Ask tmux about a session.

    Args:
        sessions: The registry.
        handle: The session's handle.

    Returns:
        The status.
    """
    # Not get_session(), which releases an ended session without the lock.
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


@asynccontextmanager
async def _locked(registry: Path) -> AsyncGenerator[SessionRegistry]:
    """Hold the registry lock, and explain the errors of diavlos.

    Args:
        registry: The registry file.

    Yields:
        The registry.

    Raises:
        TerminalError: If diavlos fails.
    """
    try:
        async with RegistryFile(registry).locked() as sessions:
            yield sessions
    except DiavlosError as exc:
        raise TerminalError(str(exc)) from exc


async def _terminate(sessions: SessionRegistry, handle: str) -> None:
    """End a session in any state and remove its record.

    Args:
        sessions: The registry, whose lock is held.
        handle: The session's handle.

    Raises:
        TerminalError: If something of the session is left.
    """
    try:
        await _diavlos(sessions).terminate_session(handle)
    except SessionCleanupError as exc:
        # Its own message leaves out the reasons.
        reasons = "; ".join(str(failure.error) for failure in exc.failures)
        msg = f"{exc}: {reasons}"
        raise TerminalError(msg) from exc

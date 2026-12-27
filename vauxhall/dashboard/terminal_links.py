# SPDX-FileCopyrightText: 2026 Yiannis Papadopoulos <2738325+ipapadop@users.noreply.github.com>
# SPDX-License-Identifier: MIT

"""Rules that link agent cards to the terminals that Vauxhall launched."""

import dataclasses
from collections.abc import Iterable
from typing import Any

Card = tuple[str, str]
"""A card's identity: the agent's published name and its session ID."""

# The end reasons after which the dashboard removes a card, because the agent
# continues under another session ID.
_REPLACED = frozenset({"clear", "resume"})


@dataclasses.dataclass
class Terminal:
    """A running session that Vauxhall launched.

    Attributes:
        handle: The diavlos handle.
        agent: The agent's key, such as ``claude``.
        name: The name the agent's hooks publish, such as ``Claude Code``.
        workspace: The directory the agent started in.
        card: The linked card, or ``None``.
    """

    handle: str
    agent: str
    name: str
    workspace: str
    card: Card | None


class LinkTable:
    """The launched terminals and their cards. Used on the UI thread only."""

    def __init__(self) -> None:
        """Start with no terminal."""
        self._terminals: dict[str, Terminal] = {}
        self._released: dict[str, Card] = {}

    def replace(self, terminals: Iterable[Terminal]) -> bool:
        """Take a new list of running terminals.

        A terminal already in the table keeps its card, because its link may
        have changed after the list was read from the registry.

        Args:
            terminals: The terminals, with their saved cards.

        Returns:
            Whether the table changed.
        """
        current = {}
        for terminal in terminals:
            known = self._terminals.get(terminal.handle)
            card = terminal.card if known is None else known.card
            current[terminal.handle] = dataclasses.replace(terminal, card=card)
        self._released = {
            handle: card for handle, card in self._released.items() if handle in current
        }
        changed = current != self._terminals
        self._terminals = current
        return changed

    def observe(
        self, telemetry: dict[str, Any]
    ) -> tuple[dict[str, Any], Terminal | None]:
        """Update the links from one event.

        An unlinked terminal takes the first card that reports its handle and
        its agent. It keeps that card, although an agent started by the
        launched one inherits the handle, until the card's session is replaced.
        It doesn't take that card back at once, because hooks run at the same
        time and an event can arrive after its session's last one. A card never
        has two terminals.

        A linked card's agent runs on this machine, which its workspace alone
        doesn't tell the page, so an event that reports no environment gets the
        local one.

        Args:
            telemetry: The validated telemetry, which isn't changed.

        Returns:
            The telemetry without the handle, with the environment of a linked
            card, and the terminal whose link changed, or ``None``.
        """
        details = dict(telemetry.get("details") or {})
        handle = details.pop("tunnel_session", None)
        if "details" in telemetry:
            telemetry = {**telemetry, "details": details}
        card = (telemetry["agent"], telemetry["session_id"])
        linked = next((t for t in self._terminals.values() if t.card == card), None)
        if telemetry["state"] == "Idle" and details.get("end_reason") in _REPLACED:
            if linked is not None:
                linked.card = None
                self._released[linked.handle] = card
            return telemetry, linked
        local = {"env": "local", **telemetry}
        if linked is not None:
            return local, None
        terminal = self._terminals.get(handle) if isinstance(handle, str) else None
        if (
            terminal is None
            or terminal.card is not None
            or terminal.name != telemetry["agent"]
            or self._released.get(terminal.handle) == card
        ):
            return telemetry, None
        terminal.card = card
        return local, terminal

    def snapshot(self) -> list[dict[str, Any]]:
        """Return the terminals as JSON-compatible values.

        Returns:
            One entry per terminal, with the fields of ``Terminal``.
        """
        return [dataclasses.asdict(terminal) for terminal in self._terminals.values()]

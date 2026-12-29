# SPDX-FileCopyrightText: 2026 Yiannis Papadopoulos <2738325+ipapadop@users.noreply.github.com>
# SPDX-License-Identifier: MIT

"""Rules that link agent cards to the terminals that Vauxhall launched."""

import dataclasses
import time
from collections.abc import Callable, Iterable
from typing import Any

Card = tuple[str, str]
"""A card's identity: the agent's published name and its session ID."""

# The end reasons after which the dashboard removes a card, because the agent
# continues under another session ID.
_REPLACED = frozenset({"clear", "resume"})

# How long an event of a replaced session can arrive late. After that, the agent
# has resumed the same session.
_LATE_SECONDS = 10

# How many handles that no terminal has yet are remembered, for their first card
# and for a replaced one. Any publisher on the broker can invent one.
EARLY_LIMIT = 100


@dataclasses.dataclass
class Terminal:
    """A running session that Vauxhall launched.

    Attributes:
        handle: The diavlos handle.
        name: The name the agent's hooks publish, such as ``Claude Code``.
        workspace: The directory the agent started in.
        card: The linked card, or ``None``.
    """

    handle: str
    name: str
    workspace: str
    card: Card | None


class LinkTable:
    """The launched terminals and their cards. Used on the UI thread only."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        """Start with no terminal.

        Args:
            clock: Returns the time in seconds.
        """
        self._clock = clock
        self._terminals: dict[str, Terminal] = {}
        # The card that each terminal last lost, and when.
        self._released: dict[str, tuple[Card, float]] = {}
        # The first card that reported each handle since the last list.
        self._early: dict[str, Card] = {}

    def replace(self, terminals: Iterable[Terminal]) -> list[Terminal]:
        """Take a new list of running terminals.

        A terminal already in the table keeps its card, because its link may
        have changed after the list was read from the registry. A new one
        doesn't get a saved card whose session has been replaced since then. An
        unlinked one gets the card that reported its handle before this list,
        because an agent can run before its terminal is listed.

        Args:
            terminals: The terminals, with their saved cards.

        Returns:
            The terminals that got such a card.
        """
        current = {}
        for terminal in terminals:
            known = self._terminals.get(terminal.handle)
            card = terminal.card if known is None else known.card
            if card is not None and self._just_released(terminal.handle, card):
                card = None
            current[terminal.handle] = dataclasses.replace(terminal, card=card)
        self._released = {
            handle: released
            for handle, released in self._released.items()
            if handle in current
        }
        self._terminals = current
        early, self._early = self._early, {}
        return [
            terminal
            for handle, card in early.items()
            if (terminal := self._link(handle, card)) is not None
        ]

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
                self._released[linked.handle] = card, self._clock()
            elif isinstance(handle, str) and handle not in self._terminals:
                # The registry hasn't been read yet, and may still name the card.
                if len(self._released) < EARLY_LIMIT:
                    self._released.setdefault(handle, (card, self._clock()))
                if self._early.get(handle) == card:
                    del self._early[handle]
            return telemetry, linked
        local = {"env": "local", **telemetry}
        if linked is not None:
            return local, None
        if not isinstance(handle, str):
            return telemetry, None
        if handle not in self._terminals and len(self._early) < EARLY_LIMIT:
            self._early.setdefault(handle, card)
        terminal = self._link(handle, card)
        return (telemetry if terminal is None else local), terminal

    def snapshot(self) -> list[dict[str, Any]]:
        """Return the terminals as JSON-compatible values.

        Returns:
            One entry per terminal, with the fields of ``Terminal``.
        """
        return [dataclasses.asdict(terminal) for terminal in self._terminals.values()]

    def _link(self, handle: str, card: Card) -> Terminal | None:
        """Link a card to the terminal whose handle it reported, if it may.

        Args:
            handle: The handle.
            card: The card.

        Returns:
            The terminal, or ``None`` if nothing changed.
        """
        terminal = self._terminals.get(handle)
        if (
            terminal is None
            or terminal.card is not None
            or terminal.name != card[0]
            or self._just_released(handle, card)
            or any(other.card == card for other in self._terminals.values())
        ):
            return None
        terminal.card = card
        return terminal

    def _just_released(self, handle: str, card: Card) -> bool:
        """Return whether a terminal lost a card so recently that events may be late.

        Args:
            handle: The terminal's handle.
            card: The card.

        Returns:
            Whether it did.
        """
        released = self._released.get(handle)
        return (
            released is not None
            and released[0] == card
            and self._clock() - released[1] < _LATE_SECONDS
        )

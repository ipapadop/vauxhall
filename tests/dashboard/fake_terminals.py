# SPDX-FileCopyrightText: 2026 Yiannis Papadopoulos <2738325+ipapadop@users.noreply.github.com>
# SPDX-License-Identifier: MIT

"""A stand-in for the worker that launches and ends agent sessions."""

from collections.abc import Callable
from pathlib import Path

from vauxhall.dashboard.terminal_links import LinkTable, Terminal


class FakeTerminals:
    """Records requests instead of running them, and starts no thread."""

    def __init__(
        self,
        post: Callable[[str, object], None],
        links: LinkTable,
        *,
        reason: str | None = None,
    ) -> None:
        """Start with no request.

        Args:
            post: The dashboard's poster, for the test to post events with.
            links: The link table.
            reason: Why terminals are unavailable, or ``None``.
        """
        self.post = post
        self.links = links
        self.reason = reason
        self.calls: list[tuple[object, ...]] = []

    def unavailable_reason(self) -> str | None:
        """Return why terminals are unavailable.

        Returns:
            The reason given to the fake.
        """
        return self.reason

    def start(self) -> None:
        """Record the start."""
        self.calls.append(("start",))

    def launch(self, agent: str, directory: Path) -> None:
        """Record a launch.

        Args:
            agent: The agent's key.
            directory: The working directory.
        """
        self.calls.append(("launch", agent, directory))

    def end(self, handle: str) -> None:
        """Record the end of a session.

        Args:
            handle: The session's handle.
        """
        self.calls.append(("end", handle))

    def save_link(self, terminal: Terminal) -> None:
        """Record a saved link.

        Args:
            terminal: The terminal.
        """
        self.calls.append(("save_link", terminal.handle, terminal.card))

    def close(self, timeout: float) -> None:
        """Record the close.

        Args:
            timeout: Seconds to wait.
        """
        self.calls.append(("close", timeout))

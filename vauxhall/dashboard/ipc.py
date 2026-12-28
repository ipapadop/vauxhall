# SPDX-FileCopyrightText: 2026 Yiannis Papadopoulos <2738325+ipapadop@users.noreply.github.com>
# SPDX-License-Identifier: MIT

"""IPC Bridge for the Vauxhall Dashboard."""

import json
import os
import webbrowser
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlsplit

from pyloid.ipc import (
    Bridge,  # pyright: ignore[reportUnknownVariableType]
    PyloidIPC,
)

from vauxhall.core.config import ConfigurationError
from vauxhall.core.json_types import is_json_array, is_json_object
from vauxhall.core.logging import get_logger
from vauxhall.dashboard.card_state import load_saved_cards, save_cards
from vauxhall.dashboard.config import dashboard_settings as settings
from vauxhall.dashboard.settings_editor import describe_settings
from vauxhall.dashboard.ui_state import (
    frontend_preferences,
    load_ui_state,
    update_ui_state,
)
from vauxhall.hooks.agents import INSTALLERS, detect_agents

logger = get_logger(__name__)

_NO_TERMINALS = "Terminals are unavailable"


def _is_section_map(value: object) -> bool:
    """Return whether a value maps section names to objects of field values.

    Args:
        value: The candidate settings changes received from the frontend.

    Returns:
        Whether the value has the shape the settings bridge expects.
    """
    return is_json_object(value) and all(
        is_json_object(values) for values in value.values()
    )


def _json_object(payload: str) -> dict[str, Any] | None:
    """Parse a bridge payload that must be a JSON object.

    Args:
        payload: The JSON text received from the frontend.

    Returns:
        The parsed object, or ``None`` when the payload is not a JSON object.
    """
    try:
        value = json.loads(payload)
    except json.JSONDecodeError:
        return None
    return value if is_json_object(value) else None


def _json_array(payload: str) -> list[Any] | None:
    """Parse a bridge payload that must be a JSON array.

    Args:
        payload: The JSON text received from the frontend.

    Returns:
        The parsed array, or ``None`` when the payload is not a JSON array.
    """
    try:
        value = json.loads(payload)
    except json.JSONDecodeError:
        return None
    return value if is_json_array(value) else None


def _install_directory(value: object) -> Path | str:
    """Check a directory the frontend asks to detect, install, or launch in.

    The frontend got it from the picker, but any page script can call the
    bridge, and the path becomes the child's working directory.

    Args:
        value: The requested ``path``.

    Returns:
        The directory, or the reason it is refused.
    """
    if not isinstance(value, str) or not Path(value).is_absolute():
        return "Not an absolute path"
    directory = Path(value)
    # Unlike Path.is_dir before Python 3.14, it is False on a PermissionError.
    if not os.path.isdir(directory):  # noqa: PTH112
        return f"Not a directory: {value}"
    return directory


class HookInstallBackend(Protocol):
    """Picks directories and installs hooks into them for the bridge."""

    def select_install_directory(self) -> dict[str, Any]:
        """Ask for a directory and detect its agents.

        Returns:
            The bridge's ``select_install_directory`` result.
        """
        ...

    def install_hooks(self, directory: Path, agents: list[str]) -> dict[str, Any]:
        """Start installing hooks.

        Args:
            directory: The checked directory.
            agents: Known, distinct agent keys.

        Returns:
            The bridge's ``install_hooks`` result.
        """
        ...


class TerminalBackend(Protocol):
    """Launches agents and opens their terminals for the bridge."""

    def get_terminals(self) -> dict[str, Any]:
        """List the terminals.

        Returns:
            The bridge's ``get_terminals`` result.
        """
        ...

    def launch_agent(self, directory: Path, agent: str) -> dict[str, Any]:
        """Start launching an agent.

        Args:
            directory: The checked directory.
            agent: A known agent key.

        Returns:
            The bridge's ``launch_agent`` result.
        """
        ...

    def open_terminal(self, handle: str) -> dict[str, Any]:
        """Prepare an attachment.

        Args:
            handle: The terminal's handle, unchecked.

        Returns:
            The bridge's ``open_terminal`` result.
        """
        ...

    def control_terminal(self, handle: str, token: str, *, controlling: bool) -> bool:
        """Allow or refuse an attachment's input.

        Args:
            handle: The terminal's handle, unchecked.
            token: The attachment's token, unchecked.
            controlling: Whether input reaches the terminal.

        Returns:
            Whether it took effect.
        """
        ...

    def end_agent(self, handle: str) -> dict[str, Any]:
        """Start ending a session.

        Args:
            handle: The terminal's handle, unchecked.

        Returns:
            The bridge's ``end_agent`` result.
        """
        ...


class DashboardIPC(PyloidIPC):
    """IPC Bridge for communication between Python and the web frontend."""

    # Opens a URL in the system's default browser; tests replace it.
    open_browser: Callable[[str], object] = staticmethod(webbrowser.open)

    def __init__(  # noqa: PLR0913
        self,
        on_ready_callback: Callable[[], Any] | None = None,
        on_save_settings: Callable[..., dict[str, Any]] | None = None,
        on_notify: Callable[[str, str], Any] | None = None,
        on_copy: Callable[[str], Any] | None = None,
        hook_install: HookInstallBackend | None = None,
        *,
        terminals: TerminalBackend | None = None,
    ) -> None:
        """Initialize the IPC bridge.

        Args:
            on_ready_callback: Optional function to call when the frontend is ready.
            on_save_settings: Optional function that saves settings changes,
                called with the changes and an ``update_hooks`` keyword.
            on_notify: Optional function that shows a desktop notification,
                called with a title and a message.
            on_copy: Optional function that puts text on the system clipboard.
            hook_install: Optional backend that picks directories and installs
                hooks into them.
            terminals: Optional backend that launches agents and opens their
                terminals.
        """
        super().__init__()
        self.is_ready = False
        self.on_ready_callback = on_ready_callback
        self.on_save_settings = on_save_settings
        self.on_notify = on_notify
        self.on_copy = on_copy
        self.hook_install = hook_install
        self.terminals = terminals

    @Bridge(result=bool)
    def ping(self) -> bool:
        """Verify bridge health.

        Returns:
            bool: Always True if reachable.
        """
        logger.debug("Received ping from frontend.")
        return True

    @Bridge(result=bool)
    def set_ready(self) -> bool:
        """Mark the frontend ready, draining queued updates on the first call.

        Returns:
            bool: Always True.
        """
        if self.is_ready:
            return True
        if self.on_ready_callback:
            self.on_ready_callback()
        self.is_ready = True
        logger.info("Frontend signaled readiness.")
        return True

    @Bridge(result=int)
    def get_stale_threshold(self) -> int:
        """Retrieve the stale threshold in seconds from the configuration.

        Returns:
            int: The stale threshold in seconds.
        """
        logger.debug(
            "Frontend requested stale threshold: %ds",
            settings.dashboard.stale_threshold,
        )
        return settings.dashboard.stale_threshold

    @Bridge(result=int)
    def get_max_active_agents(self) -> int:
        """Retrieve the maximum number of active dashboard cards.

        Returns:
            The configured maximum number of cards.
        """
        logger.debug(
            "Frontend requested maximum active agents: %d",
            settings.dashboard.max_active_agents,
        )
        return settings.dashboard.max_active_agents

    @Bridge(result=str)
    def get_settings(self) -> str:
        """Describe every dashboard setting for the settings editor.

        Returns:
            str: JSON with the fields, save paths, and any hooks file error, or
                with an ``error`` when the dashboard configuration is malformed.
        """
        try:
            return json.dumps(describe_settings(settings))
        except ConfigurationError as error:
            logger.warning("Could not describe settings: %s", error)
            return json.dumps({"error": str(error)})
        except Exception:
            # Raising would reach the window only as an empty reply.
            logger.exception("Failed to describe settings")
            message = "Settings could not be loaded; the dashboard log has details."
            return json.dumps({"error": message})

    @Bridge(str, result=str)
    def save_settings(self, payload: str) -> str:
        """Save settings changes sent by the settings editor.

        Args:
            payload: JSON object with ``changes`` (new dashboard values grouped
                by section) and an optional boolean ``update_hooks``.

        Returns:
            str: JSON describing the outcome.
        """
        request = _json_object(payload) or {}
        changes = request.get("changes")
        update_hooks = request.get("update_hooks", False)
        if (
            self.on_save_settings is None
            or not _is_section_map(changes)
            or not isinstance(update_hooks, bool)
        ):
            return json.dumps({"ok": False, "error": "Invalid settings request"})

        try:
            result = self.on_save_settings(changes, update_hooks=update_hooks)
        except Exception:
            logger.exception("Failed to save settings")
            return json.dumps({"ok": False, "error": "Settings could not be saved"})
        return json.dumps(result)

    @Bridge(result=str)
    def get_ui_state(self) -> str:
        """Return the saved view preferences.

        Returns:
            str: JSON with any saved ``theme``, ``sort``, ``history_filter``,
                ``attention_first``, and ``notify``.
        """
        return json.dumps(frontend_preferences(load_ui_state()))

    @Bridge(str, result=bool)
    def save_ui_state(self, payload: str) -> bool:
        """Save view preferences sent by the frontend.

        Unknown keys, invalid values, and window geometry are ignored.

        Args:
            payload: JSON object with any of ``theme``, ``sort``,
                ``history_filter``, ``attention_first``, and ``notify``.

        Returns:
            bool: True if the request was valid and the state file was written.
        """
        changes = _json_object(payload)
        if changes is None:
            return False
        try:
            update_ui_state(frontend_preferences(changes))
        except OSError:
            logger.exception("Could not save dashboard preferences")
            return False
        return True

    @Bridge(result=str)
    def get_saved_cards(self) -> str:
        """Return the card identities saved from the previous run.

        Cards for a currently denylisted agent are left out, the same as live
        telemetry for that agent.

        Returns:
            str: JSON array of saved cards, each with ``agent``, ``workspace``,
                ``session_id``, ``state``, ``last_seen``, and optionally ``env``.
        """
        denylist = settings.dashboard.agent_denylist
        cards = [card for card in load_saved_cards() if card["agent"] not in denylist]
        return json.dumps(cards)

    @Bridge(str, result=bool)
    def save_cards(self, payload: str) -> bool:
        """Save the current card identities sent by the frontend.

        Invalid entries are dropped rather than rejecting the whole request,
        so one malformed card doesn't lose the rest.

        Args:
            payload: JSON array of the frontend's current cards.

        Returns:
            bool: True if the request was valid and the state file was written.
        """
        cards = _json_array(payload)
        if cards is None:
            return False
        try:
            save_cards(cards)
        except OSError:
            logger.exception("Could not save dashboard card state")
            return False
        return True

    @Bridge(str, result=bool)
    def open_url(self, url: str) -> bool:
        """Open an http or https URL in the system's default browser.

        Any page script can call the bridge, so other schemes, such as
        ``file:``, are refused, and the refused value is not logged.

        Args:
            url: The URL to open.

        Returns:
            bool: True if successful, False otherwise.
        """
        # urlsplit drops control characters and leading spaces, so refuse them
        # rather than open a string other than the one checked.
        parts = urlsplit(url)
        if (
            parts.scheme not in ("http", "https")
            or not parts.netloc
            or any(char.isspace() or not char.isprintable() for char in url)
        ):
            logger.warning("Refused to open a URL that isn't http or https")
            return False
        try:
            logger.info("Opening URL in system browser: %s", url)
            self.open_browser(url)
        except Exception:
            logger.exception("Failed to open URL")
            return False
        else:
            return True

    @Bridge(str, str, result=bool)
    def notify(self, title: str, message: str) -> bool:
        """Show a desktop notification for a card that started needing attention.

        Args:
            title: The notification title.
            message: The notification body.

        Returns:
            bool: True if a notification callback is registered and it succeeds.
        """
        if self.on_notify is None:
            return False
        try:
            self.on_notify(title, message)
        except Exception:
            logger.exception("Failed to show notification")
            return False
        else:
            return True

    @Bridge(str, result=bool)
    def copy_to_clipboard(self, text: str) -> bool:
        """Copy text to the system clipboard.

        Args:
            text: The text to copy.

        Returns:
            bool: True if a copy callback is registered and it succeeds.
        """
        if self.on_copy is None:
            return False
        try:
            self.on_copy(text)
            logger.info("Copied to clipboard")
        except Exception:
            logger.exception("Failed to copy to clipboard")
            return False
        else:
            return True

    @Bridge(result=str)
    def select_install_directory(self) -> str:
        """Ask the user for a directory to install hooks into.

        Returns:
            str: JSON with ``ok``, the chosen ``path``, and its ``agents`` (see
                ``detect_agents``); ``ok`` false alone when cancelled, or with
                an ``error``.
        """
        if self.hook_install is None:
            return json.dumps({"ok": False, "error": "Hook install is unavailable"})
        try:
            result = self.hook_install.select_install_directory()
        except Exception:
            logger.exception("Failed to choose an install directory")
            return json.dumps({"ok": False, "error": "Could not choose a directory"})
        return json.dumps(result)

    @Bridge(str, result=str)
    def detect_agents(self, path: str) -> str:
        """Report which agents a directory uses and which have hooks.

        Args:
            path: Absolute path of the directory.

        Returns:
            str: JSON with ``ok`` and ``agents``, or ``ok`` false and an
                ``error``.
        """
        directory = _install_directory(path)
        if isinstance(directory, str):
            return json.dumps({"ok": False, "error": directory})
        return json.dumps({"ok": True, "agents": detect_agents(directory)})

    @Bridge(str, result=str)
    def install_hooks(self, payload: str) -> str:
        """Start installing some agents' hooks into a directory.

        Args:
            payload: JSON object with the directory ``path`` and a list of
                ``agents`` keys.

        Returns:
            str: JSON with ``ok`` true once the install has started, or ``ok``
                false and an ``error``.
        """
        request = _json_object(payload)
        if request is None:
            return json.dumps({"ok": False, "error": "Invalid install request"})
        directory = _install_directory(request.get("path"))
        if isinstance(directory, str):
            return json.dumps({"ok": False, "error": directory})
        agents = request.get("agents")
        if (
            not is_json_array(agents)
            or not agents
            or not all(isinstance(a, str) and a in INSTALLERS for a in agents)
        ):
            return json.dumps({"ok": False, "error": "Choose at least one known agent"})
        if self.hook_install is None:
            return json.dumps({"ok": False, "error": "Hook install is unavailable"})
        try:
            result = self.hook_install.install_hooks(
                directory, list(dict.fromkeys(agents))
            )
        except Exception:
            logger.exception("Failed to start the hook install")
            return json.dumps({"ok": False, "error": "The install could not start"})
        return json.dumps(result)

    @Bridge(result=str)
    def get_terminals(self) -> str:
        """List the running agents that Vauxhall launched.

        Terminals of a currently denylisted agent are left out, the same as its
        cards.

        Returns:
            str: JSON with ``unavailable``, the reason why this machine can't
                open terminals or null, and ``terminals``, each with
                ``handle``, ``name``, ``workspace``, and ``card``, which is a
                list of the agent's name and session ID, or null.
        """
        if self.terminals is None:
            return json.dumps({"unavailable": _NO_TERMINALS, "terminals": []})
        try:
            return json.dumps(self.terminals.get_terminals())
        except Exception:
            logger.exception("Failed to list the terminals")
            reason = "Could not list the terminals"
            return json.dumps({"unavailable": reason, "terminals": []})

    @Bridge(str, result=str)
    def launch_agent(self, payload: str) -> str:
        """Start an agent in a new terminal; ``launch-done`` tells the outcome.

        Args:
            payload: JSON object with the directory ``path`` and the ``agent``
                key.

        Returns:
            str: JSON with ``ok`` true once the launch has started, or ``ok``
                false and an ``error``.
        """
        request = _json_object(payload)
        if request is None:
            return json.dumps({"ok": False, "error": "Invalid launch request"})
        directory = _install_directory(request.get("path"))
        if isinstance(directory, str):
            return json.dumps({"ok": False, "error": directory})
        agent = request.get("agent")
        if not isinstance(agent, str) or agent not in INSTALLERS:
            return json.dumps({"ok": False, "error": "Choose a known agent"})
        return self._ask_terminals(
            lambda terminals: terminals.launch_agent(directory, agent),
            "The agent could not start",
        )

    @Bridge(str, result=str)
    def open_terminal(self, handle: str) -> str:
        """Prepare to show a terminal, view-only at first.

        Args:
            handle: The terminal's handle.

        Returns:
            str: JSON with ``ok`` true, the ``token`` that opens the terminal's
                socket once, and the style ``nonce``; or ``ok`` false and an
                ``error``.
        """
        return self._ask_terminals(
            lambda terminals: terminals.open_terminal(handle),
            "Could not open the terminal",
        )

    @Bridge(str, result=str)
    def control_terminal(self, payload: str) -> str:
        """Let the page type into a terminal it shows, or stop it.

        Args:
            payload: JSON object with the ``handle``, the ``token`` the page
                opened the terminal with, and the boolean ``controlling``.

        Returns:
            str: JSON with ``ok``, false when the page no longer shows the
                terminal, or doesn't yet.
        """
        request = _json_object(payload) or {}
        handle, token = request.get("handle"), request.get("token")
        controlling = request.get("controlling")
        if (
            self.terminals is None
            or not isinstance(handle, str)
            or not isinstance(token, str)
            or not isinstance(controlling, bool)
        ):
            return json.dumps({"ok": False})
        try:
            changed = self.terminals.control_terminal(
                handle, token, controlling=controlling
            )
        except Exception:
            logger.exception("Failed to change the control of a terminal")
            changed = False
        return json.dumps({"ok": changed})

    @Bridge(str, result=str)
    def end_agent(self, handle: str) -> str:
        """End an agent and its terminal; ``end-done`` tells the outcome.

        Args:
            handle: The terminal's handle.

        Returns:
            str: JSON with ``ok`` true once the work has started, or ``ok``
                false and an ``error``.
        """
        return self._ask_terminals(
            lambda terminals: terminals.end_agent(handle), "Could not end the agent"
        )

    def _ask_terminals(
        self, ask: Callable[[TerminalBackend], dict[str, Any]], failure: str
    ) -> str:
        """Pass a request to the terminal backend.

        Args:
            ask: Makes the request.
            failure: The error to report when the backend raises.

        Returns:
            str: The JSON of its result, or of ``ok`` false and an ``error``.
        """
        if self.terminals is None:
            return json.dumps({"ok": False, "error": _NO_TERMINALS})
        try:
            result = ask(self.terminals)
        except Exception:
            logger.exception("A terminal request failed")
            return json.dumps({"ok": False, "error": failure})
        return json.dumps(result)

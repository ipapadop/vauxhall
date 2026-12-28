# SPDX-FileCopyrightText: 2026 Yiannis Papadopoulos <2738325+ipapadop@users.noreply.github.com>
# SPDX-License-Identifier: MIT

"""The dashboard's window, telemetry dispatch, and settings."""

import logging
import subprocess
from collections import deque
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any, cast

from pyloid import Pyloid
from PySide6.QtCore import QObject, Qt, Signal, Slot

from vauxhall.core.config import ConfigurationError
from vauxhall.core.config_store import (
    check_user_config,
    save_user_config,
)
from vauxhall.core.json_types import is_json_array, is_json_object
from vauxhall.core.logging import get_logger
from vauxhall.core.telemetry import telemetry_validation_error
from vauxhall.dashboard.config import DashboardConfig
from vauxhall.dashboard.config import dashboard_settings as settings
from vauxhall.dashboard.hook_install import HookInstallRunner
from vauxhall.dashboard.ipc import DashboardIPC
from vauxhall.dashboard.mqtt_client import DashboardSubscriber, SubscriberCloser
from vauxhall.dashboard.settings_editor import (
    DASHBOARD_FILE,
    HOOKS_FILE,
    apply_mode,
    changed_fields,
    error_field,
    hook_changes_for,
)
from vauxhall.dashboard.terminal_links import LinkTable
from vauxhall.dashboard.terminal_socket import TerminalSocket
from vauxhall.dashboard.terminals import Terminals
from vauxhall.dashboard.ui_state import (
    load_ui_state,
    update_ui_state,
    visible_position,
    window_geometry,
)
from vauxhall.hooks.agents import INSTALLERS
from vauxhall.hooks.config import HookConfig

logger = get_logger(__name__)

UI_DIR = (Path(__file__).parent / "ui").resolve()
ICON_FILE = UI_DIR / "icon.png"
# At exit, long enough for a connected client to send its DISCONNECT; a client
# still inside a connect attempt has nothing to close cleanly.
SHUTDOWN_CLOSE_SECONDS = 1.0

_NO_SUCH_TERMINAL = "No such terminal"

WindowEvent = Callable[[str, object], None]


class _UIThreadQueue(QObject):
    """Runs window events on the thread that created it, in the order posted."""

    _posted = Signal(str, object)

    def __init__(self, handler: WindowEvent) -> None:
        """Connect the queue to its handler.

        Args:
            handler: Called on this object's thread with each posted event.
        """
        super().__init__()
        self._handler = handler
        # Queued even when posted from this thread, so every event keeps its
        # place in one order.
        self._posted.connect(self._run, Qt.ConnectionType.QueuedConnection)

    def post(self, name: str, data: object) -> None:
        """Queue an event and return without waiting for it to run.

        Args:
            name: The window event name.
            data: The event payload.
        """
        self._posted.emit(name, data)

    @Slot(str, object)
    def _run(self, name: str, data: object) -> None:
        """Hand a queued event to the handler.

        Args:
            name: The window event name.
            data: The event payload.
        """
        self._handler(name, data)


def queue_to_ui_thread(handler: WindowEvent) -> WindowEvent:
    """Return a non-blocking poster that runs ``handler`` on the UI thread.

    Args:
        handler: The function that sends one event to the window.

    Returns:
        WindowEvent: Queues an event for ``handler`` and returns at once.
    """
    return _UIThreadQueue(handler).post


class DashboardApp:
    """Encapsulates the Dashboard application state and logic."""

    def __init__(  # noqa: PLR0913
        self,
        app: Pyloid,
        queue_to_ui: Callable[[WindowEvent], WindowEvent] = queue_to_ui_thread,
        launch_installer: Callable[..., Any] = subprocess.Popen,
        *,
        create_terminals: Callable[[WindowEvent], Terminals] = Terminals,
        terminal_socket: TerminalSocket | None = None,
        style_nonce: str = "",
    ) -> None:
        """Initialize the Dashboard application.

        Must run on the UI thread, which then runs every window event.

        Args:
            app: The Pyloid application instance.
            queue_to_ui: Wraps the window-event handler in a poster that runs
                it on the UI thread without waiting.
            launch_installer: Starts the hook installer's child process, with
                ``subprocess.Popen``'s arguments.
            create_terminals: Creates the worker that launches agents, from the
                event poster. ``run`` starts it.
            terminal_socket: The socket that the UI server serves terminals
                with, or ``None`` if it serves none.
            style_nonce: The nonce that the UI server's policy admits styles
                with.
        """
        self.app = app
        self.window: Any = None
        # Pyloid's window.invoke() waits for the UI thread, so only the UI
        # thread calls it; everyone else posts and moves on. The UI thread
        # alone reads and writes readiness, the pending updates, the last
        # status, and the outbox, so they need no lock.
        self._post = queue_to_ui(self._dispatch)
        self.install_runner = HookInstallRunner(
            self._post,
            select_directory=app.select_directory_dialog,
            launch=launch_installer,
        )
        self.ipc = DashboardIPC(
            on_ready_callback=self._on_frontend_ready,
            on_save_settings=self.save_settings,
            on_notify=self._notify,
            on_copy=self._copy,
            hook_install=self.install_runner,
            terminals=self,
        )
        # The UI thread alone uses the links and the list the page last got.
        self.links = LinkTable()
        self.terminals = create_terminals(self._post)
        self.terminal_socket = terminal_socket
        self.style_nonce = style_nonce
        self._shown_terminals: list[dict[str, Any]] = []
        self.pending_updates: deque[dict[str, Any]] = deque(
            maxlen=settings.dashboard.pending_update_limit
        )
        self.discarded_pending_updates = 0
        self.last_status: str | None = None
        self._outbox: deque[tuple[str, object]] = deque()
        self._sending = False
        self.mqtt: DashboardSubscriber | None = None
        self.mqtt_closer = SubscriberCloser()
        self._subscriber_generation = 0

    def _on_frontend_ready(self) -> None:
        """Mark the frontend ready and send it the last status and queued updates.

        Runs on the UI thread, like every event, so no event can run between
        marking the frontend ready and queuing the backlog ahead of it.
        """
        self.ipc.is_ready = True
        if self.last_status:
            self._outbox.append(("status-update", self.last_status))
        if self.pending_updates:
            logger.info("Draining %d queued updates.", len(self.pending_updates))
        self._outbox.extend(("agent-update", update) for update in self.pending_updates)
        self.pending_updates.clear()
        self._queue_terminals()
        self._send_outbox()

    def _dispatch(self, name: str, data: object) -> None:
        """Send one posted event to the window, or hold it. Runs on the UI thread.

        Args:
            name: The window event name.
            data: The event payload.
        """
        if name == "status-update" and isinstance(data, tuple):
            generation, message = cast("tuple[int, str]", data)
            if generation != self._subscriber_generation:
                return
            self.last_status = data = message
        if name == "terminals-found" and is_json_array(data):
            for linked in self.links.replace(data):
                self.terminals.save_link(linked)
        elif name == "agent-update" and is_json_object(data):
            # Also when nothing is launched: it removes the terminal's handle,
            # which the page must not take for a detail of the event.
            data, linked = self.links.observe(data)
            if linked is not None:
                self.terminals.save_link(linked)
        # Before readiness, and after the window closes, only telemetry is
        # kept; the frontend gets the last status when it becomes ready.
        if not self.ipc.is_ready:
            if name == "agent-update" and is_json_object(data):
                self._hold(data)
            return
        if name != "terminals-found":
            self._outbox.append((name, data))
        # After every event, because telemetry and settings change the list too.
        self._queue_terminals()
        self._send_outbox()

    def _visible_terminals(self) -> list[dict[str, Any]]:
        """List the terminals, without those of denylisted agents.

        Returns:
            The terminals as the page gets them.
        """
        denylist = settings.dashboard.agent_denylist
        return [
            terminal
            for terminal in self.links.snapshot()
            if terminal["name"] not in denylist
        ]

    def _queue_terminals(self) -> None:
        """Put the terminals in the outbox, unless the page has this list."""
        terminals = self._visible_terminals()
        if terminals != self._shown_terminals:
            self._shown_terminals = terminals
            self._outbox.append(("terminals-changed", terminals))

    def _hold(self, telemetry: dict[str, Any]) -> None:
        """Keep telemetry until the frontend is ready, dropping the oldest.

        Args:
            telemetry: The validated telemetry.
        """
        logger.debug("Queuing telemetry for agent: %s", telemetry["agent"])
        if len(self.pending_updates) == self.pending_updates.maxlen:
            self.discarded_pending_updates += 1
            discarded = self.discarded_pending_updates
            if discarded & (discarded - 1) == 0:
                logger.warning(
                    "Discarded oldest pending telemetry update; total discarded: %d",
                    discarded,
                )
        self.pending_updates.append(telemetry)

    def _send_outbox(self) -> None:
        """Send the outbox to the window in order. Runs on the UI thread."""
        # window.invoke() runs a nested event loop that can run the next
        # posted event. That event only joins the outbox, so sends never nest
        # and leave in the order they were queued.
        if self._sending:
            return
        self._sending = True
        try:
            # Shutdown's own Pyloid calls run nested event loops that can
            # reach events posted before the window closed. Sending one to
            # the deleted web view makes Pyloid wait forever for a result.
            while self._outbox and self.ipc.is_ready:
                name, data = self._outbox.popleft()
                # A denylist save posted its settings-changed after this
                # update, so the frontend removes the card before this would
                # revive it.
                if (
                    name == "agent-update"
                    and is_json_object(data)
                    and data["agent"] in settings.dashboard.agent_denylist
                ):
                    logger.debug(
                        "Dropping denylisted agent telemetry: %s", data["agent"]
                    )
                    continue
                try:
                    self.window.invoke(name, data)
                except Exception:
                    logger.exception("Could not send %s to the window", name)
        finally:
            self._sending = False

    def get_terminals(self) -> dict[str, Any]:
        """List the terminals for the page.

        Returns:
            The reason why terminals are unavailable, if any, and the terminals.
        """
        self._shown_terminals = self._visible_terminals()
        # The page may ask while an event is being sent. A list still in the
        # outbox is older than this one, and would replace it.
        lists = [event for event in self._outbox if event[0] == "terminals-changed"]
        for event in lists:
            self._outbox.remove(event)
        return {
            "unavailable": self.terminals.unavailable_reason(),
            "terminals": self._shown_terminals,
        }

    def launch_agent(self, directory: Path, agent: str) -> dict[str, Any]:
        """Start launching an agent in a new terminal.

        Args:
            directory: The agent's working directory.
            agent: The agent's key in ``INSTALLERS``.

        Returns:
            Whether the work started, or the reason why not.
        """
        error = self.terminals.unavailable_reason()
        name = INSTALLERS[agent].agent
        if error is None and name in settings.dashboard.agent_denylist:
            # It would run without a card or a way to open its terminal.
            error = f"{name} is on the agent denylist"
        if error is not None:
            return {"ok": False, "error": error}
        self.terminals.launch(agent, directory)
        return {"ok": True}

    def open_terminal(self, handle: str) -> dict[str, Any]:
        """Issue what the page needs to show a terminal.

        Args:
            handle: The terminal's handle.

        Returns:
            The token and the style nonce, or the reason for a refusal.
        """
        if self.terminal_socket is None or not self._is_visible(handle):
            return {"ok": False, "error": _NO_SUCH_TERMINAL}
        token = self.terminal_socket.issue(handle)
        return {"ok": True, "token": token, "nonce": self.style_nonce}

    def control_terminal(self, handle: str, token: str, *, controlling: bool) -> bool:
        """Let one attachment type into its terminal, or stop it.

        Args:
            handle: The terminal's handle.
            token: The token that the attachment was opened with.
            controlling: Whether input reaches the terminal.

        Returns:
            Whether that attachment still shows the terminal. Taking control
            also needs a terminal that the page may know.
        """
        if controlling and not self._is_visible(handle):
            return False
        return self.terminal_socket is not None and self.terminal_socket.set_control(
            handle, token, controlling=controlling
        )

    def end_agent(self, handle: str) -> dict[str, Any]:
        """Start ending an agent's session.

        A page that shows its terminal sees the attachment exit by itself.

        Args:
            handle: The terminal's handle.

        Returns:
            Whether the work started, or the reason why not.
        """
        if not self._is_visible(handle):
            return {"ok": False, "error": _NO_SUCH_TERMINAL}
        self.terminals.end(handle)
        return {"ok": True}

    def _is_visible(self, handle: str) -> bool:
        """Return whether the page may know a terminal.

        Args:
            handle: The handle a page script sent.

        Returns:
            Whether it is running and its agent isn't denylisted.
        """
        return any(
            terminal["handle"] == handle for terminal in self._visible_terminals()
        )

    def on_telemetry(self, data: object) -> None:
        """Post valid telemetry to the UI thread, which holds it until ready.

        Args:
            data: The telemetry payload received from MQTT.
        """
        try:
            error = telemetry_validation_error(data)
            if error is not None:
                logger.warning("Rejected telemetry: %s", error)
                return

            assert is_json_object(data)
            telemetry = dict(data)

            if telemetry["agent"] in settings.dashboard.agent_denylist:
                logger.debug(
                    "Dropping denylisted agent telemetry: %s", telemetry["agent"]
                )
                return

            self._post("agent-update", telemetry)
        except Exception:
            logger.exception("Error in on_telemetry")

    def _notify(self, title: str, message: str) -> None:
        """Show an OS notification for a card that started needing attention.

        Args:
            title: The notification title.
            message: The notification body.
        """
        self.app.show_notification(title, message)

    def _copy(self, text: str) -> None:
        """Put text on the system clipboard through Qt, which needs no external tools.

        Args:
            text: The text to copy.
        """
        self.app.set_clipboard_text(text)

    def on_status(self, message: str, generation: int) -> None:
        """Post an MQTT status to the UI thread, which records and forwards it.

        Args:
            message: The status to show.
            generation: The generation of the subscriber that reported it. The
                UI thread drops a status from a subscriber since replaced.
        """
        try:
            self._post("status-update", (generation, message))
        except Exception:
            logger.exception("Error in on_status")

    def _status_callback(self) -> Callable[[str], None]:
        """Return the status callback for a new subscriber, retiring older ones.

        A discarded subscriber's network thread can be inside a callback,
        past its stopping check, and post its status after the replacement's.
        Runs on the UI thread, which also checks the generation.

        Returns:
            Callable[[str], None]: Posts a status tagged with the new generation.
        """
        self._subscriber_generation += 1
        return partial(self.on_status, generation=self._subscriber_generation)

    def save_settings(
        self, changes: dict[str, dict[str, object]], *, update_hooks: bool = False
    ) -> dict[str, Any]:
        """Save settings changes and apply those that don't need a restart.

        Both files are validated before either is written, so an invalid
        dashboard or hooks change saves nothing.

        Args:
            changes: New dashboard values, grouped by section.
            update_hooks: Whether to also save the editable MQTT values that
                differ from the ones the hooks use to the hooks file.

        Returns:
            dict[str, Any]: The outcome for the settings editor.
        """
        file = "dashboard"
        hook_changes: dict[str, dict[str, object]] = {}
        try:
            check_user_config(DASHBOARD_FILE, DashboardConfig, changes)
            if update_hooks:
                file = "hooks"
                hook_changes = hook_changes_for(changes, settings.mqtt)
                if hook_changes:
                    check_user_config(HOOKS_FILE, HookConfig, hook_changes)
                file = "dashboard"
            if changes:
                save_user_config(DASHBOARD_FILE, DashboardConfig, changes)
            new_config = DashboardConfig.load()
        except (ConfigurationError, OSError) as error:
            logger.warning("Settings not saved: %s", error)
            return {
                "ok": False,
                "error": str(error),
                # The named field belongs to the hooks file, not the form.
                "field": error_field(str(error)) if file == "dashboard" else None,
                "file": file,
            }

        hooks_error = None
        if hook_changes:
            try:
                save_user_config(HOOKS_FILE, HookConfig, hook_changes)
            except (ConfigurationError, OSError) as error:
                logger.warning("Hooks configuration not saved: %s", error)
                hooks_error = str(error)

        changed = changed_fields(settings, new_config)
        reconnecting = self._apply_settings(new_config, changed)

        return {
            "ok": True,
            "restart_required": [
                key for key in changed if apply_mode(key) == "restart"
            ],
            "reconnecting": reconnecting,
            "hooks_updated": bool(hook_changes) and hooks_error is None,
            "hooks_error": hooks_error,
        }

    def _apply_settings(self, new_config: DashboardConfig, changed: list[str]) -> bool:
        """Replace the running settings and apply changes that take effect now.

        Args:
            new_config: The saved configuration to run with.
            changed: The "section.key" fields that differ from the running ones.

        Returns:
            bool: Whether the MQTT subscriber was restarted.
        """
        settings.mqtt = new_config.mqtt
        settings.logging = new_config.logging
        settings.dashboard = new_config.dashboard
        if not changed:
            return False

        if "logging.level" in changed:
            logging.getLogger().setLevel(new_config.logging.level)

        reconnecting = self.mqtt is not None and any(
            apply_mode(key) == "reconnect" for key in changed
        )
        if reconnecting:
            self._reconnect()

        self._post(
            "settings-changed",
            {
                "stale_threshold": settings.dashboard.stale_threshold,
                "max_active_agents": settings.dashboard.max_active_agents,
                "agent_denylist": settings.dashboard.agent_denylist,
            },
        )
        return reconnecting

    def _reconnect(self) -> None:
        """Replace the MQTT subscriber with one using the current broker settings."""
        assert self.mqtt is not None
        self.mqtt.close(self.mqtt_closer)
        self.mqtt = DashboardSubscriber(
            self.on_telemetry,
            self._status_callback(),
            settings.mqtt.host,
            settings.mqtt.port,
        )
        try:
            self.mqtt.start()
        except Exception:
            logger.exception("Could not reconnect to the MQTT broker")

    def _create_window(self) -> dict[str, Any]:
        """Create the window with its saved size and, if still on screen, position.

        Returns:
            dict[str, Any]: The window geometry saved by the previous run.
        """
        saved_window = load_ui_state().get("window", {})
        # Pyloid reads the icon while the window loads, so it has to be set
        # before the window exists.
        self.app.set_icon(str(ICON_FILE))
        width = saved_window.get("width", settings.dashboard.width)
        self.window = self.app.create_window(
            title=settings.dashboard.window_title,
            width=width,
            height=saved_window.get("height", settings.dashboard.height),
            dev_tools=settings.dashboard.debug,
            IPCs=[self.ipc],
        )
        if {"x", "y"} <= saved_window.keys():
            screens = [
                monitor.available_geometry() for monitor in self.app.get_all_monitors()
            ]
            # Check the width the window has now, not only a saved one: older
            # versions saved no width for a window narrower than the minimum.
            position = visible_position({**saved_window, "width": width}, screens)
            if position is not None:
                self.window.set_position(*position)
        return saved_window

    def _save_window_state(self, previous: dict[str, Any]) -> None:
        """Remember the window's size, position, and maximized state.

        Args:
            previous: The last saved window state, kept for values the window
                cannot report.
        """
        try:
            update_ui_state({"window": window_geometry(self.window, previous)})
        except Exception:
            logger.exception("Could not save the dashboard window state")

    def run(self, ui_url: str) -> None:
        """Run the application.

        Args:
            ui_url: The URL of the served UI page for the window to load.
        """
        saved_window = self._create_window()

        self.mqtt = DashboardSubscriber(self.on_telemetry, self._status_callback())
        try:
            self.mqtt.start()
            self.terminals.start()

            self.window.load_url(ui_url)
            self.window.show_and_focus()
            if saved_window.get("maximized"):
                self.window.maximize()
            self.app.run()
        finally:
            # The window is gone once the UI loop exits; hold any late updates.
            self.ipc.is_ready = False
            self.install_runner.close(SHUTDOWN_CLOSE_SECONDS)
            self.terminals.close(SHUTDOWN_CLOSE_SECONDS)
            self._save_window_state(saved_window)
            self.mqtt.close(self.mqtt_closer)
            if not self.mqtt_closer.finish(SHUTDOWN_CLOSE_SECONDS):
                logger.warning("Exiting before the MQTT connection finished closing")
            logger.info("Vauxhall Dashboard shutting down...")

# SPDX-FileCopyrightText: 2026 Yiannis Papadopoulos <2738325+ipapadop@users.noreply.github.com>
# SPDX-License-Identifier: MIT

"""Launch, list, and end agent sessions through diavlos, on a worker thread.

The modules that need diavlos, ``terminal_child`` and ``terminal_sessions``, are
imported only on the worker, which runs only where diavlos is available.
"""

import asyncio
import dataclasses
import hashlib
import importlib.util
import json
import logging
import os
import queue
import shutil
import signal
import socket
import subprocess
import sys
import threading
from collections.abc import Callable, Mapping
from functools import partial
from pathlib import Path
from typing import Any

from vauxhall.core.config_store import user_config_path
from vauxhall.dashboard.terminal_links import Terminal

logger = logging.getLogger(__name__)

CLOSING = "The dashboard is closing"

# Set by Pyloid or vauxhall.dashboard.graphics for the dashboard's own window,
# or by the tmux that the dashboard itself runs in.
_DROPPED_VARIABLES = frozenset(
    {
        "QSG_RHI_BACKEND",
        "QTWEBENGINE_CHROMIUM_FLAGS",
        "QTWEBENGINE_DICTIONARIES_PATH",
        "QT_QUICK_BACKEND",
        "TMUX",
        "TMUX_PANE",
    }
)

_Event = tuple[str, dict[str, object]]
_Job = Callable[[], _Event | None]


class TerminalError(Exception):
    """A request failed for a reason that the message explains."""


@dataclasses.dataclass(frozen=True)
class Timing:
    """The worker's intervals, in seconds.

    Attributes:
        poll: How long the worker idles before it reads the registry again.
        create: How long a session may take to start.
        grace: How long an interrupted creation may clean up. diavlos lets a
            step finish for 10 seconds before it rolls back.
    """

    poll: float = 5
    create: float = 60
    grace: float = 20


def registry_path(
    environ: Mapping[str, str], *, machine_id: Path = Path("/etc/machine-id")
) -> Path:
    """Return the file that records the sessions launched from one place.

    diavlos records neither the machine nor the tmux server of a session, so
    from another place, such as another machine with the same home directory, a
    running session looks ended. Each place therefore has a file of its own.
    The machine is known by its ID, because its host name can change.

    Args:
        environ: The environment that tmux commands run with.
        machine_id: The file that holds the machine's ID. Without one, as in
            some containers, the host name is used.

    Returns:
        The file, which only Vauxhall uses.
    """
    try:
        machine = machine_id.read_text(encoding="utf-8").strip()
    except OSError:
        machine = ""
    machine = machine or socket.gethostname()
    place = json.dumps([machine, environ.get("TMUX_TMPDIR", "")])
    digest = hashlib.sha256(place.encode()).hexdigest()[:16]
    return user_config_path(f"terminals-{digest}.json")


def multiplexer(which: Callable[[str], object | None] = shutil.which) -> str | None:
    """Return the program that keeps the agents' terminals.

    diavlos can pick one itself (``create_auto_session``), but may then use
    dtach, which doesn't redraw the screen for a terminal that attaches again.

    Args:
        which: Finds a program.

    Returns:
        tmux if it is installed, or else screen, or ``None`` without either.
    """
    return next((name for name in ("tmux", "screen") if which(name)), None)


def child_environment(environ: Mapping[str, str]) -> dict[str, str]:
    """Return the environment for a child process of ``terminal_child``.

    A new tmux server keeps the environment of the process that starts it, so
    the child must not carry the dashboard's MQTT password or Qt settings.

    Args:
        environ: The dashboard's environment.

    Returns:
        The environment without the dashboard's own settings.
    """
    kept = {
        name: value
        for name, value in environ.items()
        if name not in _DROPPED_VARIABLES and not name.startswith("VAUXHALL_")
    }
    return {**kept, "TERM": "xterm-256color"}


class Terminals:
    """The sessions that Vauxhall launched, in a diavlos registry of its own.

    The UI thread calls the public methods, which wait for neither the registry
    lock nor a child process; only ``close`` waits, for a limited time. One
    daemon thread runs the requests in order. It posts ``terminals-found``, a
    list of ``Terminal``, after each request and each idle interval, unless the
    registry can't be read, and then the request's ``launch-done`` or
    ``end-done``.

    When idle, it also releases what diavlos keeps for sessions that have ended,
    and tries again to end those that a request failed to end.
    """

    def __init__(
        self,
        post: Callable[[str, object], None],
        *,
        registry: Path | None = None,
        launch: Callable[..., Any] = subprocess.Popen,
        timing: Timing | None = None,
    ) -> None:
        """Initialize without starting the worker.

        Args:
            post: Posts an event without waiting; called from any thread.
            registry: The diavlos registry file, or ``None`` for that of this
                place.
            launch: Starts the child, with ``subprocess.Popen``'s arguments.
            timing: The worker's intervals.
        """
        self._post = post
        self._registry = registry or registry_path(os.environ)
        self._launch = launch
        self._timing = timing or Timing()
        self._jobs: queue.SimpleQueue[_Job | None] = queue.SimpleQueue()
        self._thread: threading.Thread | None = None
        # Used by the worker only.
        self._unreadable = False
        self._releasable: list[str] = []
        self._unreleased: set[str] = set()
        # Guards the fields below, which the worker shares with close().
        self._lock = threading.Lock()
        self._closing = False
        self._child: Any = None

    @staticmethod
    def unavailable_reason(
        *,
        platform: str = sys.platform,
        which: Callable[[str], object | None] = shutil.which,
        find_spec: Callable[[str], object | None] = importlib.util.find_spec,
    ) -> str | None:
        """Return why this machine can't open terminals.

        Args:
            platform: The platform.
            which: Finds a program.
            find_spec: Finds a module without importing it.

        Returns:
            The reason, or ``None`` if terminals are available.
        """
        if platform != "linux":
            return "Terminals need Linux"
        if multiplexer(which) is None:
            return "Terminals need tmux or screen"
        # diavlos ends an agent's processes with these.
        if which("pgrep") is None or which("pkill") is None:
            return "Terminals need pgrep and pkill"
        if find_spec("diavlos") is None:
            return "Terminals need the diavlos package"
        return None

    def start(self) -> None:
        """Start the worker, unless it runs or terminals are unavailable."""
        if (
            self._thread is not None
            or self._closing
            or self.unavailable_reason() is not None
        ):
            return
        self._thread = threading.Thread(
            target=self._work, name="terminals", daemon=True
        )
        self._thread.start()

    def launch(self, agent: str, directory: Path) -> None:
        """Start an agent in a new session, and post ``launch-done``.

        Args:
            agent: The agent's key in ``INSTALLERS``.
            directory: The agent's working directory.
        """
        self._request("launch-done", None, partial(self._create, agent, directory))

    def end(self, handle: str) -> None:
        """End a session, and post ``end-done``.

        Args:
            handle: The session's handle.
        """

        def end() -> str:
            """End the session.

            Returns:
                Its handle.
            """
            from vauxhall.dashboard import terminal_sessions  # noqa: PLC0415

            asyncio.run(terminal_sessions.end(self._registry, handle))
            return handle

        self._request("end-done", handle, end)

    def save_link(self, terminal: Terminal) -> None:
        """Save a terminal's current card in its registry record.

        Args:
            terminal: The terminal.
        """
        handle, card = terminal.handle, terminal.card

        def save() -> None:
            """Save the card as it was at the request."""
            from vauxhall.dashboard import terminal_sessions  # noqa: PLC0415

            terminal_sessions.save_card(self._registry, handle, card)

        self._jobs.put(save)

    def close(self, timeout: float) -> None:
        """Stop the worker. Sessions keep running.

        A creation in progress is interrupted, so that it ends its unfinished
        session. It isn't killed if it outlives the timeout, because a kill can
        leave that session behind; it finishes after the dashboard has exited.
        Requests that already wait for the worker still run if there is time,
        except launches.

        Args:
            timeout: Seconds to wait.
        """
        with self._lock:
            self._closing = True
        if self._thread is None:
            return
        self._interrupt()
        self._jobs.put(None)
        self._thread.join(timeout)
        if self._thread.is_alive():
            logger.warning("Terminal requests were still running at shutdown")

    def _request(
        self, event: str, handle: str | None, action: Callable[[], str]
    ) -> None:
        """Queue an action whose outcome is posted, or post why it can't run.

        Args:
            event: The event that reports the outcome.
            handle: The handle to report when the action fails.
            action: The action, which returns the handle to report.
        """

        def job() -> _Event:
            """Run the action.

            Returns:
                The event.
            """
            try:
                return event, {"ok": True, "handle": action(), "error": None}
            except Exception as exc:
                _log_failure(exc)
                return event, {"ok": False, "handle": handle, "error": _line(exc)}

        # Here too, because tmux may have been installed since the first start.
        self.start()
        if self._thread is None:
            error = self.unavailable_reason() or CLOSING
            self._post(event, {"ok": False, "handle": handle, "error": error})
        else:
            self._jobs.put(job)

    def _work(self) -> None:
        """Run the queued jobs until ``close``. The worker thread's target."""
        job: _Job | None = _import_diavlos
        while job is not None:
            self._run(job)
            try:
                job = self._jobs.get(timeout=self._timing.poll)
            except queue.Empty:
                job = self._release_ended

    def _run(self, job: _Job) -> None:
        """Run one job, then post the terminals and the job's event.

        Args:
            job: The job.
        """
        event = None
        try:
            event = job()
        except Exception as exc:
            _log_failure(exc)
        terminals = self._read()
        if terminals is not None:
            self._post_safely("terminals-found", terminals)
        if event is not None:
            self._post_safely(*event)

    def _post_safely(self, name: str, data: object) -> None:
        """Post an event, so that a failure loses only that event.

        Args:
            name: The event name.
            data: The payload.
        """
        try:
            self._post(name, data)
        except Exception:
            logger.exception("Could not post %s", name)

    def _read(self) -> list[Terminal] | None:
        """List the terminals, and note the sessions to release at the next poll.

        Returns:
            The terminals, or ``None`` if the registry can't be read.
        """
        try:
            from vauxhall.dashboard import terminal_sessions  # noqa: PLC0415

            terminals, self._releasable = asyncio.run(
                terminal_sessions.read_terminals(self._registry)
            )
        except Exception as exc:
            if not self._unreadable:
                logger.warning("Could not read the terminal registry: %s", _line(exc))
            self._unreadable = True
            self._releasable = []
            return None
        self._unreadable = False
        return terminals

    def _release_ended(self) -> None:
        """Release the sessions that the last reading found ended or half-ended."""
        if not self._releasable:
            return
        from vauxhall.dashboard import terminal_sessions  # noqa: PLC0415

        try:
            failures = asyncio.run(
                terminal_sessions.release(self._registry, self._releasable)
            )
        except Exception as exc:
            failures = dict.fromkeys(self._releasable, exc)
        for handle, exc in failures.items():
            if handle not in self._unreleased:
                logger.warning("Could not release session %s: %s", handle, _line(exc))
        self._unreleased = set(failures)

    def _create(self, agent: str, directory: Path) -> str:
        """Create a session in a child process.

        Args:
            agent: The agent's key.
            directory: The agent's working directory.

        Returns:
            The session's handle.

        Raises:
            TerminalError: If no session started.
        """
        from vauxhall.dashboard.terminal_child import create_argv  # noqa: PLC0415

        argv = create_argv(self._registry, agent, directory)
        with self._lock:
            if self._closing:
                raise TerminalError(CLOSING)
            # A session of its own, so that Ctrl+C in the dashboard's terminal
            # doesn't add a second interrupt, which would end the cleanup.
            child = self._child = self._launch(
                argv,
                env=child_environment(os.environ),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                errors="replace",
                start_new_session=True,
            )
        try:
            return self._wait(child)
        finally:
            with self._lock:
                self._child = None

    def _wait(self, child: Any) -> str:  # noqa: ANN401
        """Wait for a creation, interrupting one that takes too long.

        Args:
            child: The child process.

        Returns:
            The session's handle.

        Raises:
            TerminalError: If no session started.
        """
        late = ""
        try:
            output, error = child.communicate(timeout=self._timing.create)
        except subprocess.TimeoutExpired:
            late = f"Timed out after {self._timing.create:g} seconds: "
            self._interrupt()
            try:
                output, error = child.communicate(timeout=self._timing.grace)
            except subprocess.TimeoutExpired:
                child.kill()
                output, error = child.communicate()
        if child.returncode == 0:
            return output.strip()
        if child.returncode == -signal.SIGKILL:
            reason = "The launch was killed, so its session may still run"
        else:
            # An interrupt while the child still imports leaves a traceback.
            reason = (error.splitlines() or [f"Exit status {child.returncode}"])[-1]
        raise TerminalError(late + reason)

    def _interrupt(self) -> None:
        """Ask the running creation, if any, to clean up and exit.

        Only once, because a second interrupt would end the cleanup.
        """
        with self._lock:
            if self._child is not None:
                self._child.send_signal(signal.SIGINT)
                self._child = None


def _import_diavlos() -> None:
    """Import what every later job, and every attachment, needs.

    Attachments run on the UI server's event loop, where the import would hold
    up every other terminal.
    """
    importlib.import_module("vauxhall.dashboard.terminal_sessions")


def _line(error: Exception) -> str:
    """Return an error as one line.

    Args:
        error: The error.

    Returns:
        The line.
    """
    return " ".join(str(error).split()) or type(error).__name__


def _log_failure(error: Exception) -> None:
    """Log a failed request, with a traceback only if it shows a bug.

    Args:
        error: The failure.
    """
    if isinstance(error, (TerminalError, OSError)):
        logger.warning("A terminal request failed: %s", _line(error))
    else:
        logger.error("A terminal request failed", exc_info=error)

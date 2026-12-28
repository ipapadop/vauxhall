# SPDX-FileCopyrightText: 2026 Yiannis Papadopoulos <2738325+ipapadop@users.noreply.github.com>
# SPDX-License-Identifier: MIT

"""Relay an agent's terminal to the dashboard's page over a WebSocket.

A page opens ``/terminal`` and first sends ``{"token", "rows", "cols"}`` as text,
with a token from ``TerminalSocket.issue``. After that, its binary messages are
input and its text messages ``{"rows", "cols"}``. The server's binary messages
are output, and ``{"exited": true}`` says that the attach child ended.

This path types into running agents, so a terminal only shows output until
``TerminalSocket.set_control`` allows input. The pseudo-terminal modules exist only
on some platforms, so they are imported when a terminal is attached.
"""

import asyncio
import hmac
import json
import logging
import os
import secrets
import signal
import subprocess
import threading
import time
from collections.abc import Callable, Coroutine, Mapping
from contextlib import suppress
from typing import Any, TypeVar

from aiohttp import WSCloseCode, WSMsgType, web

from vauxhall.core.json_types import is_json_object

logger = logging.getLogger(__name__)

_Result = TypeVar("_Result")

# The close code for a missing, unknown, used, or expired token.
REFUSED = 4401

# Fits a normal paste.
MAX_MESSAGE_BYTES = 1024 * 1024

# Input kept for a program that doesn't read it.
INPUT_LIMIT = 4 * MAX_MESSAGE_BYTES

_TOKEN_SECONDS = 10.0
_FIRST_MESSAGE_SECONDS = 5.0
_READ_BYTES = 65536
_MAX_SIZE = 1000
_DEFAULT_SIZE = (24, 80)

# Together they stay well within the second that the dashboard's shutdown has.
_HANGUP_SECONDS = 0.3
_CLOSE_SECONDS = 0.3

_POLL_SECONDS = 0.01

# How long a killed child may take to end. It blocks the event loop.
_KILL_SECONDS = 0.5


class _Connection:
    """One page's socket, and the input it may send to its terminal.

    Only ``set_control`` is called outside the event loop's thread.
    """

    def __init__(self) -> None:
        """Start without a terminal, view-only."""
        self.stopping = asyncio.Event()
        self.ended = asyncio.Event()
        # The spent token it was opened with, set before it is attached.
        self.token = b""
        self._lock = threading.Lock()
        self._controlling = False
        self._pending = bytearray()

    def set_control(self, *, controlling: bool) -> None:
        """Allow or refuse input.

        Once this returns, a refused terminal gets no more input, not even
        what was accepted before.

        Args:
            controlling: Whether input reaches the terminal.
        """
        with self._lock:
            self._controlling = controlling
            if not controlling:
                self._pending.clear()

    def add_input(self, data: bytes) -> bool:
        """Keep input for the terminal, or drop it while viewing.

        Args:
            data: The input.

        Returns:
            Whether it was within the limit.
        """
        with self._lock:
            if not self._controlling:
                return True
            if len(self._pending) + len(data) > INPUT_LIMIT:
                return False
            self._pending += data
            return True

    def write_input(self, terminal: int) -> bool:
        """Write as much input as the terminal takes now.

        Args:
            terminal: The controlling end of the pseudo-terminal, non-blocking.

        Returns:
            Whether input is left.
        """
        # The write is inside the lock, so none can follow a refusal.
        with self._lock:
            if self._pending:
                try:
                    written = os.write(terminal, self._pending[:_READ_BYTES])
                except BlockingIOError:
                    return True
                except OSError:  # The child ended.
                    self._pending.clear()
                else:
                    del self._pending[:written]
            return bool(self._pending)


class TerminalSocket:
    """Hands out tokens for terminals, and serves the sockets that use them.

    ``issue`` and ``set_control`` may be called from any thread. ``handle`` and
    ``close_all`` run on the UI server's event loop.
    """

    def __init__(
        self,
        argv: Callable[[str], list[str]],
        environment: Mapping[str, str],
        *,
        clock: Callable[[], float] = time.monotonic,
        first_message_seconds: float = _FIRST_MESSAGE_SECONDS,
    ) -> None:
        """Start without tokens or terminals.

        Args:
            argv: Returns the command that attaches its terminal to a handle.
                It must make standard input its controlling terminal.
            environment: The command's environment. The agent's terminal can show
                it, so it must hold no secret of the dashboard's.
            clock: Returns the time in seconds, for the age of tokens.
            first_message_seconds: Time a page has to send its token.
        """
        self._argv = argv
        self._environment = environment
        self._clock = clock
        self._first_message_seconds = first_message_seconds
        # Guards the tokens and attachments.
        self._lock = threading.Lock()
        self._tokens: list[tuple[bytes, str, float]] = []
        self._attachments: dict[str, _Connection] = {}
        # These belong to the event loop's thread.
        self._connections: set[_Connection] = set()
        self._closing = False

    def issue(self, handle: str) -> str:
        """Return a token that opens a terminal once, within ten seconds.

        Args:
            handle: The handle to attach to.

        Returns:
            The token.
        """
        token = secrets.token_urlsafe(32)
        with self._lock:
            now = self._clock()
            self._tokens = [entry for entry in self._tokens if now < entry[2]]
            self._tokens.append((token.encode(), handle, now + _TOKEN_SECONDS))
        return token

    def _redeem(self, token: str) -> str | None:
        """Use up a token.

        Args:
            token: The token a page sent.

        Returns:
            Its handle, or ``None`` if it is unknown, used, or expired.
        """
        sent = _encoded(token)
        with self._lock:
            now = self._clock()
            matches = [
                entry for entry in self._tokens if hmac.compare_digest(entry[0], sent)
            ]
            self._tokens = [entry for entry in self._tokens if entry not in matches]
        return next((handle for _, handle, end in matches if now < end), None)

    def set_control(self, handle: str, token: str, *, controlling: bool) -> bool:
        """Let the page that shows a terminal type into it, or stop it.

        This is for one attachment only, so a request that comes after another
        page took over the terminal changes nothing.

        Args:
            handle: The terminal's handle.
            token: The token that the attachment was opened with.
            controlling: Whether input reaches the terminal.

        Returns:
            Whether that attachment still shows the terminal.
        """
        sent = _encoded(token)
        with self._lock:
            connection = self._attachments.get(handle)
            if connection is None or not hmac.compare_digest(connection.token, sent):
                return False
            connection.set_control(controlling=controlling)
            return True

    async def handle(self, request: web.Request) -> web.WebSocketResponse:
        """Serve one page's terminal until either side ends it.

        Args:
            request: The upgrade request.

        Returns:
            The closed socket.

        Raises:
            web.HTTPForbidden: The request isn't from the dashboard's page.
        """
        transport = request.transport
        if transport is None or not _from_own_page(request, transport):
            raise web.HTTPForbidden
        # aiohttp refuses a message of exactly its limit. Compression would only
        # cost time on the loopback interface. Without autoclose, the socket is
        # closed in one place, with a time limit.
        ws = web.WebSocketResponse(
            timeout=_CLOSE_SECONDS,
            autoclose=False,
            compress=False,
            max_msg_size=MAX_MESSAGE_BYTES + 1,
        )
        await ws.prepare(request)
        connection = _Connection()
        if self._closing:
            connection.stopping.set()
        self._connections.add(connection)
        try:
            try:
                code = await self._serve(ws, connection)
            except Exception:
                logger.exception("A terminal's socket failed")
                code = WSCloseCode.INTERNAL_ERROR
            await _close(ws, transport, code)
        except BaseException:
            transport.abort()
            raise
        finally:
            self._connections.discard(connection)
            connection.ended.set()
        return ws

    async def close_all(self) -> None:
        """Hang up every terminal and close every socket, for good."""
        self._closing = True
        connections = list(self._connections)
        for connection in connections:
            connection.stopping.set()
        for connection in connections:
            await connection.ended.wait()

    async def _serve(self, ws: web.WebSocketResponse, connection: _Connection) -> int:
        """Check a page's token, then relay its terminal.

        Args:
            ws: The open socket.
            connection: The socket's state.

        Returns:
            The code to close the socket with.
        """
        accepted = await _first_result(connection.stopping, self._accept(ws))
        if connection.stopping.is_set():
            return WSCloseCode.OK
        if accepted is None:
            return REFUSED
        handle, token, size = accepted
        connection.token = _encoded(token)
        self._register(handle, connection)
        try:
            terminal, child = _start(self._argv(handle), self._environment, size)
        except Exception:
            self._unregister(handle, connection)
            logger.exception("Could not open a terminal")
            return WSCloseCode.INTERNAL_ERROR
        try:
            code = await _first_result(
                connection.stopping,
                _send_output(ws, terminal),
                _receive(ws, terminal, connection),
            )
        finally:
            self._unregister(handle, connection)
            await _end(terminal, child)
        return WSCloseCode.OK if code is None else code

    async def _accept(
        self, ws: web.WebSocketResponse
    ) -> tuple[str, str, tuple[int, int]] | None:
        """Read a page's first message.

        Args:
            ws: The open socket.

        Returns:
            The handle to attach to, its token, and the terminal's size, or
            ``None`` to refuse.
        """
        try:
            async with asyncio.timeout(self._first_message_seconds):
                message = await ws.receive()
        except TimeoutError:
            return None
        if message.type is not WSMsgType.TEXT:
            return None
        fields = _fields(message.data)
        token = fields.get("token")
        if not isinstance(token, str) or (handle := self._redeem(token)) is None:
            return None
        return handle, token, _size(fields) or _DEFAULT_SIZE

    def _register(self, handle: str, connection: _Connection) -> None:
        """Make a connection the only one that shows a terminal.

        Args:
            handle: The terminal's handle.
            connection: The new connection, which is view-only.
        """
        with self._lock:
            previous = self._attachments.get(handle)
            self._attachments[handle] = connection
        if previous is not None:
            previous.set_control(controlling=False)
            previous.stopping.set()

    def _unregister(self, handle: str, connection: _Connection) -> None:
        """Take control from a connection that ends.

        Args:
            handle: The terminal's handle.
            connection: The connection, which another may have replaced.
        """
        with self._lock:
            if self._attachments.get(handle) is connection:
                del self._attachments[handle]
        connection.set_control(controlling=False)


def _encoded(token: str) -> bytes:
    """Return a token as bytes, which a constant-time comparison needs.

    Args:
        token: The token, in which a page can send any characters.

    Returns:
        The bytes.
    """
    return token.encode("utf-8", "surrogatepass")


def _from_own_page(request: web.Request, transport: asyncio.BaseTransport) -> bool:
    """Tell whether a request comes from a page that this server served.

    Browsers let any site open a WebSocket to the loopback address. The host
    is checked too, because a site can point its own name at that address.

    Args:
        request: The upgrade request.
        transport: The request's connection.

    Returns:
        Whether ``Host`` and ``Origin`` both name the server's own address.
    """
    host = f"127.0.0.1:{transport.get_extra_info('sockname')[1]}"
    return request.headers.getall("Host", []) == [host] and request.headers.getall(
        "Origin", []
    ) == [f"http://{host}"]


async def _first_result(
    stopping: asyncio.Event, *coroutines: Coroutine[Any, Any, _Result]
) -> _Result | None:
    """Run coroutines until one ends or the event is set, then cancel the rest.

    A failure other than the page's leaving is raised.

    Args:
        stopping: The event.
        *coroutines: The coroutines.

    Returns:
        The result of the first to end, or ``None`` if none did or the page left.
    """
    stop = asyncio.create_task(stopping.wait())
    tasks = [asyncio.create_task(coroutine) for coroutine in coroutines]
    try:
        await asyncio.wait([stop, *tasks], return_when=asyncio.FIRST_COMPLETED)
        finished = [task for task in tasks if task.done()]
    finally:
        for task in (stop, *tasks):
            task.cancel()
        await asyncio.gather(stop, *tasks, return_exceptions=True)
    for task in finished:
        with suppress(ConnectionError):  # The page left.
            return task.result()
    return None


async def _send_output(ws: web.WebSocketResponse, terminal: int) -> int:
    """Send output until the child ends, then say that it did.

    Each read waits for the previous send, so a page that falls behind blocks
    the program instead of filling the dashboard's memory.

    Args:
        ws: The open socket.
        terminal: The controlling end of the pseudo-terminal, non-blocking.

    Returns:
        The code to close the socket with.
    """
    loop = asyncio.get_running_loop()
    readable = asyncio.Event()
    while True:
        readable.clear()
        loop.add_reader(terminal, readable.set)
        try:
            await readable.wait()
        finally:
            loop.remove_reader(terminal)
        try:
            data = os.read(terminal, _READ_BYTES)
        except BlockingIOError:
            continue
        except OSError:  # Linux reports the end as EIO.
            data = b""
        if not data:
            await ws.send_json({"exited": True})
            return WSCloseCode.OK
        await ws.send_bytes(data)


async def _receive(
    ws: web.WebSocketResponse, terminal: int, connection: _Connection
) -> int:
    """Apply a page's input and sizes until it leaves.

    It never waits for the terminal, so it notices at once when the page
    disappears.

    Args:
        ws: The open socket.
        terminal: The controlling end of the pseudo-terminal, non-blocking.
        connection: The socket's state.

    Returns:
        The code to close the socket with.
    """
    loop = asyncio.get_running_loop()

    def write_more() -> None:
        """Write waiting input now that the terminal takes some."""
        if not connection.write_input(terminal):
            loop.remove_writer(terminal)

    while True:
        message = await ws.receive()
        if message.type is WSMsgType.BINARY:
            if not connection.add_input(message.data):
                logger.warning("Closing a terminal that doesn't read its input")
                return WSCloseCode.INTERNAL_ERROR
            if connection.write_input(terminal):
                loop.add_writer(terminal, write_more)
        elif message.type is WSMsgType.TEXT:
            size = _size(_fields(message.data))
            if size is not None:
                _resize(terminal, size)
        else:
            return WSCloseCode.OK


async def _close(
    ws: web.WebSocketResponse, transport: asyncio.Transport, code: int
) -> None:
    """Close a socket, without waiting long for a page that doesn't answer.

    Args:
        ws: The socket.
        transport: Its connection.
        code: The close code.
    """
    try:
        async with asyncio.timeout(_CLOSE_SECONDS):
            await ws.close(code=code)
    except TimeoutError:
        transport.abort()
    # A closing connection otherwise stays until the page reads what is left.
    if transport.get_write_buffer_size():
        transport.abort()


def _fields(text: str) -> dict[str, Any]:
    """Parse a JSON object.

    Args:
        text: The text a page sent.

    Returns:
        The object, empty when the text isn't one.
    """
    try:
        fields = json.loads(text)
    except (ValueError, RecursionError):
        return {}
    return fields if is_json_object(fields) else {}


def _size(fields: dict[str, Any]) -> tuple[int, int] | None:
    """Read a terminal size.

    Args:
        fields: A message's fields.

    Returns:
        The rows and columns, or ``None`` unless both are within the limits.
    """
    rows, cols = fields.get("rows"), fields.get("cols")
    # Not isinstance, which would take true as 1.
    if type(rows) is not int or type(cols) is not int:
        return None
    if not (1 <= rows <= _MAX_SIZE and 1 <= cols <= _MAX_SIZE):
        return None
    return rows, cols


def _resize(terminal: int, size: tuple[int, int]) -> None:
    """Set the size of a pseudo-terminal.

    Args:
        terminal: Either end of it.
        size: The rows and columns.
    """
    import termios  # noqa: PLC0415

    termios.tcsetwinsize(terminal, size)


def _start(
    argv: list[str], environment: Mapping[str, str], size: tuple[int, int]
) -> tuple[int, subprocess.Popen[bytes]]:
    """Start a child in a new session, on a new pseudo-terminal.

    Args:
        argv: The command, which makes the terminal its controlling one: that
            takes a ``preexec_fn`` here, which is unsafe with threads.
        environment: The command's environment.
        size: The rows and columns.

    Returns:
        The controlling end of the pseudo-terminal, non-blocking, and the child.
    """
    import pty  # noqa: PLC0415

    terminal, child_end = pty.openpty()
    try:
        _resize(terminal, size)
        os.set_blocking(terminal, False)
        child = subprocess.Popen(
            argv,
            stdin=child_end,
            stdout=child_end,
            stderr=child_end,
            env=environment,
            start_new_session=True,
        )
    except BaseException:
        os.close(terminal)
        raise
    finally:
        os.close(child_end)
    return terminal, child


async def _end(terminal: int, child: subprocess.Popen[bytes]) -> None:
    """Hang up a child's process group, and kill what is left of it.

    The group holds only the attach child and its tmux client, so the session
    and its agent keep running.

    Args:
        terminal: The controlling end of the pseudo-terminal, which is closed.
        child: The child, which leads its process group.
    """
    loop = asyncio.get_running_loop()
    loop.remove_reader(terminal)
    loop.remove_writer(terminal)
    _signal_group(child, signal.SIGHUP)
    os.close(terminal)
    deadline = time.monotonic() + _HANGUP_SECONDS
    try:
        # Nothing announces the exit of a child that isn't reaped.
        while not _has_exited(child) and time.monotonic() < deadline:  # noqa: ASYNC110
            await asyncio.sleep(_POLL_SECONDS)
    finally:
        # Also when cancelled, and also after the child itself exited: its tmux
        # client may remain, and the tmux server treats its loss as a detach.
        _signal_group(child, signal.SIGKILL)
        try:
            child.wait(_KILL_SECONDS)
        except subprocess.TimeoutExpired:
            logger.warning("A terminal's process %s didn't end", child.pid)


def _has_exited(child: subprocess.Popen[bytes]) -> bool:
    """Tell whether a child exited, without reaping it.

    Until it is reaped, no other process group can get its number.

    Args:
        child: The child.

    Returns:
        Whether it exited.
    """
    options = os.WEXITED | os.WNOHANG | os.WNOWAIT
    return os.waitid(os.P_PID, child.pid, options) is not None


def _signal_group(child: subprocess.Popen[bytes], number: signal.Signals) -> None:
    """Send a signal to a child's process group.

    Args:
        child: The child, not reaped yet.
        number: The signal.
    """
    try:
        os.killpg(child.pid, number)
    except OSError:
        logger.exception("Could not signal a terminal's process group")

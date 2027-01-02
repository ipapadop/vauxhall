# SPDX-FileCopyrightText: 2026 Yiannis Papadopoulos <2738325+ipapadop@users.noreply.github.com>
# SPDX-License-Identifier: MIT

"""Tests for the relay between the page and an agent's terminal.

An echo program stands in for the attach child. The client runs in this
thread and the server in its own, as in the dashboard.
"""

import asyncio
import functools
import json
import logging
import os
import re
import subprocess
import sys
import time
from collections.abc import AsyncIterator, Callable, Coroutine, Iterator
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import MagicMock
from urllib.parse import urlsplit

import aiohttp
import pytest

from vauxhall.dashboard import terminal_socket
from vauxhall.dashboard.terminal_socket import (
    INPUT_LIMIT,
    MAX_MESSAGE_BYTES,
    REFUSED,
    TerminalSocket,
)
from vauxhall.dashboard.terminals import child_environment
from vauxhall.dashboard.ui_server import UIServer

if TYPE_CHECKING:
    from tests.dashboard.terminal_host import TerminalHost

HANDLE = "handle-1"
WAIT_SECONDS = 10

needs_terminal = pytest.mark.skipif(
    sys.platform != "linux", reason="terminals need Linux"
)

# Each program makes the terminal its controlling one, as the attach child must,
# then names its process and the size it started with.
START = """
import fcntl, os, signal, subprocess, sys, termios, threading, time, tty
fcntl.ioctl(0, termios.TIOCSCTTY, 0)
tty.setraw(0)
def report(name):
    size = os.get_terminal_size(0)
    os.write(1, f"<{name} {os.getpid()} {size.lines} {size.columns}>".encode())
"""
# A thread waits for the resizes, because a Python signal handler doesn't run
# when the signal comes just before a blocking read.
ECHO = f"""{START}
signal.pthread_sigmask(signal.SIG_BLOCK, {{signal.SIGWINCH}})
def keep_size():
    while signal.sigwait({{signal.SIGWINCH}}):
        report("resized")
threading.Thread(target=keep_size, daemon=True).start()
report("ready")
while data := os.read(0, 65536):
    while data:
        data = data[os.write(1, data):]
"""
EXIT = f"""{START}
report("ready")
sys.stdout.write("x" * 200_000 + "last words")
"""
ENVIRONMENT = f"""{START}
report("ready")
os.write(1, f"<{{sorted(n for n in os.environ if n.startswith('TEST_'))}}>".encode())
os.read(0, 1)
"""
# Leaves a file in the directory argv[1], since the test no longer reads the
# terminal when it hangs up.
HANGUP = f"""{START}
def hung_up(*_):
    open(sys.argv[1] + "/hangup", "w").close()
    os._exit(0)
signal.signal(signal.SIGHUP, hung_up)
report("ready")
while True:
    time.sleep(1)
"""
IGNORE = f"""{START}
signal.signal(signal.SIGHUP, signal.SIG_IGN)
report("ready")
while True:
    time.sleep(1)
"""
# The process that ignores the signal isn't the one the dashboard started.
MEMBER = f"""{START}
signal.signal(signal.SIGHUP, signal.SIG_IGN)
member = subprocess.Popen(["sleep", "600"])
signal.signal(signal.SIGHUP, signal.SIG_DFL)
os.write(1, f"<member {{member.pid}}>".encode())
report("ready")
while True:
    time.sleep(1)
"""
FLOOD = f"""{START}
def keep_input():
    while data := os.read(0, 65536):
        with open(sys.argv[1] + "/input", "ab") as file:
            file.write(data)
threading.Thread(target=keep_input, daemon=True).start()
with open(sys.argv[1] + "/pid.tmp", "w") as file:
    file.write(str(os.getpid()))
os.rename(sys.argv[1] + "/pid.tmp", sys.argv[1] + "/pid")
written = 0
with open(sys.argv[1] + "/written", "w") as file:
    while True:
        written += os.write(1, b"x" * 65536)
        file.seek(0)
        file.write(str(written))
        file.flush()
"""


def in_loop(
    test: Callable[..., Coroutine[object, object, None]],
) -> Callable[..., None]:
    """Run a coroutine test in its own event loop."""

    @functools.wraps(test)
    def run(*args: object, **kwargs: object) -> None:
        asyncio.run(test(*args, **kwargs))

    return run


class Clock:
    """A clock that the test moves."""

    def __init__(self) -> None:
        """Start at zero."""
        self.now = 0.0

    def __call__(self) -> float:
        """Return the time."""
        return self.now


class Client:
    """The page's end of a terminal."""

    def __init__(self, ws: aiohttp.ClientWebSocketResponse) -> None:
        """Wrap an open socket."""
        self.ws = ws
        self.token = ""
        self.output = b""

    async def _read(self) -> None:
        """Read one message of output."""
        message = await self.ws.receive()
        assert message.type is aiohttp.WSMsgType.BINARY, message.type
        self.output += message.data

    async def read_until(self, text: bytes) -> bytes:
        """Read output until it holds a text."""
        async with asyncio.timeout(WAIT_SECONDS):
            while text not in self.output:
                await self._read()
        return self.output

    async def report(self, name: str) -> list[int]:
        """Read the latest report of the program."""
        pattern = re.compile(rf"<{name} ([\d ]+)>".encode())
        async with asyncio.timeout(WAIT_SECONDS):
            while not (found := pattern.findall(self.output)):
                await self._read()
        return [int(number) for number in found[-1].split()]

    async def close_code(self) -> int | None:
        """Wait for the server to close the socket."""
        async with asyncio.timeout(WAIT_SECONDS):
            while not self.ws.closed:
                await self.ws.receive()
        return self.ws.close_code

    def vanish(self) -> None:
        """Drop the connection without a closing handshake."""
        connection = self.ws._response.connection
        assert connection is not None
        assert connection.transport is not None
        connection.transport.abort()


class Relay:
    """A running UI server whose terminals run a test program."""

    def __init__(
        self,
        root: Path,
        *,
        first_message_seconds: float = 5.0,
        command: Callable[[str], list[str]] | None = None,
        environment: dict[str, str] | None = None,
    ) -> None:
        """Start the server."""
        self.root = root
        self.program = ECHO
        self.attached: list[str] = []
        self.clock = Clock()
        self.environment = environment or dict(os.environ)
        self.socket = TerminalSocket(
            command or self._argv,
            self.environment,
            clock=self.clock,
            first_message_seconds=first_message_seconds,
        )
        self.server = UIServer(root, 0, self.socket)
        self.port = urlsplit(self.server.url).port
        self.origin = f"http://127.0.0.1:{self.port}"

    def _argv(self, handle: str) -> list[str]:
        """Return the command that stands in for the attach child."""
        self.attached.append(handle)
        return [sys.executable, "-c", self.program, str(self.root)]

    @asynccontextmanager
    async def connect(self, **options: object) -> AsyncIterator[Client]:
        """Open a WebSocket without sending anything."""
        arguments = {"origin": self.origin, "max_msg_size": 0, **options}
        async with (
            aiohttp.ClientSession() as session,
            session.ws_connect(f"{self.origin}/terminal", **arguments) as ws,
        ):
            yield Client(ws)

    @asynccontextmanager
    async def attach(
        self, rows: object = 24, cols: object = 80
    ) -> AsyncIterator[Client]:
        """Open a terminal with a new token."""
        async with self.connect() as client:
            client.token = self.socket.issue(HANDLE)
            await client.ws.send_json(
                {"token": client.token, "rows": rows, "cols": cols}
            )
            yield client

    def control(self, client: Client, *, controlling: bool) -> bool:
        """Change whether a client may type, as its page would."""
        return self.socket.set_control(HANDLE, client.token, controlling=controlling)


@pytest.fixture
def relay(tmp_path: Path) -> Iterator[Relay]:
    """A running relay, closed after the test."""
    running = Relay(tmp_path)
    try:
        yield running
    finally:
        if running.server._thread.is_alive():
            running.server.close(1.0)


def gone(pid: int) -> bool:
    """Tell whether a process has ended and was reaped."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False


async def eventually(
    condition: Callable[[], bool], what: str, seconds: float = WAIT_SECONDS
) -> None:
    """Wait for a condition, failing the test when it never holds."""
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, f"timed out waiting for {what}"
        await asyncio.sleep(0.01)


async def refused_with(relay: Relay, first: str | bytes) -> int | None:
    """Send a first message and return the code the server closes with."""
    async with relay.connect() as client:
        if isinstance(first, str):
            await client.ws.send_str(first)
        else:
            await client.ws.send_bytes(first)
        return await client.close_code()


def test_the_server_needs_no_terminal_modules() -> None:
    """The dashboard starts where pseudo-terminals are missing."""
    script = """
import sys
for name in ("fcntl", "pty", "termios", "tty"):
    sys.modules[name] = None
import vauxhall.dashboard.terminal_socket, vauxhall.dashboard.ui_server
"""
    subprocess.run([sys.executable, "-c", script], check=True)


@pytest.mark.parametrize(
    "options",
    [
        {"origin": None},
        {"origin": "null"},
        {"origin": "http://127.0.0.1"},
        {"origin": "http://127.0.0.1:1"},
        {"origin": "http://localhost:PORT"},
        {"origin": "https://127.0.0.1:PORT"},
        {"origin": "http://127.0.0.1:PORT/"},
        {"headers": {"Host": "127.0.0.1"}},
        {"headers": {"Host": "localhost:PORT"}},
        {"headers": {"Host": "attacker.example:PORT"}},
    ],
    ids=str,
)
def test_refuses_another_origin_or_host(relay: Relay, options: dict) -> None:
    """Another site, or a rebound host name, gets no WebSocket at all."""
    filled = json.loads(json.dumps(options).replace("PORT", str(relay.port)))
    token = relay.socket.issue(HANDLE)

    async def connect() -> None:
        """Try to open a terminal."""
        async with relay.connect(**filled) as client:
            await client.ws.send_json({"token": token, "rows": 24, "cols": 80})

    with pytest.raises(aiohttp.WSServerHandshakeError) as refused:
        asyncio.run(connect())

    assert refused.value.status == 403
    assert relay.attached == []


@pytest.mark.parametrize(
    "first",
    [
        "",
        "not json",
        "[" * 100_000,
        "[]",
        "{}",
        '{"token": null}',
        '{"token": 1}',
        '{"token": ""}',
        '{"token": "unknown"}',
        json.dumps({"token": chr(0xD800)}),
        b"{}",
    ],
    ids=lambda first: repr(first[:20]),
)
def test_refuses_a_first_message_without_a_token(
    relay: Relay, first: str | bytes
) -> None:
    """Anything but a known token closes the socket and starts nothing."""
    relay.socket.issue(HANDLE)

    assert asyncio.run(refused_with(relay, first)) == REFUSED == 4401
    assert relay.attached == []


def test_refuses_a_token_sent_as_binary(relay: Relay) -> None:
    """The first message is text; binary is terminal input."""
    first = json.dumps({"token": relay.socket.issue(HANDLE)}).encode()

    assert asyncio.run(refused_with(relay, first)) == REFUSED


def test_a_token_expires_after_ten_seconds(relay: Relay) -> None:
    """A token that wasn't used at once is worthless."""
    first = json.dumps({"token": relay.socket.issue(HANDLE)})
    relay.clock.now = 10.0

    assert asyncio.run(refused_with(relay, first)) == REFUSED
    assert relay.attached == []


def test_refuses_a_client_that_sends_nothing(tmp_path: Path) -> None:
    """A silent client doesn't keep its connection."""
    relay = Relay(tmp_path, first_message_seconds=0.1)

    async def wait() -> int | None:
        """Connect and send nothing."""
        async with relay.connect() as client:
            return await client.close_code()

    try:
        assert asyncio.run(wait()) == REFUSED
    finally:
        relay.server.close(1.0)


def test_server_close_ends_a_socket_that_waits_for_its_token(relay: Relay) -> None:
    """Shutdown doesn't wait for the first message."""

    async def close() -> float:
        """Close the server under an open socket."""
        async with relay.connect() as client:
            started = time.monotonic()
            closing = asyncio.to_thread(relay.server.close, 1.0)
            await asyncio.gather(closing, client.close_code())
            return time.monotonic() - started

    assert asyncio.run(close()) < 1.0
    assert not relay.server._thread.is_alive()


def test_control_needs_an_attachment(relay: Relay) -> None:
    """A handle that no page shows can't be controlled, token or not."""
    token = relay.socket.issue(HANDLE)

    assert relay.socket.set_control(HANDLE, token, controlling=True) is False


@needs_terminal
@in_loop
async def test_a_token_works_once(relay: Relay) -> None:
    """The token opens its handle's terminal, then never again."""
    first = json.dumps({"token": relay.socket.issue(HANDLE), "rows": 24, "cols": 80})
    relay.clock.now = 9.9

    async with relay.connect() as client:
        await client.ws.send_str(first)
        await client.report("ready")
        assert await refused_with(relay, first) == REFUSED

    assert relay.attached == [HANDLE]


@needs_terminal
@in_loop
async def test_input_needs_control_which_no_later_attachment_inherits(
    relay: Relay,
) -> None:
    """Input sent while viewing is dropped for good, not kept for later."""
    async with relay.attach() as client:
        await client.report("ready")
        await client.ws.send_bytes(b"[viewing]")
        # A resize is answered, so the input before it was handled.
        await client.ws.send_json({"rows": 30, "cols": 90})
        await client.report("resized")
        assert relay.control(client, controlling=True) is True
        await client.ws.send_bytes(b"[controlling]")
        await client.read_until(b"[controlling]")
        assert relay.control(client, controlling=False) is True
        await client.ws.send_bytes(b"[released]")
        await client.ws.send_json({"rows": 31, "cols": 91})
        await client.read_until(b" 31 91>")
        assert relay.control(client, controlling=True) is True
        await client.ws.send_bytes(b"[again]")
        output = await client.read_until(b"[again]")
        assert b"[viewing]" not in output
        assert b"[released]" not in output

    await eventually(
        lambda: not relay.control(client, controlling=True), "the attachment to end"
    )
    async with relay.attach() as client:
        await client.report("ready")
        await client.ws.send_bytes(b"[inherited]")
        await client.ws.send_json({"rows": 30, "cols": 90})
        await client.report("resized")
        assert relay.control(client, controlling=True) is True
        await client.ws.send_bytes(b"[end]")
        assert b"[inherited]" not in await client.read_until(b"[end]")


@needs_terminal
@pytest.mark.parametrize("token", ["", "unknown", chr(0xD800)], ids=ascii)
@in_loop
async def test_control_needs_the_token_of_the_attachment(
    relay: Relay, caplog: pytest.LogCaptureFixture, token: str
) -> None:
    """Another token changes nothing, and none is ever logged."""
    caplog.set_level(logging.DEBUG)

    async with relay.attach() as client:
        await client.report("ready")
        unused = relay.socket.issue(HANDLE)
        for wrong in (token, unused):
            assert not relay.socket.set_control(HANDLE, wrong, controlling=True)
        await client.ws.send_bytes(b"[wrong]")
        await client.ws.send_json({"rows": 30, "cols": 90})
        await client.report("resized")
        assert relay.control(client, controlling=True) is True
        await client.ws.send_bytes(b"[right]")
        assert b"[wrong]" not in await client.read_until(b"[right]")

    assert client.token not in caplog.text


@needs_terminal
@in_loop
async def test_sizes_outside_the_limits_are_ignored(relay: Relay) -> None:
    """The terminal has its size before the program starts, and keeps valid ones."""
    async with relay.attach(1000, 1) as client:
        assert (await client.report("ready"))[1:] == [1000, 1]
        for value in (0, 1001, -1, 1.5, "30", None, True, 10**30):
            await client.ws.send_json({"rows": value, "cols": 90})
            await client.ws.send_json({"rows": 30, "cols": value})
        for text in ("", "[]", "{}", "[" * 100_000):
            await client.ws.send_str(text)
        await client.ws.send_json({"rows": 31, "cols": 91})
        assert (await client.report("resized"))[1:] == [31, 91]
        assert client.output.count(b"<resized") == 1


@needs_terminal
@in_loop
async def test_a_bad_first_size_falls_back_to_a_usual_one(relay: Relay) -> None:
    """The token was spent, so the terminal opens anyway."""
    async with relay.attach(0, "wide") as client:
        assert (await client.report("ready"))[1:] == [24, 80]


@needs_terminal
@in_loop
async def test_the_child_gets_only_the_given_environment(
    relay: Relay, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The dashboard's own variables, such as its broker password, stay in it."""
    monkeypatch.setenv("TEST_SECRET", "hunter2")
    relay.environment["TEST_GIVEN"] = "1"
    relay.program = ENVIRONMENT

    async with relay.attach() as client:
        assert b"<['TEST_GIVEN']>" in await client.read_until(b"]>")


@needs_terminal
@in_loop
async def test_a_large_paste_arrives_whole_and_a_larger_one_closes(
    relay: Relay,
) -> None:
    """1 MiB is a normal paste; more ends the socket instead of filling memory."""
    paste = b"{" + b"0123456789abcdef" * (MAX_MESSAGE_BYTES // 16 - 1) + b"x" * 14
    paste += b"}"
    assert len(paste) == 1024 * 1024

    async with relay.attach() as client:
        await client.report("ready")
        relay.control(client, controlling=True)
        await client.ws.send_bytes(paste)
        assert (await client.read_until(b"}")).endswith(paste)
        await client.ws.send_bytes(paste + b"x")
        # The server closes without reading the rest, which can reset the
        # connection before the client reads the close code.
        assert await client.close_code() in {
            aiohttp.WSCloseCode.MESSAGE_TOO_BIG,
            aiohttp.WSCloseCode.ABNORMAL_CLOSURE,
        }


@needs_terminal
@in_loop
async def test_input_that_the_program_never_reads_is_bounded(
    relay: Relay, caplog: pytest.LogCaptureFixture
) -> None:
    """A program that hangs can't make the dashboard hold ever more input."""
    relay.program = HANGUP

    async with relay.attach() as client:
        pid = (await client.report("ready"))[0]
        relay.control(client, controlling=True)
        with suppress(ConnectionError):
            for _ in range(INPUT_LIMIT // MAX_MESSAGE_BYTES + 2):
                await client.ws.send_bytes(b"secret" * (MAX_MESSAGE_BYTES // 6))
        assert await client.close_code() != aiohttp.WSCloseCode.OK

    assert gone(pid)
    assert "doesn't read its input" in caplog.text
    assert "secret" not in caplog.text


@needs_terminal
@in_loop
async def test_releasing_control_drops_input_still_waiting(relay: Relay) -> None:
    """Input the program hasn't been given yet is no longer typed."""
    relay.program = HANGUP

    async with relay.attach() as client:
        await client.report("ready")
        relay.control(client, controlling=True)
        await client.ws.send_bytes(b"x" * MAX_MESSAGE_BYTES)
        pending = relay.socket._attachments[HANDLE]._pending
        await eventually(lambda: len(pending) > 0, "input to wait")
        relay.control(client, controlling=False)
        assert len(pending) == 0


@needs_terminal
@pytest.mark.parametrize("vanish", [False, True], ids=["closed", "vanished"])
@in_loop
async def test_closing_hangs_up_and_reaps(relay: Relay, *, vanish: bool) -> None:
    """The program gets SIGHUP, with or without a closing handshake."""
    relay.program = HANGUP

    async with relay.attach() as client:
        pid = (await client.report("ready"))[0]
        if vanish:
            client.vanish()
        else:
            await client.ws.close()
        await eventually(lambda: gone(pid), "the program to end")

    assert (relay.root / "hangup").exists()


@needs_terminal
@pytest.mark.parametrize("program", [IGNORE, MEMBER], ids=["leader", "member"])
@in_loop
async def test_kills_a_process_group_that_ignores_the_hangup(
    relay: Relay, program: str
) -> None:
    """Nothing of the attach child outlives the page for long."""
    relay.program = program

    async with relay.attach() as client:
        pids = [(await client.report("ready"))[0]]
        if program is MEMBER:
            pids += await client.report("member")
        await client.ws.close()
        # The member's new parent reaps it, in its own time.
        await eventually(lambda: all(map(gone, pids)), "the group to end")


@needs_terminal
@in_loop
async def test_a_second_attachment_closes_the_first(relay: Relay) -> None:
    """One page at a time shows a terminal, and the new one only views it."""
    async with relay.attach() as first:
        old = (await first.report("ready"))[0]
        assert relay.control(first, controlling=True) is True
        async with relay.attach() as second:
            assert await first.close_code() == aiohttp.WSCloseCode.OK
            await eventually(lambda: gone(old), "the first program to end")
            await second.report("ready")
            # A grant that the first page asked for comes too late.
            assert relay.control(first, controlling=True) is False
            await second.ws.send_bytes(b"[typed]")
            await second.ws.send_json({"rows": 30, "cols": 90})
            await second.report("resized")
            # The end of the first didn't unregister the second.
            assert relay.control(second, controlling=True) is True
            # Nor can the first page take control away.
            assert relay.control(first, controlling=False) is False
            await second.ws.send_bytes(b"[end]")
            assert b"[typed]" not in await second.read_until(b"[end]")


@needs_terminal
@in_loop
async def test_reports_the_exit_after_the_last_output(relay: Relay) -> None:
    """All output arrives, then the exit, then a normal close."""
    relay.program = EXIT

    async with relay.attach() as client:
        output = await client.read_until(b"last words")
        assert output.count(b"x") == 200_000
        message = await client.ws.receive_str(timeout=WAIT_SECONDS)
        assert json.loads(message) == {"exited": True}
        assert await client.close_code() == aiohttp.WSCloseCode.OK


@needs_terminal
@in_loop
async def test_a_program_that_cannot_start_closes_the_socket(
    relay: Relay, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The failure is logged and the handle can't be controlled."""
    monkeypatch.setattr(sys, "executable", str(relay.root / "missing"))

    async with relay.attach() as client:
        assert await client.close_code() == aiohttp.WSCloseCode.INTERNAL_ERROR
        assert relay.control(client, controlling=True) is False

    assert "Could not open a terminal" in caplog.text


@needs_terminal
@in_loop
async def test_a_fault_in_the_relay_closes_with_an_error(
    relay: Relay, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The page can tell a fault from a normal end, and the program ends too."""
    async with relay.attach() as client:
        pid = (await client.report("ready"))[0]
        monkeypatch.setattr(
            terminal_socket, "_resize", MagicMock(side_effect=RuntimeError("fault"))
        )
        await client.ws.send_json({"rows": 30, "cols": 90})
        assert await client.close_code() == aiohttp.WSCloseCode.INTERNAL_ERROR

    assert gone(pid)
    assert "A terminal's socket failed" in caplog.text


async def flooded(relay: Relay) -> tuple[int, int]:
    """Wait until a page that doesn't read blocks a flooding program.

    Returns its process ID and the bytes it could write.
    """
    pid, written = relay.root / "pid", relay.root / "written"
    await eventually(pid.exists, "the program to start")
    await eventually(lambda: written.exists() and written.stat().st_size > 0, "output")
    last, since = "", time.monotonic()
    deadline = since + WAIT_SECONDS
    while time.monotonic() - since < 0.5:
        assert time.monotonic() < deadline, "the program never blocked"
        await asyncio.sleep(0.02)
        if (now := written.read_text()) != last:
            last, since = now, time.monotonic()
    return int(pid.read_text()), int(last)


@needs_terminal
@in_loop
async def test_a_flood_blocks_the_program_but_not_input_or_closing(
    relay: Relay,
) -> None:
    """The dashboard buffers little for a page that doesn't read."""
    relay.program = FLOOD

    async with relay.attach() as client:
        pid, written = await flooded(relay)
        server = relay.server._runner.server
        assert server is not None
        held = [
            protocol.transport.get_write_buffer_size()
            for protocol in server.connections
            if protocol.transport is not None
        ]
        # The kernel's socket buffers hold most of it.
        assert written < 32 * 1024 * 1024
        assert max(held) < 512 * 1024

        assert relay.control(client, controlling=True) is True
        await client.ws.send_bytes(b"typed")
        typed = relay.root / "input"
        await eventually(
            lambda: typed.exists() and typed.read_bytes() == b"typed", "the input"
        )
        client.vanish()
        await eventually(lambda: gone(pid), "the program to end", 1.0)


@needs_terminal
@pytest.mark.parametrize("program", [FLOOD, IGNORE], ids=["flood", "ignores hangup"])
@in_loop
async def test_server_close_leaves_no_program(
    relay: Relay, caplog: pytest.LogCaptureFixture, program: str
) -> None:
    """Shutdown stays in its time, whatever the page and the program do."""
    relay.program = program

    async with relay.attach() as client:
        if program is FLOOD:
            pid, _written = await flooded(relay)
        else:
            pid = (await client.report("ready"))[0]
        started = time.monotonic()
        # Blocks this loop too, so the page answers nothing.
        relay.server.close(1.0)
        assert time.monotonic() - started < 1.0

    assert gone(pid)
    assert not relay.server._thread.is_alive()
    assert caplog.text == ""


@needs_terminal
@in_loop
async def test_a_shutdown_that_runs_out_of_time_still_ends_the_program(
    relay: Relay,
) -> None:
    """Cancelling the relay kills the program instead of leaving it."""
    relay.program = IGNORE

    async with relay.attach() as client:
        pid = (await client.report("ready"))[0]
        relay.server.close(0.05)

    assert gone(pid)
    assert not relay.server._thread.is_alive()


def test_shows_and_types_into_a_real_session(
    tmp_path: Path, host: "TerminalHost"
) -> None:
    """Leaving the page detaches from tmux, and the agent keeps running."""
    from diavlos import SessionStatus  # noqa: PLC0415

    from vauxhall.dashboard.terminal_child import attach_argv  # noqa: PLC0415

    host.agent("echo agent started; exec cat")
    handle = host.create(host.root)
    relay = Relay(
        tmp_path,
        command=lambda _handle: attach_argv(host.registry, handle),
        environment=child_environment(os.environ),
    )

    async def visit() -> None:
        """Watch, type, and leave."""
        async with relay.attach(rows=30, cols=101) as client:
            await client.read_until(b"agent started")
            size = host.tmux("list-clients", "-F", "#{client_height} #{client_width}")
            assert size == "30 101"
            await client.ws.send_bytes(b"viewing\r")
            await client.ws.send_json({"rows": 31, "cols": 102})
            await eventually(
                lambda: host.tmux("list-clients", "-F", "#{client_width}") == "102",
                "the resize",
            )
            assert relay.control(client, controlling=True) is True
            await client.ws.send_bytes(b"typed text\r")
            await client.read_until(b"typed text")
        await eventually(lambda: host.tmux("list-clients") == "", "the detach")

    try:
        asyncio.run(visit())
    finally:
        relay.server.close(1.0)

    assert host.status(handle) is SessionStatus.ACTIVE
    pane = host.pane(handle)
    assert "typed text" in pane
    assert "viewing" not in pane


def test_screen_replaces_a_missing_tmux(
    tmp_path: Path, host: "TerminalHost", monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its session shows its screen each time it is attached, and ends."""
    from vauxhall.dashboard import terminal_sessions  # noqa: PLC0415
    from vauxhall.dashboard.terminal_child import attach_argv  # noqa: PLC0415

    host.without_tmux(monkeypatch)
    monkeypatch.setenv("COLORTERM", "truecolor")
    host.agent('echo "started in ${STY#*.}, color ${COLORTERM-unset}"; exec cat')
    handle = host.create(host.root)
    record = host.record(handle)
    assert record["type"] == "screen"
    name = record["data"]["session_name"]
    assert name.startswith("vauxhall-claude-")
    relay = Relay(
        tmp_path,
        command=lambda _handle: attach_argv(host.registry, handle),
        environment=child_environment(os.environ),
    )

    async def visit() -> None:
        """Watch, leave, and come back in a terminal shorter than screen's 24 rows."""
        for rows in (18, 30):
            async with relay.attach(rows=rows, cols=101) as client:
                await client.read_until(f"started in {name}, color unset".encode())
                assert relay.control(client, controlling=True) is True
                await client.ws.send_bytes(b"typed text\r")
                await client.read_until(b"typed text")

    try:
        asyncio.run(visit())
    finally:
        relay.server.close(1.0)

    terminals, releasable = asyncio.run(terminal_sessions.read_terminals(host.registry))
    assert ([terminal.handle for terminal in terminals], releasable) == ([handle], [])
    asyncio.run(terminal_sessions.end(host.registry, handle))
    assert host.handles() == []

# SPDX-FileCopyrightText: 2026 Yiannis Papadopoulos <2738325+ipapadop@users.noreply.github.com>
# SPDX-License-Identifier: MIT

"""The Terminal tab in the browser engine that the dashboard uses.

The frontend suite has no style engine, content security policy, or key
handling, so this test shows the served page in QtWebEngine.
"""

import json
import os
import subprocess
import sys
from typing import Any

import pytest

# Both scripts run in the page: they show the real tab, then say READY for the
# keys and define report(), which logs the result.
SETUP = r"""
(async () => {
    const violations = [];
    document.addEventListener('securitypolicyviolation', (event) => {
        violations.push(`${event.violatedDirective} ${event.sourceFile}`);
    });
    const { createTerminalTab } = await import(`${location.origin}/js/terminal.js`);
    const { openDialog } = await import(`${location.origin}/js/dialog.js`);
    const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
    const dialog = document.getElementById('history-modal');
"""
END = """
    console.log('READY');
})().catch((error) => console.log('FAILED', error.stack));
"""

# A fake bridge and socket.
FAKE_SOCKET = r"""
    let socket;
    const sent = [];
    class FakeSocket {
        readyState = 1;
        constructor() { socket = this; setTimeout(() => this.onopen()); }
        send(data) { if (typeof data !== 'string') sent.push(...data); }
        close() {}
    }
    const encoder = new TextEncoder();
    const print = (text) => socket.onmessage({ data: encoder.encode(text).buffer });
    const tab = createTerminalTab({
        ipc: {
            open_terminal: async () =>
                JSON.stringify({ ok: true, token: 't', nonce: NONCE }),
            control_terminal: async () => '{"ok": true}',
        },
        WebSocketClass: FakeSocket,
        describe: () => 'an agent',
        announce() {},
    });

    openDialog(dialog);
    tab.show('h1');
    while (!socket) await wait(20);
    print('\x1b[31mpalette\x1b[0m \x1b[38;2;10;200;250mdirect\x1b[0m\r\n');
    document.getElementById('terminal-take-control').click();
    await wait(100);
    // Positions, attributes, colors, modes, settings, sizes, and the clipboard.
    print('\x1b[6n\x1b[?6n\x1b[c\x1b[>c\x1b[=c\x1b[>q\x1b[18t\x1b[?1$p\x1b[4$p'
        + '\x1bP$qm\x1b\\\x1b]4;1;?\x07\x1b]10;?\x07'
        + '\x1b]11;?\x07\x1b]12;?\x07\x1b]52;c;?\x07');
    await wait(300);

    const probe = document.body.appendChild(document.createElement('i'));
    probe.style.color = 'var(--error-color)';
    window.report = () => console.log('REPORT', JSON.stringify({
        colors: Object.fromEntries([...document.querySelectorAll('.xterm-rows span')]
            .filter((span) => span.textContent.trim())
            .map((span) => [span.textContent.trim(), getComputedStyle(span).color])),
        red: getComputedStyle(probe).color,
        open: dialog.open,
        sent,
        violations,
    }));
"""

# The page's own WebSocket, and a bridge that asks the Python side.
REAL_SOCKET = r"""
    const waiting = [];
    window.answer = (result) => waiting.shift()(result);
    const ask = (method) => (argument) => new Promise((resolve) => {
        waiting.push(resolve);
        console.log('ASK', JSON.stringify([method, argument]));
    });
    const said = [];
    const tab = createTerminalTab({
        ipc: {
            open_terminal: ask('open_terminal'),
            control_terminal: ask('control_terminal'),
        },
        describe: () => 'Claude Code, launched in /work',
        announce: (text) => said.push(text),
    });
    const output = async (text) => {
        const rows = () => document.querySelector('.xterm-rows')?.textContent ?? '';
        while (!rows().includes(text)) await wait(20);
        return true;
    };

    openDialog(dialog);
    tab.show('h1');
    const ready = await output('ready');
    const identity = document.getElementById('terminal-identity');
    const named = identity.checkVisibility() && identity.textContent;
    document.getElementById('terminal-take-control').click();
    while (!said.at(-1).startsWith('Controlling')) await wait(20);
    window.report = async () => console.log('REPORT', JSON.stringify({
        ready,
        named,
        echoed: await output('got:HI'),
        violations,
    }));
"""

# Takes the terminal as terminal_child does. The terminal itself echoes what is
# typed, so the program answers in capitals.
PROGRAM = """
import fcntl, sys, termios
fcntl.ioctl(0, termios.TIOCSCTTY, 0)
print("ready", flush=True)
for line in sys.stdin:
    print("got:" + line.strip().upper(), flush=True)
"""

CHILD = """
import json
import os
import sys

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtTest import QTest
from PySide6.QtWebEngineCore import QWebEnginePage
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import QApplication

from vauxhall.dashboard.app import UI_DIR
from vauxhall.dashboard.terminal_socket import TerminalSocket
from vauxhall.dashboard.terminals import child_environment
from vauxhall.dashboard.ui_server import UIServer

script, program, *keys = sys.argv[1:]

class Page(QWebEnginePage):
    def javaScriptConsoleMessage(self, level, message, line, source):
        print(message, file=sys.stderr, flush=True)
        kind, _, text = message.partition(" ")
        if kind == "READY":
            QTimer.singleShot(0, press_keys)
        elif kind == "ASK":
            QTimer.singleShot(0, lambda: answer(*json.loads(text)))
        elif kind == "REPORT":
            print(text, flush=True)
            # After this callback, inside which Qt can't destroy the page.
            QTimer.singleShot(0, app.quit)
        elif kind == "FAILED":
            app.exit(1)

def press_keys():
    for key in keys:
        QTest.keyClick(view.focusProxy(), Qt.Key["Key_" + key])
        QTest.qWait(100)
    page.runJavaScript("report()")

def answer(method, argument):
    if method == "open_terminal":
        token = terminal.issue(argument)
        result = {"ok": True, "token": token, "nonce": server.style_nonce}
    else:
        asked = json.loads(argument)
        result = {
            "ok": terminal.set_control(
                asked["handle"], asked["token"], controlling=asked["controlling"]
            )
        }
    page.runJavaScript(f"answer({json.dumps(json.dumps(result))})")

app = QApplication([])
terminal = TerminalSocket(
    lambda _handle: [sys.executable, "-c", program], child_environment(os.environ)
)
server = UIServer(UI_DIR, 0, terminal)
view = QWebEngineView()
page = Page(view)
view.setPage(page)
script = script.replace("NONCE", json.dumps(server.style_nonce))
page.loadFinished.connect(lambda _: page.runJavaScript(script))
view.resize(1000, 800)
view.show()
view.activateWindow()
view.load(QUrl(server.url))
QTimer.singleShot(30000, lambda: app.exit(2))
status = app.exec()
server.close(1)
sys.exit(status)
"""


pytestmark = [
    pytest.mark.packaged,
    pytest.mark.skipif(sys.platform != "linux", reason="terminals need Linux"),
]


def _run(script: str, *keys: str) -> dict[str, Any]:
    """Show the page, run a script in it, and press keys.

    Args:
        script: The part between ``SETUP`` and ``END``.
        *keys: The keys, as Qt names them.

    Returns:
        What the script reports.
    """
    result = subprocess.run(
        [sys.executable, "-c", CHILD, SETUP + script + END, PROGRAM, *keys],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
        env={
            **os.environ,
            "QT_QPA_PLATFORM": "offscreen",
            # Without it, Chromium's GPU thread often crashed offscreen.
            "QT_QUICK_BACKEND": "software",
            "QTWEBENGINE_CHROMIUM_FLAGS": "--disable-gpu --no-sandbox",
        },
    )

    assert result.returncode == 0, result.stderr
    # Also what the page violated before the script listened.
    assert "Content Security Policy" not in result.stderr
    return json.loads(result.stdout.splitlines()[-1])


def test_the_terminal_tab_works_under_the_pages_policy() -> None:
    """Output keeps its colors, queries get no answer, and Escape reaches the agent."""
    report = _run(FAKE_SOCKET, "A", *["Escape"] * 4)

    assert report["violations"] == []
    assert report["colors"] == {
        "palette": report["red"],
        # Outside xterm.js's palette, so set through a style object.
        "direct": "rgb(10, 200, 250)",
    }
    # The keys, and no answer to a query.
    assert bytes(report["sent"]) == b"a" + b"\x1b" * 4
    assert report["open"] is True


def test_the_page_reaches_a_program_through_the_real_socket() -> None:
    """The policy lets the page connect, and output and controlled input pass."""
    assert _run(REAL_SOCKET, "H", "I", "Return") == {
        "ready": True,
        "named": "Claude Code, launched in /work",
        "echoed": True,
        "violations": [],
    }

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

import pytest

# Runs in the page: the real tab with a fake bridge and socket.
PAGE = r"""
(async () => {
    const violations = [];
    document.addEventListener('securitypolicyviolation', (event) => {
        violations.push(`${event.violatedDirective} ${event.sourceFile}`);
    });
    const { createTerminalTab } = await import(`${location.origin}/js/terminal.js`);
    const { openDialog } = await import(`${location.origin}/js/dialog.js`);
    const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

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

    const dialog = document.getElementById('history-modal');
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
    window.report = () => JSON.stringify({
        colors: Object.fromEntries([...document.querySelectorAll('.xterm-rows span')]
            .filter((span) => span.textContent.trim())
            .map((span) => [span.textContent.trim(), getComputedStyle(span).color])),
        red: getComputedStyle(probe).color,
        open: dialog.open,
        sent,
        violations,
    });
    console.log('READY');
})().catch((error) => console.log('FAILED', error.stack));
"""

CHILD = """
import json
import sys

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtTest import QTest
from PySide6.QtWebEngineCore import QWebEnginePage
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import QApplication

from vauxhall.dashboard.app import UI_DIR
from vauxhall.dashboard.ui_server import UIServer

class Page(QWebEnginePage):
    def javaScriptConsoleMessage(self, level, message, line, source):
        print(message, file=sys.stderr, flush=True)
        if message == "READY":
            QTimer.singleShot(0, press_keys)
        elif message.startswith("FAILED"):
            app.exit(1)

def press_keys():
    for key in [Qt.Key.Key_A] + [Qt.Key.Key_Escape] * 4:
        QTest.keyClick(view.focusProxy(), key)
        QTest.qWait(100)
    page.runJavaScript("report()", 0, finish)

def finish(report):
    print(report)
    app.quit()

app = QApplication([])
server = UIServer(UI_DIR, 0)
view = QWebEngineView()
page = Page(view)
view.setPage(page)
script = sys.argv[1].replace("NONCE", json.dumps(server.style_nonce))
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


@pytest.mark.packaged
@pytest.mark.skipif(sys.platform != "linux", reason="terminals need Linux")
def test_the_terminal_tab_works_under_the_pages_policy() -> None:
    """Output keeps its colors, queries get no answer, and Escape reaches the agent."""
    result = subprocess.run(
        [sys.executable, "-c", CHILD, PAGE],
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
    report = json.loads(result.stdout.splitlines()[-1])
    assert report["violations"] == []
    assert report["colors"] == {
        "palette": report["red"],
        # Outside xterm.js's palette, so set through a style object.
        "direct": "rgb(10, 200, 250)",
    }
    # The keys, and no answer to a query.
    assert bytes(report["sent"]) == b"a" + b"\x1b" * 4
    assert report["open"] is True

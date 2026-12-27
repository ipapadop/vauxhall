// SPDX-FileCopyrightText: 2026 Yiannis Papadopoulos <2738325+ipapadop@users.noreply.github.com>
// SPDX-License-Identifier: MIT

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { parseHTML } from 'linkedom';

import { createTerminalTab } from '../../../vauxhall/dashboard/ui/js/terminal.js';

import { TERMINAL_PANEL, TERMINAL_TABS } from './helpers.js';

const VIEWING = 'Viewing: keystrokes are not sent';
const settle = () => new Promise((resolve) => setImmediate(resolve));

/** Stands in for xterm.js, recording what the tab does with it. */
class FakeTerminal {
    constructor(options) {
        this.options = { ...options };
        this.rows = 24;
        this.cols = 80;
        this.handlers = [];
        this.written = [];
        this.disposed = false;
        this.focused = 0;
        const register = (kind) => (id, handler) => this.handlers.push({ kind, id, handler });
        this.parser = {
            registerCsiHandler: register('CSI'),
            registerOscHandler: register('OSC'),
            registerDcsHandler: register('DCS'),
        };
    }

    loadAddon(addon) { addon.terminal = this; }

    open(parent) {
        if (FakeTerminal.openError) throw FakeTerminal.openError;
        this.style = document.createElement('style');
        this.input = document.createElement('textarea');
        parent.append(this.style, this.input);
        this.rowFactory = {};
        this._core = { _renderService: { _renderer: { value: { _rowFactory: this.rowFactory } } } };
    }

    attachCustomKeyEventHandler(handler) { this.onKey = handler; }
    onData(handler) { this.type = handler; }
    onBinary(handler) { this.typeBinary = handler; }
    onResize(handler) { this.resized = handler; }
    write(data) { this.written.push(...data); }
    focus() { this.focused++; }
    dispose() { this.disposed = true; }
}

/** Fits a FakeTerminal to a fixed size. */
class FakeFitAddon {
    fit() {
        this.terminal.rows = 30;
        this.terminal.cols = 100;
    }
}

/**
 * Builds the pane and its terminal tab over fakes. The page is built from each
 * test, because all test files share one global scope.
 * @param {import('node:test').TestContext} t - The test context.
 * @param {object} [options] - Replaced parts.
 * @param {object} [options.ipc] - Replaced bridge methods.
 * @param {() => Promise<object>} [options.loadXterm] - Replaced loader.
 * @returns {object} The tab, the document, and what the fakes recorded.
 */
function setup(t, { ipc = {}, loadXterm } = {}) {
    const { document, window } = parseHTML(`<html><body>${TERMINAL_TABS}
        <div id="modal-filters"></div>
        <div id="modal-timeline-panel"><div id="modal-history-body"></div></div>
        ${TERMINAL_PANEL}</body></html>`);
    globalThis.document = document;
    globalThis.window = window;
    window.location = { host: '127.0.0.1:7777' };
    window.getComputedStyle = () => ({ getPropertyValue: (name) => ` ${document.documentElement.getAttribute('data-theme')}${name}` });
    // linkedom tracks no focus, so the page records it.
    const focused = [];
    for (const element of document.querySelectorAll('button, #modal-history-body')) {
        element.focus = () => {
            focused.push(element.id);
            document.activeElement = element;
        };
    }
    t.after(() => { FakeTerminal.openError = null; });

    const sockets = [];
    const terminals = [];
    const controls = [];
    const opened = [];
    const said = [];
    let returns = 0;
    class FakeSocket {
        constructor(url) {
            this.url = url;
            this.readyState = 0;
            this.sent = [];
            this.closed = false;
            sockets.push(this);
        }

        send(data) { this.sent.push(data); }

        close() {
            this.closed = true;
            this.readyState = 3;
        }

        accept() {
            this.readyState = 1;
            this.onopen();
        }

        output(text) { this.onmessage({ data: new TextEncoder().encode(text).buffer }); }

        drop() {
            this.readyState = 3;
            this.onclose();
        }
    }
    const tab = createTerminalTab({
        ipc: {
            open_terminal: async (handle) => {
                opened.push(handle);
                return JSON.stringify({ ok: true, token: `token-${opened.length}`, nonce: 'page-nonce' });
            },
            control_terminal: async (payload) => {
                controls.push(JSON.parse(payload));
                return '{"ok": true}';
            },
            ...ipc,
        },
        loadXterm: loadXterm ?? (async () => ({
            Terminal: class extends FakeTerminal {
                constructor(options) {
                    super(options);
                    terminals.push(this);
                }
            },
            FitAddon: FakeFitAddon,
        })),
        WebSocketClass: FakeSocket,
        describe: (handle) => `agent of ${handle}`,
        announce: (text) => {
            said.push(text);
            document.getElementById('terminal-status').textContent = text;
        },
        onTimeline: () => { returns++; },
    });
    const byId = (id) => document.getElementById(id);
    return {
        tab, document, window, sockets, terminals, controls, opened, said, focused, byId,
        returns: () => returns,
        status: () => byId('terminal-status').textContent,
        visible: () => [...byId('terminal-controls').querySelectorAll('button')].filter((button) => !button.hidden).map((button) => button.textContent),
        setVisibility(state) {
            Object.defineProperty(document, 'visibilityState', { value: state, configurable: true });
            document.dispatchEvent(new window.Event('visibilitychange'));
        },
    };
}

/**
 * Shows a terminal and lets its first output arrive.
 * @param {object} page - What `setup` returned.
 * @param {string} [handle] - The terminal's handle.
 */
async function connect(page, handle = 'h1') {
    page.tab.show(handle);
    await settle();
    page.sockets.at(-1).accept();
    page.sockets.at(-1).output('hello');
}

/**
 * Shows a terminal and takes control of it.
 * @param {object} page - What `setup` returned.
 */
async function takeControl(page) {
    await connect(page);
    page.byId('terminal-take-control').click();
    await settle();
}

/**
 * Presses a key on a tab.
 * @param {object} page - What `setup` returned.
 * @param {string} id - The tab's element ID.
 * @param {string} key - The key.
 */
function press(page, id, key) {
    const event = new page.window.Event('keydown', { bubbles: true, cancelable: true });
    event.key = key;
    page.byId(id).dispatchEvent(event);
}

test('without a terminal the tabs are hidden and the timeline shows', (t) => {
    const page = setup(t);

    page.tab.retarget(null);

    assert.equal(page.byId('modal-tabs').hidden, true);
    assert.equal(page.byId('modal-terminal-panel').hidden, true);
    assert.equal(page.byId('modal-timeline-panel').hidden, false);
    assert.equal(page.byId('modal-filters').hidden, false);
    assert.equal(page.tab.handle, null);
});

test('a terminal shows the tabs, on the timeline until its tab is chosen', async (t) => {
    const page = setup(t);

    page.tab.retarget('h1');
    await settle();

    assert.equal(page.byId('modal-tabs').hidden, false);
    assert.equal(page.byId('modal-timeline-tab').getAttribute('aria-selected'), 'true');
    assert.equal(page.byId('modal-terminal-tab').getAttribute('aria-selected'), 'false');
    assert.deepEqual(page.opened, []);

    page.byId('modal-terminal-tab').click();
    await settle();

    assert.equal(page.tab.handle, 'h1');
    assert.deepEqual(page.opened, ['h1']);
    assert.equal(page.byId('modal-terminal-tab').getAttribute('aria-selected'), 'true');
    assert.equal(page.byId('modal-timeline-tab').getAttribute('tabindex'), '-1');
    assert.equal(page.byId('modal-terminal-tab').getAttribute('tabindex'), '0');
    assert.equal(page.byId('modal-timeline-panel').hidden, true);
    assert.equal(page.byId('modal-filters').hidden, true);
});

test('the agent is named before control can be taken, and stays named after it exits', async (t) => {
    const page = setup(t);
    page.tab.retarget('h1');

    page.byId('modal-terminal-tab').click();
    assert.equal(page.byId('terminal-identity').textContent, 'agent of h1');
    assert.equal(page.byId('terminal-take-control').disabled, true);
    page.tab.retarget(null);
    assert.equal(page.byId('terminal-identity').textContent, 'agent of h1');

    page.tab.show('h2');
    assert.equal(page.byId('terminal-identity').textContent, 'agent of h2');
});

test('arrow keys, Home, and End move between the tabs', (t) => {
    const page = setup(t);
    page.tab.retarget('h1');
    const steps = [
        ['modal-timeline-tab', 'ArrowRight', 'h1'],
        ['modal-terminal-tab', 'ArrowRight', null],
        ['modal-timeline-tab', 'ArrowLeft', 'h1'],
        ['modal-terminal-tab', 'ArrowLeft', null],
        ['modal-timeline-tab', 'End', 'h1'],
        ['modal-terminal-tab', 'Home', null],
        ['modal-timeline-tab', 'x', null],
    ];

    for (const [id, key, handle] of steps) {
        press(page, id, key);
        assert.equal(page.tab.handle, handle, `${key} on ${id}`);
    }

    assert.equal(page.focused.at(-1), 'modal-timeline-tab');
    assert.equal(page.focused.length, 6);
});

test('the token is the first message and never in the URL', async (t) => {
    const page = setup(t);

    page.tab.show('h1');
    await settle();
    const [socket] = page.sockets;
    assert.equal(socket.url, 'ws://127.0.0.1:7777/terminal');
    assert.equal(socket.binaryType, 'arraybuffer');
    assert.deepEqual(socket.sent, []);
    socket.accept();

    assert.deepEqual(socket.sent.map((text) => JSON.parse(text)), [{ token: 'token-1', rows: 30, cols: 100 }]);
});

test('later sizes are sent once the socket is open', async (t) => {
    const page = setup(t);
    page.tab.show('h1');
    await settle();
    const [socket] = page.sockets;

    page.terminals[0].resized({ rows: 1, cols: 2 });
    socket.accept();
    page.terminals[0].resized({ rows: 10, cols: 20 });

    assert.deepEqual(socket.sent.slice(1).map((text) => JSON.parse(text)), [{ rows: 10, cols: 20 }]);
});

test('the terminal is fitted when its space changes, until it is closed', async (t) => {
    const observers = [];
    const original = globalThis.ResizeObserver;
    t.after(() => { globalThis.ResizeObserver = original; });
    globalThis.ResizeObserver = class {
        constructor(callback) {
            this.callback = callback;
            observers.push(this);
        }

        observe(element) { this.element = element; }
        disconnect() { this.element = null; }
    };
    const page = setup(t);
    await connect(page);
    page.terminals[0].rows = 1;

    assert.equal(observers[0].element.id, 'terminal-screen');
    observers[0].callback();
    assert.equal(page.terminals[0].rows, 30);

    page.tab.hide();
    assert.equal(observers[0].element, null);
});

test('a terminal opens view-only, and can be controlled after its first output', async (t) => {
    const page = setup(t);
    page.tab.show('h1');
    await settle();
    const take = page.byId('terminal-take-control');

    assert.equal(page.status(), VIEWING);
    assert.deepEqual(page.visible(), ['Take control']);
    assert.equal(take.disabled, true);
    assert.equal(page.terminals[0].options.disableStdin, true);
    page.sockets[0].accept();
    assert.equal(take.disabled, true);

    page.sockets[0].output('hi');

    assert.equal(take.disabled, false);
    assert.equal(new TextDecoder().decode(new Uint8Array(page.terminals[0].written)), 'hi');
});

test('nothing typed is sent while viewing', async (t) => {
    const page = setup(t);
    await connect(page);

    page.terminals[0].type('x');
    page.terminals[0].typeBinary('x');

    assert.equal(page.sockets[0].sent.length, 1);
});

test('taking control sends keystrokes and focuses the terminal', async (t) => {
    const page = setup(t);
    await takeControl(page);

    assert.deepEqual(page.controls, [{ handle: 'h1', token: 'token-1', controlling: true }]);
    assert.deepEqual(page.visible(), ['Release control', 'Release keyboard']);
    assert.equal(page.said.at(-1), 'Controlling: keystrokes go to the agent. Ctrl+Shift+F6 leaves the terminal.');
    assert.equal(page.terminals[0].options.disableStdin, false);
    assert.equal(page.terminals[0].focused, 1);

    page.terminals[0].type('é');
    page.terminals[0].typeBinary('\xff');
    assert.deepEqual(page.sockets[0].sent.slice(1).map((data) => [...data]), [[0xc3, 0xa9], [0xff]]);
});

test('releasing control stops input before the backend answers', async (t) => {
    const page = setup(t);
    await takeControl(page);

    page.byId('terminal-release-control').click();
    page.terminals[0].type('x');

    assert.equal(page.sockets[0].sent.length, 1);
    assert.equal(page.status(), VIEWING);
    assert.deepEqual(page.visible(), ['Take control']);
    assert.equal(page.focused.at(-1), 'terminal-take-control');
    await settle();
    assert.equal(page.controls.at(-1).controlling, false);
    assert.equal(page.sockets[0].closed, false);
});

for (const [name, control_terminal] of [
    ['is refused', async () => '{"ok": false}'],
    ['fails', async () => { throw new Error('bridge gone'); }],
]) {
    test(`a control call that ${name} leaves the terminal view-only`, async (t) => {
        const errors = t.mock.method(console, 'error', () => {});
        const page = setup(t, { ipc: { control_terminal } });
        await takeControl(page);

        page.terminals[0].type('x');

        assert.equal(page.status(), `Could not take control. ${VIEWING}`);
        assert.deepEqual(page.visible(), ['Take control']);
        assert.equal(page.terminals[0].options.disableStdin, true);
        assert.equal(page.sockets[0].sent.length, 1);
        assert.equal(errors.mock.callCount(), name === 'fails' ? 2 : 0);
    });
}

test('a control call that fails is followed by a release, whose result is ignored', async (t) => {
    t.mock.method(console, 'error', () => {});
    const calls = [];
    const page = setup(t, {
        ipc: {
            control_terminal: async (payload) => {
                calls.push(JSON.parse(payload));
                throw new Error('bridge gone');
            },
        },
    });
    await takeControl(page);

    // The backend may have granted control before the answer was lost.
    assert.deepEqual(calls, [
        { handle: 'h1', token: 'token-1', controlling: true },
        { handle: 'h1', token: 'token-1', controlling: false },
    ]);
    assert.equal(page.status(), `Could not take control. ${VIEWING}`);
});

test('a repeated refusal clears the status first, so it is announced again', async (t) => {
    const page = setup(t, { ipc: { control_terminal: async () => '{"ok": false}' } });
    await takeControl(page);

    page.byId('terminal-take-control').click();
    await settle();

    const refusal = `Could not take control. ${VIEWING}`;
    assert.deepEqual(page.said.slice(-3), [refusal, '', refusal]);
});

test('a second click while control is asked for asks once', async (t) => {
    const page = setup(t);
    await connect(page);

    page.byId('terminal-take-control').click();
    page.byId('terminal-take-control').click();
    await settle();

    assert.equal(page.controls.length, 1);
});

test('a late answer to a control call does not change the next attachment', async (t) => {
    const answers = [];
    const page = setup(t, { ipc: { control_terminal: () => new Promise((resolve) => answers.push(resolve)) } });
    await connect(page);
    page.byId('terminal-take-control').click();
    page.tab.show('h2');
    await settle();
    page.sockets[1].accept();
    page.sockets[1].output('second');

    answers[0]('{"ok": true}');
    await settle();
    page.terminals[1].type('x');

    assert.equal(page.status(), VIEWING);
    assert.equal(page.terminals[1].options.disableStdin, true);
    assert.equal(page.sockets[1].sent.length, 1);
});

test('control granted after the agent exited is ignored', async (t) => {
    let answer;
    const page = setup(t, { ipc: { control_terminal: () => new Promise((resolve) => { answer = resolve; }) } });
    await connect(page);
    page.byId('terminal-take-control').click();
    page.sockets[0].onmessage({ data: '{"exited": true}' });

    answer('{"ok": true}');
    await settle();

    assert.equal(page.status(), 'The terminal has closed');
    assert.deepEqual(page.visible(), ['Reconnect']);
});

test('while viewing, keys keep their meaning in the page', async (t) => {
    const page = setup(t);
    await connect(page);

    for (const key of ['Escape', 'Tab', 'a']) assert.equal(page.terminals[0].onKey({ type: 'keydown', key }), false, key);
});

test('while controlling, only Ctrl+Shift+F6 leaves the terminal', async (t) => {
    const page = setup(t);
    await takeControl(page);
    const [terminal] = page.terminals;
    let prevented = 0;
    const chord = { key: 'F6', ctrlKey: true, shiftKey: true, preventDefault: () => { prevented++; } };

    for (const key of ['Escape', 'Tab', 'F6']) assert.equal(terminal.onKey({ type: 'keydown', key }), true, key);
    assert.equal(terminal.onKey({ ...chord, type: 'keydown' }), false);
    assert.equal(terminal.onKey({ ...chord, type: 'keyup' }), false);

    assert.equal(prevented, 1);
    assert.equal(page.focused.at(-1), 'terminal-release-control');
    // Leaving the terminal keeps control of it.
    assert.deepEqual(page.visible(), ['Release control', 'Release keyboard']);
});

test('Release keyboard moves focus to the toolbar', async (t) => {
    const page = setup(t);
    await takeControl(page);

    page.byId('terminal-release-keyboard').click();

    assert.equal(page.focused.at(-1), 'terminal-release-control');
    assert.equal(page.controls.length, 1);
});

for (const [name, leave] of [
    ['choosing the timeline', (page) => page.byId('modal-timeline-tab').click()],
    ['closing the pane', (page) => page.tab.hide()],
    ['hiding the window', (page) => page.setVisibility('hidden')],
    ['unloading the page', (page) => page.window.dispatchEvent(new page.window.Event('pagehide'))],
    ['losing the terminal', (page) => page.tab.retarget(null)],
]) {
    test(`${name} closes the socket and the terminal`, async (t) => {
        // The last output of an agent that exited stays on show.
        const kept = name === 'losing the terminal';
        const page = setup(t);
        await takeControl(page);

        leave(page);

        assert.equal(page.sockets[0].closed, true);
        assert.equal(page.terminals[0].disposed, !kept);
        assert.equal(page.byId('terminal-screen').children.length > 0, kept);
    });

    test(`${name} before xterm.js has loaded opens no socket`, async (t) => {
        let loaded;
        const page = setup(t, { loadXterm: () => new Promise((resolve) => { loaded = resolve; }) });
        page.tab.show('h1');

        leave(page);
        loaded({ Terminal: FakeTerminal, FitAddon: FakeFitAddon });
        await settle();

        assert.deepEqual(page.opened, []);
        assert.equal(page.sockets.length, 0);
    });

    test(`${name} before the token arrives opens no socket`, async (t) => {
        let answer;
        const page = setup(t, { ipc: { open_terminal: () => new Promise((resolve) => { answer = resolve; }) } });
        page.tab.show('h1');
        await settle();

        leave(page);
        answer('{"ok": true, "token": "late", "nonce": "n"}');
        await settle();

        assert.equal(page.sockets.length, 0);
        assert.equal(page.terminals.length, 0);
    });
}

test('becoming visible again attaches anew, view-only', async (t) => {
    const page = setup(t);
    await takeControl(page);

    page.setVisibility('hidden');
    page.setVisibility('visible');
    await settle();

    assert.equal(page.sockets.length, 2);
    page.sockets[1].accept();
    assert.equal(JSON.parse(page.sockets[1].sent[0]).token, 'token-2');
    assert.equal(page.status(), VIEWING);
    assert.equal(page.terminals[1].options.disableStdin, true);
});

test('becoming visible opens nothing on the timeline', async (t) => {
    const page = setup(t);
    page.tab.retarget('h1');

    page.setVisibility('hidden');
    page.setVisibility('visible');
    await settle();

    assert.deepEqual(page.opened, []);
});

test('a terminal shown in a hidden window attaches once it is visible', async (t) => {
    const page = setup(t);
    page.setVisibility('hidden');

    page.tab.show('h1');
    await settle();
    assert.deepEqual(page.opened, []);

    page.setVisibility('visible');
    await settle();
    assert.equal(page.sockets.length, 1);
});

test('the same terminal keeps its socket, and another replaces it', async (t) => {
    const page = setup(t);
    await takeControl(page);

    page.tab.retarget('h1');
    page.tab.show('h1');
    assert.equal(page.sockets[0].closed, false);
    assert.match(page.status(), /^Controlling/);

    page.tab.show('h2');
    await settle();
    assert.equal(page.sockets[0].closed, true);
    assert.deepEqual(page.opened, ['h1', 'h2']);
    assert.equal(page.tab.handle, 'h2');
    assert.equal(page.status(), VIEWING);
});

/** Ends the terminal's attachment, as the backend reports it. */
const closeTerminal = (page) => page.sockets.at(-1).onmessage({ data: '{"exited": true}' });

test('a terminal that closes while its agent runs can be reconnected', async (t) => {
    const page = setup(t);
    await takeControl(page);

    // The attachment also ends when the user presses tmux's detach key.
    closeTerminal(page);
    page.sockets[0].onclose();
    page.tab.retarget('h1');

    assert.equal(page.said.at(-1), 'The terminal has closed');
    assert.deepEqual(page.visible(), ['Reconnect']);
    assert.equal(page.terminals[0].options.disableStdin, true);

    page.byId('terminal-reconnect').click();
    await settle();
    assert.equal(page.sockets.length, 2);
    assert.equal(page.status(), VIEWING);
});

for (const [name, lose] of [
    ['after the terminal closed', (page) => {
        closeTerminal(page);
        page.byId('terminal-reconnect').focus();
        page.tab.retarget(null);
        assert.equal(page.focused.at(-1), 'modal-terminal-tab');
    }],
    ['before the terminal closed', (page) => {
        page.tab.retarget(null);
        closeTerminal(page);
    }],
    ['after the connection failed', (page) => {
        page.sockets[0].drop();
        page.tab.retarget(null);
    }],
    ['because the card has another terminal', (page) => page.tab.retarget('h2')],
    ['while the window is hidden', (page) => {
        page.setVisibility('hidden');
        page.tab.retarget(null);
    }],
]) {
    test(`a terminal that leaves the list ${name} says that the agent exited, until the user leaves the tab`, async (t) => {
        const page = setup(t);
        await takeControl(page);

        lose(page);
        const said = page.said.length;
        page.tab.retarget(null);
        page.setVisibility('hidden');
        page.setVisibility('visible');
        page.tab.retarget('h2');
        await settle();

        assert.equal(page.status(), 'The agent has exited');
        assert.equal(page.said.length, said);
        assert.deepEqual(page.visible(), []);
        assert.equal(page.sockets.length, 1);
        assert.equal(page.sockets[0].closed || page.sockets[0].readyState === 3, true);
        assert.equal(page.tab.handle, 'h1');
        assert.equal(page.byId('modal-tabs').hidden, false);

        page.byId('modal-timeline-tab').click();
        assert.equal(page.tab.handle, null);
        assert.equal(page.returns(), 1);
        page.byId('modal-terminal-tab').click();
        assert.equal(page.tab.handle, 'h2');
    });
}

test('leaving an exited terminal hides the tabs, and focus stays in the pane', async (t) => {
    const page = setup(t);
    await takeControl(page);
    page.tab.retarget(null);
    page.document.activeElement = page.terminals[0].input;

    page.byId('modal-timeline-tab').click();

    assert.equal(page.byId('modal-tabs').hidden, true);
    assert.equal(page.focused.at(-1), 'modal-history-body');
});

test('an unexpected close offers to reconnect, view-only', async (t) => {
    const page = setup(t);
    await takeControl(page);

    page.sockets[0].drop();

    assert.equal(page.said.at(-1), 'Terminal disconnected');
    assert.deepEqual(page.visible(), ['Reconnect']);
    page.byId('terminal-reconnect').focus();
    page.byId('terminal-reconnect').click();
    await settle();

    assert.equal(page.sockets.length, 2);
    assert.equal(page.terminals[0].disposed, true);
    assert.equal(page.status(), VIEWING);
    assert.deepEqual(page.visible(), ['Take control']);
    assert.equal(page.focused.at(-1), 'modal-terminal-tab');
});

test('a socket that was left reports nothing', async (t) => {
    const page = setup(t);
    await connect(page);
    page.tab.show('h2');
    await settle();

    page.sockets[0].onclose?.();
    page.sockets[0].onmessage?.({ data: '{"exited": true}' });

    assert.equal(page.status(), VIEWING);
});

test('text that is not the exit message is ignored', async (t) => {
    const page = setup(t);
    await connect(page);

    page.sockets[0].onmessage({ data: '{"exited": false}' });

    assert.equal(page.status(), VIEWING);
});

test('a refused terminal shows the reason and can be tried again', async (t) => {
    const page = setup(t, { ipc: { open_terminal: async () => '{"ok": false, "error": "No such terminal"}' } });

    page.tab.show('h1');
    await settle();

    assert.equal(page.status(), 'No such terminal');
    assert.deepEqual(page.visible(), ['Reconnect']);
    assert.equal(page.sockets.length, 0);
});

test('a failure to load or draw the terminal is logged and shown', async (t) => {
    const errors = t.mock.method(console, 'error', () => {});
    const page = setup(t, { loadXterm: async () => { throw new Error('no module'); } });
    page.tab.show('h1');
    await settle();
    assert.equal(page.status(), 'Terminal disconnected');

    const drawing = setup(t);
    const { createElement } = drawing.document;
    FakeTerminal.openError = new Error('no canvas');
    drawing.tab.show('h1');
    await settle();

    assert.equal(drawing.status(), 'Terminal disconnected');
    assert.equal(drawing.sockets.length, 0);
    assert.equal(drawing.document.createElement, createElement);
    assert.equal(errors.mock.callCount(), 2);
});

test('only styles that xterm.js adds while opening get the nonce', async (t) => {
    const page = setup(t);
    const { createElement } = page.document;
    await connect(page);

    assert.equal(page.terminals[0].style.nonce, 'page-nonce');
    assert.ok(!page.terminals[0].input.nonce);
    assert.equal(page.document.createElement, createElement);
});

test('colors outside the palette avoid the style attribute that the policy blocks', async (t) => {
    const page = setup(t);
    await connect(page);
    const span = { style: { cssText: '' }, setAttribute: () => assert.fail('blocked by the policy') };

    page.terminals[0].rowFactory._addStyle(span, 'color:#ff0000;');
    page.terminals[0].rowFactory._addStyle(span, 'background-color:#00ff00;');

    assert.equal(span.style.cssText, 'color:#ff0000;background-color:#00ff00;');
});

test('the terminal answers no query and opens no link', async (t) => {
    const page = setup(t);
    await connect(page);
    const [terminal] = page.terminals;
    const ids = (kind) => terminal.handlers.filter((entry) => entry.kind === kind).map((entry) => entry.id);

    assert.deepEqual(ids('CSI'), [
        { final: 'n' }, { prefix: '?', final: 'n' }, { final: 'c' }, { prefix: '>', final: 'c' }, { prefix: '=', final: 'c' },
        { intermediates: '$', final: 'p' }, { prefix: '?', intermediates: '$', final: 'p' }, { final: 't' }, { prefix: '>', final: 'q' },
    ]);
    assert.deepEqual(ids('OSC'), [4, 10, 11, 12, 52]);
    assert.deepEqual(ids('DCS'), [{ intermediates: '$', final: 'q' }]);
    assert.ok(terminal.handlers.every(({ handler }) => handler() === true));
    assert.equal(terminal.options.linkHandler.activate(), undefined);
});

test('the terminal takes its colors from the theme, also when it changes', async (t) => {
    const page = setup(t);
    page.document.documentElement.setAttribute('data-theme', 'dark');
    page.tab.updateTheme();
    await connect(page);
    assert.equal(page.terminals[0].options.theme.background, 'dark--log-bg');

    page.document.documentElement.setAttribute('data-theme', 'light');
    page.tab.updateTheme();

    assert.equal(page.terminals[0].options.theme.background, 'light--log-bg');
    assert.equal(page.terminals[0].options.theme.foreground, 'light--text-color');
});

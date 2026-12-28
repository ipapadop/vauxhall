// SPDX-FileCopyrightText: 2026 Yiannis Papadopoulos <2738325+ipapadop@users.noreply.github.com>
// SPDX-License-Identifier: MIT

/**
 * @file helpers.js
 * @description Shared setup for the frontend tests that boot the whole dashboard.
 */

import { parseHTML } from 'linkedom';

import { agentKey, agents, clearAgents } from '../../../vauxhall/dashboard/ui/js/state.js';
// xterm.js reads the browser's globals while it loads, and a test's window is
// too small for that. Loaded here, before any test has one, it stays loaded.
import '../../../vauxhall/dashboard/ui/vendor/xterm.js';

/** The activity pane's tabs, as in index.html. */
export const TERMINAL_TABS = `
    <div id="modal-tabs" role="tablist" hidden>
        <button type="button" role="tab" id="modal-timeline-tab">Timeline</button>
        <button type="button" role="tab" id="modal-terminal-tab">Terminal</button>
    </div>
`;

/** The activity pane's terminal, as in index.html. */
export const TERMINAL_PANEL = `
    <div id="modal-terminal-panel" role="tabpanel" hidden>
        <p id="terminal-identity"></p>
        <div id="terminal-controls">
            <span id="terminal-status" role="status"></span>
            <button type="button" id="terminal-take-control">Take control</button>
            <button type="button" id="terminal-release-control" hidden>Release control</button>
            <button type="button" id="terminal-release-keyboard" hidden>Release keyboard</button>
            <button type="button" id="terminal-reconnect" hidden>Reconnect</button>
        </div>
        <div id="terminal-screen"></div>
    </div>
`;

export const PAGE = `
    <html><body>
        <div id="js-status"></div>
        <button id="clear-btn"></button>
        <button id="clear-stale-btn"></button>
        <input id="search-input" value="">
        <select id="sort-select">
            <option value="recent" selected>Recent</option>
            <option value="name">Name</option>
            <option value="status">Status</option>
            <option value="tokens">Tokens</option>
        </select>
        <input type="checkbox" id="attention-first-toggle">
        <input type="checkbox" id="notify-toggle">
        <div id="fleet-summary"></div>
        <div id="agent-grid"></div>
        <dialog id="history-modal">
            <button type="button" class="close-btn"></button>
            <div id="modal-agent-name"></div>
            <span id="modal-agent-meta"></span>
            <button type="button" id="modal-copy-path"></button>
            <span id="modal-copy-status"></span>
            ${TERMINAL_TABS}
            <div id="modal-filters">
                <input id="modal-search" value="">
                <select id="modal-state-filter"><option value="ALL" selected>All</option></select>
            </div>
            <div id="modal-timeline-panel"><div id="modal-history-body"></div></div>
            ${TERMINAL_PANEL}
        </dialog>
        <dialog id="card-menu-modal">
            <button type="button" id="card-menu-close"></button>
            <button type="button" id="card-menu-hide">Hide until next event</button>
            <button type="button" id="card-menu-denylist">Add agent to denylist</button>
            <button type="button" id="card-menu-end" hidden>End agent…</button>
        </dialog>
        <button id="install-hooks-btn"></button>
        <button id="new-agent-btn"></button>
        <dialog id="install-dialog">
            <code id="install-path"></code>
            <fieldset id="install-agents"><legend>Agents</legend></fieldset>
            <p id="install-error"></p>
            <pre id="install-log"></pre>
            <p id="install-outcome"></p>
            <button type="button" id="install-run"></button>
            <button type="button" id="install-another"></button>
            <button type="button" id="install-close"></button>
        </dialog>
        <dialog id="launch-dialog">
            <div id="launch-choices">
                <code id="launch-path"></code>
                <fieldset id="launch-agents"><legend>Agent</legend></fieldset>
            </div>
            <p id="launch-error"></p>
            <p id="launch-outcome"></p>
            <button type="button" id="launch-cancel"></button>
            <button type="button" id="launch-run"></button>
        </dialog>
        <dialog id="end-dialog">
            <p id="end-message"></p>
            <p id="end-error"></p>
            <p id="end-outcome"></p>
            <button type="button" id="end-cancel"></button>
            <button type="button" id="end-run"></button>
        </dialog>
    </body></html>
`;

/**
 * Starts the dashboard against a fresh document and returns its test handles.
 * @param {import('node:test').TestContext} t - The test context, used to restore globals.
 * @param {object} [ipcOverrides] - Extra or replaced DashboardIPC bridge methods.
 * @param {object} [options] - Startup options.
 * @param {boolean} [options.pyloidLate] - Leave `window.pyloid` unset while
 *     the dashboard loads, so the test delivers it.
 * @returns {Promise<object>} The document, the captured backend callbacks, the
 *     window, the Pyloid object, and the scheduled interval callbacks.
 */
export async function bootDashboard(t, ipcOverrides = {}, { pyloidLate = false } = {}) {
    const { document, window } = parseHTML(PAGE);
    const listeners = {};
    const pyloid = {
        event: {
            listen(name, callback) {
                listeners[name] = callback;
            },
        },
    };
    if (!pyloidLate) window.pyloid = pyloid;
    const clipboard = [];
    window.ipc = {
        DashboardIPC: {
            ping: async () => true,
            set_ready: async () => true,
            get_stale_threshold: async () => 120,
            get_max_active_agents: async () => 100,
            copy_to_clipboard: async (path) => {
                clipboard.push(path);
                return true;
            },
            get_settings: async () => JSON.stringify({ agent_denylist: [] }),
            save_settings: async () => JSON.stringify({ ok: true }),
            get_ui_state: async () => '{}',
            save_ui_state: async () => true,
            get_saved_cards: async () => '[]',
            save_cards: async () => true,
            notify: async () => true,
            ...ipcOverrides,
        },
    };
    // linkedom exposes innerText as a getter, so the status line the dashboard
    // writes to needs a writable one.
    Object.defineProperty(document.getElementById('js-status'), 'innerText', {
        value: '',
        writable: true,
    });
    globalThis.document = document;
    globalThis.window = window;
    globalThis.localStorage = { getItem: () => null, setItem: () => {} };
    const originalSetInterval = globalThis.setInterval;
    const originalAnimationFrame = globalThis.requestAnimationFrame;
    // A timer that outlives its test, such as a delayed save, would act on the
    // next test's window.
    const originalSetTimeout = globalThis.setTimeout;
    const timers = [];
    const trackedSetTimeout = (...args) => {
        const timer = originalSetTimeout(...args);
        timers.push(timer);
        return timer;
    };
    globalThis.setTimeout = trackedSetTimeout;
    t.after(() => {
        // Mocked timers put back the function they replaced.
        t.mock.timers.reset();
        if (globalThis.setTimeout === trackedSetTimeout) globalThis.setTimeout = originalSetTimeout;
        timers.forEach((timer) => clearTimeout(timer));
        globalThis.setInterval = originalSetInterval;
        globalThis.requestAnimationFrame = originalAnimationFrame;
        clearAgents();
    });
    const intervals = [];
    globalThis.setInterval = (callback) => {
        intervals.push(callback);
        return 0;
    };
    globalThis.requestAnimationFrame = (callback) => {
        callback();
        return 0;
    };
    clearAgents();

    await import(`../../../vauxhall/dashboard/ui/app.js?boot=${Date.now()}${Math.random()}`);
    await new Promise((resolve) => setImmediate(resolve));

    return { document, clipboard, listeners, window, pyloid, intervals };
}

/** Agents of a directory, as `detect_agents` lists them. Only the second has hooks. */
export const INSTALLABLE = [
    { agent: 'claude', name: 'Claude Code', detected: true, installed: false, error: null },
    { agent: 'codex', name: 'Codex', detected: true, installed: true, error: null },
    { agent: 'gemini', name: 'Gemini', detected: false, installed: false, error: 'Bad JSON' },
];

/** The directory picker's reply. */
export const CHOSEN = { ok: true, path: '/work/a', agents: INSTALLABLE };

/** A terminal without a card, the same one linked, and the linked card's telemetry. */
export const TERMINAL = { handle: 'h1', name: 'Claude Code', workspace: '/w', card: null };
export const LINKED = { ...TERMINAL, card: ['Claude Code', 's1'] };
export const LINKED_EVENT = { schema_version: 1, agent: 'Claude Code', workspace: '/w/sub', session_id: 's1', state: 'Acting', details: {} };
export const LINKED_KEY = agentKey(LINKED_EVENT);
export const PLACEHOLDER_KEY = 'terminal:h1';

/**
 * Follows focus, which linkedom doesn't.
 * @param {import('node:test').TestContext} t - The test context.
 * @param {Document} document - The dashboard document.
 * @returns {() => HTMLElement} Returns the element focused last.
 */
export function trackFocus(t, document) {
    let active = document.body;
    let owner = document.createElement('button');
    while (!Object.hasOwn(owner, 'focus')) owner = Object.getPrototypeOf(owner);
    t.mock.method(owner, 'focus', function focus() { active = this; });
    Object.defineProperty(document, 'activeElement', { get: () => active, configurable: true });
    return () => active;
}

/** Lets settled promises and their callbacks run. */
export const settle = () => new Promise((resolve) => setImmediate(resolve));

/**
 * Starts the dashboard with launched terminals and a bridge that can launch
 * and end agents. Opening a terminal waits forever.
 * @param {import('node:test').TestContext} t - The test context.
 * @param {object[]} terminals - The terminals the backend has.
 * @param {object} [overrides] - Replaced bridge methods.
 * @returns {Promise<object>} The booted dashboard, the ended handles, the
 *     focused element, and page helpers.
 */
export async function bootTerminals(t, terminals, overrides = {}) {
    const ended = [];
    const page = await bootDashboard(t, {
        get_terminals: async () => JSON.stringify({ unavailable: null, terminals }),
        open_terminal: () => new Promise(() => {}),
        select_install_directory: async () => JSON.stringify(CHOSEN),
        launch_agent: async () => JSON.stringify({ ok: true }),
        end_agent: async (handle) => {
            ended.push(handle);
            return JSON.stringify({ ok: true });
        },
        ...overrides,
    });
    await settle();
    const $ = (id) => page.document.getElementById(id);
    return {
        ...page, ended, $,
        focused: trackFocus(t, page.document),
        isOpen: (id) => $(id).hasAttribute('open'),
        openMenu: (key) => agents[key].querySelector('.menu-icon').click(),
        async click(id) {
            $(id).click();
            await settle();
        },
        /**
         * Presses Escape in a dialog, which closes it unless that is prevented.
         * @param {string} id - The dialog's ID.
         * @param {object} [options] - How Chromium behaves.
         * @param {boolean} [options.repeated] - Close it even if prevented, as
         *     Chromium may for a repeated Escape.
         */
        escape(id, { repeated = false } = {}) {
            const cancel = new page.window.Event('cancel', { cancelable: true });
            $(id).dispatchEvent(cancel);
            if (cancel.defaultPrevented && !repeated) return;
            $(id).removeAttribute('open');
            $(id).dispatchEvent(new page.window.Event('close'));
        },
    };
}

/**
 * Chooses an option in a select, the way clicking it would.
 * @param {HTMLSelectElement} select - The select element.
 * @param {string} value - The value of the option to choose.
 */
export function selectOption(select, value) {
    // Deselecting an option after selecting another clears the selection in
    // linkedom, so the choice is made only once nothing else is selected.
    for (const option of select.options) option.selected = false;
    for (const option of select.options) {
        if (option.value === value) option.selected = true;
    }
}

/**
 * Returns the agent names shown in the grid, in display order.
 * @param {Document} document - The dashboard document.
 * @returns {string[]} The ordered agent names.
 */
export function cardOrder(document) {
    return [...document.getElementById('agent-grid').children].map(
        (card) => card.querySelector('.agent-name').textContent,
    );
}

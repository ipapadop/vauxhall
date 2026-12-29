// SPDX-FileCopyrightText: 2026 Yiannis Papadopoulos <2738325+ipapadop@users.noreply.github.com>
// SPDX-License-Identifier: MIT

/**
 * @file helpers.js
 * @description Shared setup for the frontend tests that boot the whole dashboard.
 */

import { readFileSync } from 'node:fs';

import { parseHTML } from 'linkedom';

import { createFleet } from '../../../vauxhall/dashboard/ui/js/fleet.js';
import { clearAgents } from '../../../vauxhall/dashboard/ui/js/state.js';
// xterm.js reads the browser's globals while it loads, and a test's window is
// too small for that. Loaded here, before any test has one, it stays loaded.
import '../../../vauxhall/dashboard/ui/vendor/xterm.js';

/** The real page, so that tests can't drift from its markup. */
export const PAGE = readFileSync(new URL('../../../vauxhall/dashboard/ui/index.html', import.meta.url), 'utf8');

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

/** Lets settled promises and their callbacks run. */
export const settle = () => new Promise((resolve) => setImmediate(resolve));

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

/**
 * Returns a telemetry event for a session.
 * @param {string} session - The session ID.
 * @param {object} [overrides] - Fields replacing the defaults.
 * @returns {object} The event.
 */
export function event(session, overrides = {}) {
    return { agent: 'Codex', workspace: '/home/user/project', session_id: session, state: 'Acting', details: { tool: 'Bash' }, ...overrides };
}

/**
 * Builds a page and a fleet over its grid, recording removals. The page is
 * built from each test, and the shared card state cleared after it.
 * @param {object} t - The test context.
 * @returns {{fleet: object, grid: HTMLElement, removed: string[][]}} The fleet,
 *   its grid, and each batch of keys passed to `onRemoved`.
 */
export function makeFleet(t) {
    const { document, window } = parseHTML('<html><body><div id="agent-grid"></div></body></html>');
    globalThis.document = document;
    globalThis.window = window;
    clearAgents();
    t.after(clearAgents);
    const grid = document.getElementById('agent-grid');
    const removed = [];
    const panes = [];
    const fleet = createFleet(grid, {
        openPane: (key) => panes.push(key),
        openMenu: () => {},
        onRemoved: (keys) => removed.push(keys),
    });
    return { fleet, grid, removed, panes };
}

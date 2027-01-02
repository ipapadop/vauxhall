// SPDX-FileCopyrightText: 2026 Yiannis Papadopoulos <2738325+ipapadop@users.noreply.github.com>
// SPDX-License-Identifier: MIT

/**
 * @file helpers.js
 * @description Shared setup for the frontend tests that boot the whole dashboard.
 */

import { readFileSync } from 'node:fs';

import { parseHTML } from 'linkedom';

import { createFleet } from '../../../vauxhall/dashboard/ui/js/fleet.js';
import { agentKey, agents, clearAgents } from '../../../vauxhall/dashboard/ui/js/state.js';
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
        /** Presses Escape in a dialog, which closes it unless that is prevented. */
        escape(id) {
            const cancel = new page.window.Event('cancel', { cancelable: true });
            $(id).dispatchEvent(cancel);
            if (cancel.defaultPrevented) return;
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

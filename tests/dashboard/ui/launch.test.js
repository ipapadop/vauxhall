// SPDX-FileCopyrightText: 2026 Yiannis Papadopoulos <2738325+ipapadop@users.noreply.github.com>
// SPDX-License-Identifier: MIT

import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';

import { Event as DOMEvent, parseHTML } from 'linkedom';

import { initEnd, initLaunch } from '../../../vauxhall/dashboard/ui/js/launch.js';
import { agentKey, agents } from '../../../vauxhall/dashboard/ui/js/state.js';

import { bootDashboard } from './helpers.js';

const INDEX = readFileSync(new URL('../../../vauxhall/dashboard/ui/index.html', import.meta.url), 'utf8');
const NO_HOOKS = 'no hooks: no activity will be shown';
const AGENTS = [
    { agent: 'claude', name: 'Claude Code', detected: true, installed: false, error: null },
    { agent: 'codex', name: 'Codex', detected: true, installed: true, error: null },
    { agent: 'gemini', name: 'Gemini', detected: false, installed: false, error: 'Bad JSON' },
];
const CHOSEN = { ok: true, path: '/work/a', agents: AGENTS };
const settle = () => new Promise((resolve) => setTimeout(resolve, 0));

/**
 * Loads the real page, and builds a bridge whose replies are scripted.
 * @param {import('node:test').TestContext} t - The test context.
 * @param {object} replies - Method name to its reply, a list of replies, or a function.
 * @returns {object} The bridge, its calls, the focused IDs, and page helpers.
 */
function setup(t, replies) {
    const { document, window } = parseHTML(INDEX);
    const saved = { document: globalThis.document, window: globalThis.window, Event: globalThis.Event };
    Object.assign(globalThis, { document, window, Event: DOMEvent });
    t.after(() => Object.assign(globalThis, saved));
    const calls = [];
    const ipc = {};
    for (const [name, reply] of Object.entries(replies)) {
        ipc[name] = async (...args) => {
            calls.push([name, ...args]);
            if (typeof reply === 'function') return JSON.stringify(await reply());
            return JSON.stringify(Array.isArray(reply) ? reply.shift() : reply);
        };
    }
    const focused = [];
    for (const element of document.querySelectorAll('button')) element.focus = () => focused.push(element.id);
    const $ = (id) => document.getElementById(id);
    return {
        document, ipc, calls, focused, $,
        called: (name) => calls.filter(([method]) => method === name).map(([, ...args]) => args),
        isOpen: (id) => $(id).hasAttribute('open'),
        async click(id) {
            $(id).dispatchEvent(new Event('click'));
            await settle();
        },
        escape(id) {
            const cancel = new Event('cancel', { cancelable: true });
            $(id).dispatchEvent(cancel);
            return cancel.defaultPrevented;
        },
        // Chromium may let a repeated Escape close a dialog despite preventDefault.
        forceClose(id) {
            $(id).removeAttribute('open');
            $(id).dispatchEvent(new Event('close'));
        },
    };
}

/**
 * Wires the New agent dialog and clicks its button.
 * @param {import('node:test').TestContext} t - The test context.
 * @param {object} [replies] - Replaced bridge replies.
 * @param {string | null} [unavailable] - Why terminals are unavailable.
 * @returns {Promise<object>} The page helpers, the handlers, and the opened terminals.
 */
async function openLaunch(t, replies = {}, unavailable = null) {
    const page = setup(t, { select_install_directory: CHOSEN, launch_agent: { ok: true }, ...replies });
    const opened = [];
    const launch = initLaunch(page.ipc, { openTerminal: (...args) => opened.push(args) });
    launch.setUnavailable(unavailable);
    await page.click('new-agent-btn');
    const radios = () => [...page.document.querySelectorAll('#launch-agents input')];
    return {
        ...page, launch, opened, radios,
        choose(key) {
            // linkedom doesn't uncheck the group's other buttons.
            for (const radio of radios()) radio.checked = radio.value === key;
            page.$('launch-agents').dispatchEvent(new Event('change'));
        },
    };
}

/**
 * Wires the End agent dialog and opens it.
 * @param {import('node:test').TestContext} t - The test context.
 * @param {object} [replies] - Replaced bridge replies.
 * @returns {object} The page helpers, the handlers, and the controls to focus again.
 */
function openEnd(t, replies = {}) {
    const page = setup(t, { end_agent: { ok: true }, ...replies });
    const restored = [];
    const end = initEnd(page.ipc, { restoreFocus: (opener) => restored.push(opener) });
    end.open({ handle: 'h1', agent: 'Codex', workspace: '/w/<b>x</b>', opener: 'menu' });
    return { ...page, end, restored };
}

test('the dialogs do nothing without the bridge or their markup', (t) => {
    const { document, ipc } = setup(t, { select_install_directory: CHOSEN, launch_agent: {}, end_agent: {} });
    assert.equal(initLaunch(undefined, {}), null);
    assert.equal(initEnd(undefined, {}), null);
    document.getElementById('launch-dialog').remove();
    document.getElementById('end-dialog').remove();
    assert.equal(initLaunch(ipc, {}), null);
    assert.equal(initEnd(ipc, {}), null);
});

test('New agent… lists one radio button per agent and selects the first with hooks', async (t) => {
    const { document, isOpen, radios, focused, $ } = await openLaunch(t);

    assert.ok(isOpen('launch-dialog'));
    assert.equal($('launch-path').textContent, '/work/a');
    assert.deepEqual(radios().map((radio) => [radio.type, radio.name, radio.value, radio.checked]), [
        ['radio', 'launch-agent', 'claude', false],
        ['radio', 'launch-agent', 'codex', true],
        ['radio', 'launch-agent', 'gemini', false],
    ]);
    assert.deepEqual(
        radios().map((radio) => document.querySelector(`label[for="${radio.id}"]`).textContent),
        [`Claude Code — ${NO_HOOKS}`, 'Codex', 'Gemini — Bad JSON'],
    );
    assert.equal($('launch-run').disabled, false);
    assert.deepEqual(focused, []);
});

test('without hooks anywhere, a detected agent is selected, or else the first', async (t) => {
    const without = AGENTS.map((agent) => ({ ...agent, installed: false, detected: agent.agent === 'codex' }));
    const { radios, click } = await openLaunch(t, {
        select_install_directory: [
            { ...CHOSEN, agents: without },
            { ...CHOSEN, agents: without.map((agent) => ({ ...agent, detected: false })) },
        ],
    });
    const selected = () => radios().filter((radio) => radio.checked).map((radio) => radio.value);
    assert.deepEqual(selected(), ['codex']);

    await click('launch-cancel');
    await click('new-agent-btn');
    assert.deepEqual(selected(), ['claude']);
});

test('the directory and agent names are shown as text', async (t) => {
    const attack = '<b class="injected">x</b>';
    const { document, $ } = await openLaunch(t, {
        select_install_directory: { ok: true, path: `/${attack}`, agents: [{ ...AGENTS[0], name: attack, error: attack }] },
    });

    assert.equal($('launch-path').textContent, `/${attack}`);
    assert.equal(document.querySelector('.injected'), null);
});

test('a cancelled picker opens nothing and returns focus to the button', async (t) => {
    const { isOpen, focused, $ } = await openLaunch(t, { select_install_directory: { ok: false } });

    assert.equal(isOpen('launch-dialog'), false);
    assert.equal($('js-status').textContent, 'Connecting...');
    assert.deepEqual(focused, ['new-agent-btn']);
});

test('a picker error is shown in the status line', async (t) => {
    const errors = t.mock.method(console, 'error', () => {});
    const replies = [{ ok: false, error: 'No picker' }];
    const { isOpen, click, $ } = await openLaunch(t, {
        select_install_directory: () => {
            if (!replies.length) throw new Error('bridge gone');
            return replies.shift();
        },
    });
    assert.equal(isOpen('launch-dialog'), false);
    assert.equal($('js-status').textContent, 'No picker');

    await click('new-agent-btn');
    assert.equal($('js-status').textContent, 'Could not choose a directory');
    assert.equal(errors.mock.callCount(), 1);
});

test('a second click while the picker is open opens no second picker', async (t) => {
    let pick;
    const { called, click, isOpen } = await openLaunch(t, { select_install_directory: () => new Promise((resolve) => { pick = resolve; }) });

    await click('new-agent-btn');
    pick(CHOSEN);
    await settle();

    assert.equal(called('select_install_directory').length, 1);
    assert.ok(isOpen('launch-dialog'));
});

test('Start sends the selected agent once and locks the dialog until launch-done', async (t) => {
    const { called, choose, click, escape, forceClose, isOpen, radios, $ } = await openLaunch(t);
    assert.equal(escape('launch-dialog'), false);
    choose('gemini');

    await click('launch-run');
    await click('launch-run');

    assert.deepEqual(called('launch_agent').map(([payload]) => JSON.parse(payload)), [{ path: '/work/a', agent: 'gemini' }]);
    assert.equal($('launch-outcome').textContent, 'Starting Gemini…');
    for (const control of [$('launch-run'), $('launch-cancel'), ...radios()]) assert.equal(control.disabled, true);
    assert.equal(escape('launch-dialog'), true);
    forceClose('launch-dialog');
    assert.ok(isOpen('launch-dialog'));
    await click('new-agent-btn');
    assert.equal(called('select_install_directory').length, 1);
});

test('a launched agent closes the dialog and opens its terminal', async (t) => {
    const { launch, opened, click, isOpen, $ } = await openLaunch(t);
    await click('launch-run');

    launch.onDone({ ok: true, handle: 'h9', error: null });

    assert.equal(isOpen('launch-dialog'), false);
    assert.deepEqual(opened, [['h9', $('new-agent-btn')]]);
    await click('new-agent-btn');
    assert.equal($('launch-outcome').textContent, '');
    assert.equal($('launch-run').disabled, false);
});

test('launch-done can arrive before the reply', async (t) => {
    let reply;
    const { launch, opened, click, $ } = await openLaunch(t, { launch_agent: () => new Promise((resolve) => { reply = resolve; }) });
    await click('launch-run');

    launch.onDone({ ok: true, handle: 'h9', error: null });
    reply({ ok: false, error: 'late' });
    await settle();

    assert.equal(opened.length, 1);
    assert.equal($('launch-error').textContent, '');
});

test('a failed launch shows its error, keeps the dialog open, and can be tried again', async (t) => {
    const { launch, opened, called, click, focused, isOpen, $ } = await openLaunch(t);
    await click('launch-run');

    launch.onDone({ ok: false, handle: null, error: 'tmux failed' });

    assert.ok(isOpen('launch-dialog'));
    assert.equal($('launch-error').textContent, 'tmux failed');
    assert.equal($('launch-outcome').textContent, '');
    assert.equal(focused.at(-1), 'launch-run');
    assert.deepEqual(opened, []);
    await click('launch-run');
    assert.equal($('launch-error').textContent, '');
    assert.equal(called('launch_agent').length, 2);
});

test('a failure is shown even when an Escape has just closed the dialog', async (t) => {
    const { launch, click, isOpen, focused, $ } = await openLaunch(t);
    await click('launch-run');
    const before = focused.length;

    // The browser queues the close event, so launch-done can come first.
    $('launch-dialog').removeAttribute('open');
    launch.onDone({ ok: false, handle: null, error: 'tmux failed' });
    $('launch-dialog').dispatchEvent(new Event('close'));

    assert.ok(isOpen('launch-dialog'));
    assert.deepEqual(focused.slice(before), ['launch-run']);
});

test('a refused launch shows the reason', async (t) => {
    const errors = t.mock.method(console, 'error', () => {});
    const replies = [{ ok: false, error: 'Codex is on the agent denylist' }];
    const { click, $ } = await openLaunch(t, {
        launch_agent: () => {
            if (!replies.length) throw new Error('bridge gone');
            return replies.shift();
        },
    });
    await click('launch-run');
    assert.equal($('launch-error').textContent, 'Codex is on the agent denylist');
    assert.equal($('launch-cancel').disabled, false);

    await click('launch-run');
    assert.equal($('launch-error').textContent, 'The agent could not start');
    assert.equal(errors.mock.callCount(), 1);
});

test('a launch-done that this page is not waiting for is ignored', async (t) => {
    const { launch, opened, isOpen, $ } = await openLaunch(t);

    launch.onDone({ ok: true, handle: 'h9', error: null });
    launch.onDone({ ok: false, handle: null, error: 'other' });

    assert.ok(isOpen('launch-dialog'));
    assert.equal($('launch-error').textContent, '');
    assert.deepEqual(opened, []);
});

test('when terminals are unavailable, the dialog says why without the picker', async (t) => {
    const { launch, called, click, isOpen, $ } = await openLaunch(t, {}, 'Terminals need tmux');

    assert.ok(isOpen('launch-dialog'));
    assert.deepEqual(called('select_install_directory'), []);
    assert.equal($('launch-error').textContent, 'Terminals need tmux');
    assert.equal($('launch-choices').hidden, true);
    assert.equal($('launch-run').disabled, true);
    assert.equal($('launch-cancel').disabled, false);
    await click('launch-run');
    assert.deepEqual(called('launch_agent'), []);

    await click('launch-cancel');
    launch.setUnavailable(null);
    await click('new-agent-btn');
    assert.equal($('launch-choices').hidden, false);
    assert.equal($('launch-error').textContent, '');
    assert.equal($('launch-run').disabled, false);
});

test('cancelling the New agent dialog returns focus to its button', async (t) => {
    const { click, focused, isOpen } = await openLaunch(t);

    await click('launch-cancel');

    assert.equal(isOpen('launch-dialog'), false);
    assert.deepEqual(focused, ['new-agent-btn']);
});

test('End agent… asks first, with focus on Cancel', async (t) => {
    const { called, click, focused, isOpen, restored, $ } = openEnd(t);

    assert.ok(isOpen('end-dialog'));
    assert.equal($('end-message').textContent, 'End Codex in /w/<b>x</b>? This stops the agent and closes its terminal.');
    assert.deepEqual(focused, ['end-cancel']);
    await click('end-cancel');
    assert.equal(isOpen('end-dialog'), false);
    assert.deepEqual(restored, ['menu']);
    assert.deepEqual(called('end_agent'), []);
});

test('End agent ends it once and locks the dialog until its own end-done', async (t) => {
    const { end, called, click, escape, forceClose, isOpen, restored, $ } = openEnd(t);
    assert.equal(escape('end-dialog'), false);

    await click('end-run');
    await click('end-run');

    assert.deepEqual(called('end_agent'), [['h1']]);
    assert.equal($('end-outcome').textContent, 'Ending Codex…');
    assert.equal($('end-run').disabled, true);
    assert.equal($('end-cancel').disabled, true);
    assert.equal(escape('end-dialog'), true);
    forceClose('end-dialog');
    // The terminal leaves the list before end-done, which tells the outcome.
    end.onTerminalsChanged(() => false);
    end.onDone({ ok: true, handle: 'other', error: null });
    assert.ok(isOpen('end-dialog'));
    assert.deepEqual(restored, []);

    end.onDone({ ok: true, handle: 'h1', error: null });
    assert.equal(isOpen('end-dialog'), false);
    assert.deepEqual(restored, ['menu']);
});

test('a failed end shows its error and can be tried again', async (t) => {
    const errors = t.mock.method(console, 'error', () => {});
    const replies = [{ ok: true }, { ok: false, error: 'No such terminal' }];
    const { end, click, focused, isOpen, $ } = openEnd(t, {
        end_agent: () => {
            if (!replies.length) throw new Error('bridge gone');
            return replies.shift();
        },
    });
    await click('end-run');
    end.onDone({ ok: false, handle: 'h1', error: 'The registry is locked' });
    assert.ok(isOpen('end-dialog'));
    assert.equal($('end-error').textContent, 'The registry is locked');
    assert.equal($('end-outcome').textContent, '');
    assert.equal(focused.at(-1), 'end-cancel');

    await click('end-run');
    assert.equal($('end-error').textContent, 'No such terminal');
    await click('end-run');
    assert.equal($('end-error').textContent, 'Could not end the agent');
    assert.equal(errors.mock.callCount(), 1);

    end.open({ handle: 'h2', agent: 'Codex', workspace: '/w', opener: null });
    assert.equal($('end-error').textContent, '');
});

test('the question goes when the agent exits by itself', (t) => {
    const { end, isOpen } = openEnd(t);

    end.onTerminalsChanged((handle) => handle === 'h1');
    assert.ok(isOpen('end-dialog'));
    end.onTerminalsChanged(() => false);
    assert.equal(isOpen('end-dialog'), false);
});

const TERMINAL = { handle: 'h1', agent: 'claude', name: 'Claude Code', workspace: '/w', card: null };
const LINKED = { ...TERMINAL, card: ['Claude Code', 's1'] };
const PLACEHOLDER = agentKey({ agent: 'Claude Code', session_id: 'terminal:h1' });
const KEY = agentKey({ agent: 'Claude Code', session_id: 's1' });
const EVENT = { schema_version: 1, agent: 'Claude Code', workspace: '/w/sub', session_id: 's1', state: 'Acting', details: {} };

/**
 * Boots the dashboard with terminals and records where focus goes.
 * @param {import('node:test').TestContext} t - The test context.
 * @param {object[]} terminals - The terminals the backend has.
 * @param {object} [overrides] - Replaced bridge methods.
 * @returns {Promise<object>} The booted dashboard with its calls and focus.
 */
async function boot(t, terminals, overrides = {}) {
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
    const focused = [];
    const $ = (id) => page.document.getElementById(id);
    $('agent-grid').focus = () => focused.push('grid');
    const openMenu = (key) => {
        const menu = agents[key].querySelector('.menu-icon');
        menu.focus = () => focused.push('menu');
        menu.click();
    };
    return { ...page, ended, focused, openMenu, $, isOpen: (id) => $(id).hasAttribute('open') };
}

test('the menu offers End agent… only on cards with a terminal', async (t) => {
    const { listeners, openMenu, $ } = await boot(t, []);
    listeners['agent-update'](EVENT);
    openMenu(KEY);
    assert.equal($('card-menu-end').hidden, true);

    // A link or an exit while the menu is open shows in it.
    listeners['terminals-changed']([LINKED]);
    assert.equal($('card-menu-end').hidden, false);
    listeners['terminals-changed']([]);
    assert.equal($('card-menu-end').hidden, true);
});

test('ending a linked card\'s agent returns focus to its menu button', async (t) => {
    const { listeners, ended, focused, isOpen, openMenu, $ } = await boot(t, [LINKED]);
    listeners['agent-update'](EVENT);
    openMenu(KEY);
    $('card-menu-end').click();
    assert.equal(isOpen('card-menu-modal'), false);
    assert.equal($('end-message').textContent, 'End Claude Code in /w/sub? This stops the agent and closes its terminal.');
    focused.length = 0;

    $('end-run').click();
    await settle();
    listeners['terminals-changed']([]);
    listeners['end-done']({ ok: true, handle: 'h1', error: null });

    assert.deepEqual(ended, ['h1']);
    assert.equal(isOpen('end-dialog'), false);
    assert.ok(KEY in agents);
    assert.deepEqual(focused, ['menu']);
});

test('ending a placeholder\'s agent moves focus to the grid', async (t) => {
    const { listeners, focused, isOpen, openMenu, $ } = await boot(t, [TERMINAL]);
    openMenu(PLACEHOLDER);
    $('card-menu-end').click();
    focused.length = 0;

    $('end-run').click();
    await settle();
    listeners['terminals-changed']([]);
    assert.ok(isOpen('end-dialog'));
    listeners['end-done']({ ok: true, handle: 'h1', error: null });

    assert.equal(isOpen('end-dialog'), false);
    assert.equal(PLACEHOLDER in agents, false);
    assert.deepEqual(focused, ['grid']);
});

test('the End agent dialog closes when its agent exits by itself', async (t) => {
    const { listeners, isOpen, openMenu, $ } = await boot(t, [TERMINAL]);
    openMenu(PLACEHOLDER);
    $('card-menu-end').click();

    listeners['terminals-changed']([]);

    assert.equal(isOpen('end-dialog'), false);
});

test('a launched agent\'s terminal opens in the pane, which returns focus to New agent…', async (t) => {
    const { document, listeners, isOpen, $ } = await boot(t, []);
    const focused = [];
    $('new-agent-btn').focus = () => focused.push('new-agent-btn');
    $('new-agent-btn').click();
    await settle();
    $('launch-run').click();
    await settle();

    listeners['terminals-changed']([TERMINAL]);
    listeners['launch-done']({ ok: true, handle: 'h1', error: null });

    assert.equal(isOpen('launch-dialog'), false);
    assert.ok(isOpen('history-modal'));
    assert.equal($('modal-terminal-tab').getAttribute('aria-selected'), 'true');
    focused.length = 0;
    document.querySelector('.close-btn').click();
    assert.deepEqual(focused, ['new-agent-btn']);
});

test('the reason why terminals are unavailable reaches the dialog', async (t) => {
    const { isOpen, $ } = await boot(t, [], {
        get_terminals: async () => JSON.stringify({ unavailable: 'Terminals need tmux', terminals: [] }),
    });

    $('new-agent-btn').click();

    assert.ok(isOpen('launch-dialog'));
    assert.equal($('launch-error').textContent, 'Terminals need tmux');
});

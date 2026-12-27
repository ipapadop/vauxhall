// SPDX-FileCopyrightText: 2026 Yiannis Papadopoulos <2738325+ipapadop@users.noreply.github.com>
// SPDX-License-Identifier: MIT

import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';

import { parseHTML } from 'linkedom';

import { closeDialog, openDialog } from '../../../vauxhall/dashboard/ui/js/dialog.js';
import { initInstall } from '../../../vauxhall/dashboard/ui/js/install.js';
import { agentKey, agents } from '../../../vauxhall/dashboard/ui/js/state.js';
import { createCard, updateCard } from '../../../vauxhall/dashboard/ui/js/card.js';
import { sortGrid } from '../../../vauxhall/dashboard/ui/js/grid.js';

import { bootDashboard, bootTerminals, LINKED, LINKED_EVENT, LINKED_KEY, PLACEHOLDER_KEY, TERMINAL } from './helpers.js';

const IDENTITY = { agent: 'Codex', workspace: '/home/user/project', session_id: 'session-1' };

/**
 * Builds a grid page. Called from each test rather than a shared hook, so a
 * hook in another test file cannot replace the document mid-test.
 * @returns {Document} The grid document.
 */
function setupPage() {
    const { document, window } = parseHTML('<html><body><div id="agent-grid"></div><dialog id="dialog"></dialog></body></html>');
    globalThis.document = document;
    globalThis.window = window;
    return document;
}

/**
 * Builds a card that records the controls reported by its pane and menu callbacks.
 * @returns {{card: HTMLElement, opened: HTMLElement[], menuOpened: HTMLElement[]}}
 *   The card and what it reported.
 */
function cardWithCallbacks() {
    const opened = [];
    const menuOpened = [];
    const card = createCard({ ...IDENTITY }, (opener) => opened.push(opener), (opener) => menuOpened.push(opener));
    return { card, opened, menuOpened };
}

test('the workspace and menu controls are buttons with accessible names', () => {
    setupPage();
    const { card } = cardWithCallbacks();

    const workspace = card.querySelector('.agent-workspace');
    const menu = card.querySelector('.menu-icon');

    assert.equal(workspace.tagName, 'BUTTON');
    assert.equal(workspace.getAttribute('type'), 'button');
    assert.equal(workspace.textContent, IDENTITY.workspace);
    assert.equal(workspace.getAttribute('aria-label'), 'Open activity for Codex in /home/user/project, session session-1');
    // The dashboard only monitors: nothing on a card sends to the agent.
    assert.equal(card.querySelector('.prompt-icon'), null);
    assert.equal(menu.tagName, 'BUTTON');
    assert.equal(menu.getAttribute('type'), 'button');
    assert.equal(menu.getAttribute('aria-label'), 'Options for Codex in /home/user/project, session session-1');
});

test('activating the menu button reports it as the control to focus again', () => {
    setupPage();
    const { card, menuOpened } = cardWithCallbacks();
    const menu = card.querySelector('.menu-icon');

    menu.click();

    assert.deepEqual(menuOpened, [menu]);
});

test('each card names its session, so concurrent sessions stay distinguishable', () => {
    setupPage();
    const same = { agent: 'Codex', workspace: '/home/user/project' };
    const first = createCard({ ...same, session_id: 'one' }, () => {});
    const second = createCard({ ...same, session_id: 'two' }, () => {});

    assert.equal(first.getAttribute('role'), 'group');
    assert.equal(first.getAttribute('aria-label'), 'Codex session one');
    assert.notEqual(
        first.querySelector('.agent-workspace').getAttribute('aria-label'),
        second.querySelector('.agent-workspace').getAttribute('aria-label'),
    );
});

test('activating the workspace button opens the pane once, reporting it as the control to focus again', () => {
    setupPage();
    const { card, opened } = cardWithCallbacks();
    const workspace = card.querySelector('.agent-workspace');

    workspace.click();

    assert.deepEqual(opened, [workspace]);
});

test('clicking the card opens the pane with the workspace button to focus again', () => {
    setupPage();
    const { card, opened } = cardWithCallbacks();

    card.click();

    assert.deepEqual(opened, [card.querySelector('.agent-workspace')]);
});

test('the menu button does not open the pane', () => {
    setupPage();
    const { card, opened } = cardWithCallbacks();

    card.querySelector('.menu-icon').click();

    assert.deepEqual(opened, []);
});

test('the pane has a named Copy path button, a polite status, and focuses its filter', () => {
    const html = readFileSync(new URL('../../../vauxhall/dashboard/ui/index.html', import.meta.url), 'utf8');
    const { document } = parseHTML(html);

    const pane = document.getElementById('history-modal');
    const copy = pane.querySelector('#modal-copy-path');
    const status = pane.querySelector('#modal-copy-status');
    assert.equal(pane.tagName, 'DIALOG');
    assert.equal(copy.tagName, 'BUTTON');
    assert.equal(copy.getAttribute('type'), 'button');
    assert.equal(copy.textContent, 'Copy path');
    assert.equal(status.getAttribute('role'), 'status');
    assert.equal(status.getAttribute('aria-live'), 'polite');
    // The filter, not Copy path, takes focus on open, as before the pane had a copy button.
    assert.ok(pane.querySelector('#modal-search').hasAttribute('autofocus'));
    // The dashboard only monitors: the pane has nowhere to type to the agent.
    assert.equal(pane.querySelector('textarea'), null);
    assert.equal(document.getElementById('prompt-modal'), null);
});

test('the open pane announces a live workspace move in its status region, and opening announces nothing', async (t) => {
    const { document, listeners } = await bootDashboard(t, { ping: async () => false });
    const base = { schema_version: 1, agent: 'Codex', session_id: 'one', state: 'Acting', details: {} };
    listeners['agent-update']({ ...base, workspace: '/home/user/project' });
    const status = document.getElementById('modal-copy-status');

    agents[agentKey(base)].querySelector('.agent-workspace').click();
    assert.equal(status.textContent, '');

    listeners['agent-update']({ ...base, workspace: '/home/user/project/models' });
    assert.equal(status.textContent, 'Workspace changed to /home/user/project/models');
});

test('the pane\'s tabs label their panels, and the terminal\'s controls are named', () => {
    const document = loadIndexPage();
    const list = document.getElementById('modal-tabs');

    assert.equal(list.getAttribute('role'), 'tablist');
    assert.ok(list.getAttribute('aria-label'));
    assert.ok(list.hasAttribute('hidden'));
    const tabs = [...list.querySelectorAll('[role="tab"]')];
    assert.deepEqual(tabs.map((tab) => tab.textContent), ['Timeline', 'Terminal']);
    for (const tab of tabs) {
        const panel = document.getElementById(tab.getAttribute('aria-controls'));
        assert.equal(tab.tagName, 'BUTTON');
        assert.equal(tab.getAttribute('type'), 'button');
        assert.equal(panel.getAttribute('role'), 'tabpanel');
        assert.equal(panel.getAttribute('aria-labelledby'), tab.id);
    }
    const controls = document.getElementById('terminal-controls');
    assert.equal(controls.getAttribute('role'), 'group');
    assert.ok(controls.getAttribute('aria-label'));
    for (const button of controls.querySelectorAll('button')) {
        assert.equal(button.getAttribute('type'), 'button');
        assert.ok(button.textContent.trim());
    }
    assert.equal(document.getElementById('terminal-status').getAttribute('role'), 'status');
    // Which agent the keys go to is read before them, and again with the button.
    const identity = document.getElementById('terminal-identity');
    assert.equal(identity.nextElementSibling, controls);
    assert.ok(!identity.hasAttribute('hidden') && !identity.hasAttribute('aria-hidden'));
    assert.equal(document.getElementById('terminal-take-control').getAttribute('aria-describedby'), identity.id);
});

/**
 * Fills a grid with two cards that a name sort has to swap.
 * @param {HTMLElement} grid - The agent grid.
 */
function addUnsortedCards(grid) {
    for (const agent of ['Gemini', 'Claude']) {
        const card = createCard({ agent, workspace: `/home/user/${agent}`, session_id: agent }, () => {});
        updateCard(card, { state: 'Idle', details: { status: 'Idle' } });
        grid.appendChild(card);
    }
}

test('sorting skips the move animation when reduced motion is preferred', (t) => {
    const document = setupPage();
    const grid = document.getElementById('agent-grid');
    addUnsortedCards(grid);
    let frames = 0;
    const originalAnimationFrame = globalThis.requestAnimationFrame;
    t.after(() => {
        globalThis.requestAnimationFrame = originalAnimationFrame;
    });
    globalThis.requestAnimationFrame = (callback) => {
        frames++;
        callback();
        return 0;
    };
    globalThis.window.matchMedia = (query) => ({ matches: query === '(prefers-reduced-motion: reduce)' });

    sortGrid('name', grid);

    assert.equal(frames, 0);
    assert.deepEqual([...grid.children].map((card) => card.querySelector('.agent-name').textContent), ['Claude', 'Gemini']);
});

test('sorting animates the move when motion is not restricted', (t) => {
    const document = setupPage();
    const grid = document.getElementById('agent-grid');
    addUnsortedCards(grid);
    let frames = 0;
    const originalAnimationFrame = globalThis.requestAnimationFrame;
    t.after(() => {
        globalThis.requestAnimationFrame = originalAnimationFrame;
    });
    globalThis.requestAnimationFrame = (callback) => {
        frames++;
        callback();
        return 0;
    };
    globalThis.window.matchMedia = () => ({ matches: false });

    sortGrid('name', grid);

    assert.equal(frames, 1);
});

test('a dialog with native support is shown modally, and only once', () => {
    const document = setupPage();
    const dialog = document.getElementById('dialog');
    let shown = 0;
    dialog.showModal = () => { shown++; dialog.open = true; };

    openDialog(dialog);
    openDialog(dialog);

    assert.equal(shown, 1);
});

test('a dialog with native support is closed through close()', () => {
    const document = setupPage();
    const dialog = document.getElementById('dialog');
    let closed = 0;
    dialog.close = () => { closed++; };

    closeDialog(dialog);

    assert.equal(closed, 1);
});

/**
 * Loads the real dashboard page, rather than a synthetic fragment, since
 * these checks are about the static markup itself.
 * @returns {Document} The parsed index.html document.
 */
function loadIndexPage() {
    const html = readFileSync(new URL('../../../vauxhall/dashboard/ui/index.html', import.meta.url), 'utf8');
    return parseHTML(html).document;
}

test('the fleet summary is a polite live region', () => {
    const document = loadIndexPage();
    const summary = document.getElementById('fleet-summary');

    assert.equal(summary.getAttribute('role'), 'status');
    assert.equal(summary.getAttribute('aria-live'), 'polite');
});

test('app actions trail the title, and view controls precede the clear actions', () => {
    const document = loadIndexPage();
    const ids = (selector) => [...document.querySelectorAll(`${selector} [id]`)].map(el => el.id);

    assert.deepEqual(ids('.app-actions'), ['install-hooks-btn', 'new-agent-btn', 'theme-toggle', 'settings-btn']);
    assert.deepEqual(ids('.view-bar'), [
        'search-input', 'sort-select', 'attention-first-toggle', 'notify-toggle', 'clear-stale-btn', 'clear-btn',
    ]);
    assert.ok(document.getElementById('install-hooks-btn').classList.contains('primary-btn'));
    assert.ok(document.getElementById('clear-btn').classList.contains('danger-btn'));
});

test('the attention-first and notify toggles are checkboxes named by a wrapping label', () => {
    const document = loadIndexPage();

    for (const id of ['attention-first-toggle', 'notify-toggle']) {
        const checkbox = document.getElementById(id);
        assert.equal(checkbox.getAttribute('type'), 'checkbox');
        const label = checkbox.closest('label');
        assert.ok(label, `${id} is not inside a label`);
        assert.ok(label.textContent.trim().length > 0, `${id}'s label has no text`);
    }
});

test('without native support the open attribute stands in and still reports closing', () => {
    const document = setupPage();
    const dialog = document.getElementById('dialog');
    let closes = 0;
    dialog.addEventListener('close', () => { closes++; });

    openDialog(dialog);
    assert.ok(dialog.hasAttribute('open'));

    closeDialog(dialog);
    assert.ok(!dialog.hasAttribute('open'));
    assert.equal(closes, 1);

    // Closing an already closed dialog reports nothing.
    closeDialog(dialog);
    assert.equal(closes, 1);
});

test('the Install Hooks button is named and opens a labeled modal dialog', () => {
    const document = loadIndexPage();
    const button = document.getElementById('install-hooks-btn');
    const dialog = document.getElementById('install-dialog');

    assert.equal(button.tagName, 'BUTTON');
    assert.equal(button.textContent.trim(), 'Install Hooks…');
    assert.equal(button.getAttribute('aria-haspopup'), 'dialog');
    assert.equal(dialog.tagName, 'DIALOG');
    assert.equal(document.getElementById(dialog.getAttribute('aria-labelledby')).textContent, 'Install Hooks');
    for (const id of ['install-run', 'install-another', 'install-close']) {
        const control = document.getElementById(id);
        assert.equal(control.tagName, 'BUTTON', id);
        assert.equal(control.getAttribute('type'), 'button', id);
        assert.ok(control.textContent.trim(), `${id} has no text`);
    }
});

test('the install log and outcome are live regions, and errors are alerts', () => {
    const document = loadIndexPage();

    assert.equal(document.getElementById('install-log').getAttribute('role'), 'log');
    assert.equal(document.getElementById('install-log').getAttribute('aria-live'), 'polite');
    assert.equal(document.getElementById('install-outcome').getAttribute('role'), 'status');
    assert.equal(document.getElementById('install-error').getAttribute('role'), 'alert');
    assert.equal(document.getElementById('install-agents').tagName, 'FIELDSET');
    assert.ok(document.querySelector('#install-agents > legend').textContent.trim());
});

test('the New agent and End agent dialogs are labeled, with named buttons and live regions', () => {
    const document = loadIndexPage();
    const opener = document.getElementById('new-agent-btn');
    assert.equal(opener.tagName, 'BUTTON');
    assert.equal(opener.textContent.trim(), 'New agent…');
    assert.equal(opener.getAttribute('aria-haspopup'), 'dialog');
    const item = document.getElementById('card-menu-end');
    assert.equal(item.tagName, 'BUTTON');
    assert.equal(item.textContent.trim(), 'End agent…');
    assert.ok(item.hasAttribute('hidden'));

    for (const [name, title, buttons] of [['launch', 'New agent', ['Cancel', 'Start']], ['end', 'End agent', ['Cancel', 'End agent']]]) {
        const dialog = document.getElementById(`${name}-dialog`);
        assert.equal(dialog.tagName, 'DIALOG');
        assert.equal(document.getElementById(dialog.getAttribute('aria-labelledby')).textContent, title);
        const controls = [...dialog.querySelectorAll('button')];
        assert.deepEqual(controls.map((button) => button.textContent), buttons);
        assert.ok(controls.every((button) => button.getAttribute('type') === 'button'));
        assert.equal(document.getElementById(`${name}-error`).getAttribute('role'), 'alert');
        assert.equal(document.getElementById(`${name}-outcome`).getAttribute('role'), 'status');
    }
    // Focus starts on Cancel, so the question is read as the description.
    assert.equal(document.getElementById('end-dialog').getAttribute('aria-describedby'), 'end-message');
    assert.equal(document.getElementById('launch-agents').tagName, 'FIELDSET');
    assert.equal(document.querySelector('#launch-agents > legend').textContent, 'Agent');
});

test('each install agent checkbox is named by a label for it', async (t) => {
    const document = loadIndexPage();
    const saved = { document: globalThis.document, window: globalThis.window };
    globalThis.document = document;
    t.after(() => Object.assign(globalThis, saved));
    const agents = [
        { agent: 'claude', name: 'Claude Code', detected: true, installed: false, error: null },
        { agent: 'gemini', name: 'Gemini', detected: false, installed: false, error: null },
    ];
    initInstall({ select_install_directory: async () => JSON.stringify({ ok: true, path: '/w', agents }) }, {});

    document.getElementById('install-hooks-btn').dispatchEvent(new document.defaultView.Event('click'));
    await new Promise(resolve => setTimeout(resolve, 0));

    const boxes = document.querySelectorAll('#install-agents input[type="checkbox"]');
    assert.equal(boxes.length, 2);
    for (const box of boxes) {
        const label = document.querySelector(`label[for="${box.id}"]`);
        assert.ok(label?.textContent.trim(), `${box.id} has no label`);
    }
});

for (const [dialogId, openerSelector] of [['history-modal', '.agent-workspace'], ['card-menu-modal', '.menu-icon']]) {
    test(`a cleared session closes its open ${dialogId} and hands focus to the grid`, async (t) => {
        const { document, listeners } = await bootDashboard(t, { ping: async () => false });
        const identity = { schema_version: 1, agent: 'Claude Code', workspace: '/home/user/project', session_id: 'old' };
        listeners['agent-update']({ ...identity, state: 'Thinking', details: {} });
        const opener = agents[agentKey(identity)].querySelector(openerSelector);
        const focused = [];
        opener.focus = () => focused.push('opener');
        document.getElementById('agent-grid').focus = () => focused.push('grid');
        opener.click();
        assert.ok(document.getElementById(dialogId).hasAttribute('open'));

        listeners['agent-update']({ ...identity, state: 'Idle', details: { end_reason: 'clear' } });

        assert.ok(!document.getElementById(dialogId).hasAttribute('open'));
        assert.deepEqual(focused, ['grid']);
    });
}

test('the New agent dialog focuses the selected agent, and Escape returns focus to its button', async (t) => {
    const page = await bootTerminals(t, []);
    await page.click('new-agent-btn');
    // The second of the three; the browser would focus the first.
    assert.equal(page.focused().id, 'launch-agent-codex');

    page.escape('launch-dialog');

    assert.equal(page.isOpen('launch-dialog'), false);
    assert.equal(page.focused().id, 'new-agent-btn');
});

test('Cancel in the New agent dialog, and a cancelled picker, return focus to its button', async (t) => {
    const replies = [{ ok: true, path: '/w', agents: [] }, { ok: false }];
    const page = await bootTerminals(t, [], { select_install_directory: async () => JSON.stringify(replies.shift()) });
    for (const open of [true, false]) {
        page.$('agent-grid').focus();
        await page.click('new-agent-btn');
        assert.equal(page.isOpen('launch-dialog'), open);
        if (open) await page.click('launch-cancel');
        assert.equal(page.focused().id, 'new-agent-btn');
    }
});

test('Escape closes the New agent dialog while the agent starts, and the status line tells the outcome', async (t) => {
    const page = await bootTerminals(t, []);
    await page.click('new-agent-btn');
    await page.click('launch-run');
    assert.equal(page.focused().id, 'launch-cancel');

    page.escape('launch-dialog');
    assert.equal(page.isOpen('launch-dialog'), false);
    assert.equal(page.focused().id, 'new-agent-btn');

    page.$('search-input').focus();
    t.mock.timers.enable({ apis: ['setTimeout'] });
    page.listeners['launch-done']({ ok: false, handle: null, error: 'tmux failed' });
    assert.equal(page.isOpen('launch-dialog'), false);
    assert.equal(page.focused().id, 'search-input');
    t.mock.timers.tick(100);
    assert.match(page.$('js-status').innerText, /Could not start .*: tmux failed/);
});

test('a failed launch focuses Start in the open New agent dialog', async (t) => {
    const page = await bootTerminals(t, []);
    await page.click('new-agent-btn');
    await page.click('launch-run');

    page.listeners['launch-done']({ ok: false, handle: null, error: 'tmux failed' });

    assert.equal(page.focused().id, 'launch-run');
});

test('closing a launched agent\'s terminal returns focus to New agent…', async (t) => {
    const page = await bootTerminals(t, []);
    await page.click('new-agent-btn');
    await page.click('launch-run');
    page.listeners['terminals-changed']([TERMINAL]);
    page.listeners['launch-done']({ ok: true, handle: 'h1', error: null });

    assert.equal(page.isOpen('launch-dialog'), false);
    assert.ok(page.isOpen('history-modal'));
    assert.equal(page.$('modal-terminal-tab').getAttribute('aria-selected'), 'true');
    page.document.querySelector('.close-btn').click();
    assert.equal(page.focused().id, 'new-agent-btn');
});

test('the End agent dialog starts on Cancel, and Escape returns focus to the menu button', async (t) => {
    const page = await bootTerminals(t, [LINKED]);
    page.listeners['agent-update'](LINKED_EVENT);
    page.openMenu(LINKED_KEY);
    await page.click('card-menu-end');
    assert.equal(page.isOpen('card-menu-modal'), false);
    assert.equal(page.$('end-message').textContent, 'End Claude Code, launched in /w (terminal h1)? This stops the agent and closes its terminal.');
    assert.equal(page.focused().id, 'end-cancel');

    page.escape('end-dialog');

    assert.equal(page.focused(), agents[LINKED_KEY].querySelector('.menu-icon'));
    assert.deepEqual(page.ended, []);
});

test('Escape closes the End agent dialog while the end runs, and a later failure returns focus where it was', async (t) => {
    const page = await bootTerminals(t, [LINKED]);
    page.listeners['agent-update'](LINKED_EVENT);
    page.openMenu(LINKED_KEY);
    await page.click('card-menu-end');
    await page.click('end-run');
    assert.equal(page.focused().id, 'end-cancel');
    page.escape('end-dialog');
    assert.equal(page.isOpen('end-dialog'), false);
    page.$('search-input').focus();

    page.listeners['end-done']({ ok: false, handle: 'h1', error: 'The registry is locked' });

    assert.ok(page.isOpen('end-dialog'));
    assert.equal(page.$('end-error').textContent, 'The registry is locked');
    assert.equal(page.focused().id, 'end-cancel');
    page.escape('end-dialog');
    assert.equal(page.focused().id, 'search-input');
});

for (const [name, list, key] of [['linked card', LINKED, LINKED_KEY], ['placeholder', TERMINAL, PLACEHOLDER_KEY]]) {
    test(`ending the agent of a ${name} leaves focus on something visible`, async (t) => {
        const page = await bootTerminals(t, [list]);
        if (key === LINKED_KEY) page.listeners['agent-update'](LINKED_EVENT);
        page.openMenu(key);
        await page.click('card-menu-end');
        await page.click('end-run');
        page.listeners['terminals-changed']([]);
        assert.ok(page.isOpen('end-dialog'));
        page.listeners['end-done']({ ok: true, handle: 'h1', error: null });

        assert.deepEqual(page.ended, ['h1']);
        assert.equal(page.isOpen('end-dialog'), false);
        const expected = key === LINKED_KEY ? agents[key].querySelector('.menu-icon') : page.$('agent-grid');
        assert.equal(page.focused(), expected);
    });
}

test('focus moves to Close when End agent… is hidden while it has focus', async (t) => {
    const page = await bootTerminals(t, [LINKED]);
    page.listeners['agent-update'](LINKED_EVENT);
    page.openMenu(LINKED_KEY);
    page.$('card-menu-denylist').focus();
    page.listeners['terminals-changed']([]);
    assert.equal(page.focused().id, 'card-menu-denylist');

    page.listeners['terminals-changed']([LINKED]);
    page.$('card-menu-end').focus();
    page.listeners['terminals-changed']([]);

    assert.equal(page.$('card-menu-end').hidden, true);
    assert.equal(page.focused().id, 'card-menu-close');
});

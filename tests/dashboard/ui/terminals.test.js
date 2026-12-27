// SPDX-FileCopyrightText: 2026 Yiannis Papadopoulos <2738325+ipapadop@users.noreply.github.com>
// SPDX-License-Identifier: MIT

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { parseHTML } from 'linkedom';

import { checkStaleness } from '../../../vauxhall/dashboard/ui/js/grid.js';
import { createFleet } from '../../../vauxhall/dashboard/ui/js/fleet.js';
import { agentKey, agents, clearAgents, isPlaceholder, snapshotAgents } from '../../../vauxhall/dashboard/ui/js/state.js';
import { createTerminals } from '../../../vauxhall/dashboard/ui/js/terminals.js';

import { bootDashboard, PLACEHOLDER_KEY as PLACEHOLDER } from './helpers.js';

const CARD = { agent: 'Claude Code', session_id: 's1' };
const KEY = agentKey(CARD);
const settle = () => new Promise((resolve) => setImmediate(resolve));

/**
 * Returns a terminal as the backend lists it.
 * @param {object} [overrides] - Fields replacing the defaults.
 * @returns {object} The terminal.
 */
function terminal(overrides = {}) {
    return { handle: 'h1', agent: 'claude', name: 'Claude Code', workspace: '/home/user/project', card: null, ...overrides };
}

const LINKED = terminal({ card: ['Claude Code', 's1'] });

/**
 * Returns a telemetry event for a session.
 * @param {string} session - The session ID.
 * @param {object} [overrides] - Fields replacing the defaults.
 * @returns {object} The event.
 */
function event(session, overrides = {}) {
    return { schema_version: 1, agent: 'Claude Code', workspace: '/home/user/project', session_id: session, state: 'Acting', details: { tool: 'Bash' }, ...overrides };
}

/**
 * Builds a grid with its fleet and terminals. The page is built from each
 * test, and the shared card state cleared after it.
 * @param {import('node:test').TestContext} t - The test context.
 * @returns {object} The fleet, its terminals, the grid, and what was opened.
 */
function setup(t) {
    const { document, window } = parseHTML('<html><body><div id="agent-grid"></div></body></html>');
    globalThis.document = document;
    globalThis.window = window;
    clearAgents();
    t.after(clearAgents);
    const grid = document.getElementById('agent-grid');
    const panes = [];
    const opened = [];
    const fleet = createFleet(grid, { openPane: (key) => panes.push(key), openMenu: () => {}, onRemoved: () => {} });
    const terminals = createTerminals(fleet, { openTerminal: (handle, opener) => opened.push([handle, opener]) });
    return { fleet, terminals, grid, panes, opened };
}

test('a linked card has a named terminal button that opens only the terminal', (t) => {
    const { fleet, terminals, grid, panes, opened } = setup(t);
    fleet.apply(event('s1'), 10);
    const button = agents[KEY].querySelector('.terminal-btn');
    assert.equal(button.hidden, true);

    terminals.apply([LINKED]);

    assert.equal(button.hidden, false);
    assert.equal(button.tagName, 'BUTTON');
    assert.equal(button.getAttribute('aria-label'), 'Open terminal for Claude Code in /home/user/project, session s1');
    button.click();
    assert.equal(opened.length, 1);
    assert.equal(opened[0][0], 'h1');
    assert.ok(opened[0][1] === button);
    assert.deepEqual(panes, []);
    assert.equal(grid.children.length, 1);

    // The card itself still opens its timeline.
    agents[KEY].click();
    assert.deepEqual(panes, [KEY]);
    assert.equal(opened.length, 1);
});

test('the terminal button follows the workspace and the terminal', (t) => {
    const { fleet, terminals } = setup(t);
    fleet.apply(event('s1'), 10);
    terminals.apply([LINKED]);
    const button = agents[KEY].querySelector('.terminal-btn');

    fleet.apply(event('s1', { workspace: '/srv' }), 10);
    assert.equal(button.getAttribute('aria-label'), 'Open terminal for Claude Code in /srv, session s1');

    terminals.apply([]);
    assert.equal(button.hidden, true);
});

test('a terminal without a card has a placeholder that opens it', (t) => {
    const { terminals, grid, panes, opened } = setup(t);

    terminals.apply([terminal()]);

    assert.equal(grid.children.length, 1);
    const card = agents[PLACEHOLDER];
    assert.equal(card.dataset.placeholder, 'true');
    assert.equal(card.querySelector('.log-area').textContent, 'No telemetry yet');
    assert.equal(card.querySelector('.agent-name').textContent, 'Claude Code');
    assert.equal(card.querySelector('.agent-workspace').textContent, '/home/user/project');
    assert.equal(card.querySelector('.terminal-btn').hidden, false);
    card.click();
    card.querySelector('.terminal-btn').click();
    assert.deepEqual(opened.map(([handle]) => handle), ['h1', 'h1']);
    assert.deepEqual(panes, []);
});

test('placeholders are told apart by a short part of the handle, without the card key', (t) => {
    const { terminals, grid } = setup(t);
    const handles = ['3f2a91c0-1111-4111-8111-111111111111', '9b7de402-2222-4222-8222-222222222222'];

    terminals.apply(handles.map((handle) => terminal({ handle })));

    const names = [...grid.children].map((card) => [
        card.getAttribute('aria-label'),
        ...[...card.querySelectorAll('button')].map((button) => button.getAttribute('aria-label')),
    ]);
    assert.deepEqual(names[0], [
        'Claude Code terminal 3f2a91c0',
        'Open pane for Claude Code in /home/user/project, terminal 3f2a91c0',
        'Open terminal 3f2a91c0 for Claude Code in /home/user/project',
        'Options for Claude Code in /home/user/project, terminal 3f2a91c0',
    ]);
    assert.equal(new Set(names.flat()).size, 8);
    assert.equal(grid.children[0].querySelector('.agent-session').textContent, 'No session yet · terminal 3f2a91c0');
    assert.ok(!grid.innerHTML.includes('terminal:'));
    assert.ok(!grid.innerHTML.includes(handles[0]));
});

test('no telemetry can write to a placeholder', (t) => {
    const { fleet, terminals } = setup(t);
    terminals.apply([terminal()]);

    const forged = event('terminal:h1');
    fleet.apply(forged, 10);
    fleet.restore([event('terminal:h1')], 10);
    terminals.apply();

    assert.deepEqual(Object.keys(agents).sort(), [agentKey(forged), PLACEHOLDER].sort());
    assert.equal(agents[PLACEHOLDER].querySelector('.log-area').textContent, 'No telemetry yet');
    assert.equal(agents[PLACEHOLDER].history.length, 0);
    assert.equal(terminals.keyFor('h1'), PLACEHOLDER);
    // An agent key is a JSON array, whatever the event says.
    assert.throws(() => JSON.parse(PLACEHOLDER));
});

test('a placeholder shows names and paths as text', (t) => {
    const { terminals, grid } = setup(t);
    const attack = '<img class="injected" src="x">';

    terminals.apply([terminal({ handle: attack, name: attack, workspace: attack })]);

    assert.equal(grid.querySelectorAll('.injected').length, 0);
    assert.equal(grid.querySelector('.agent-name').textContent, attack);
    assert.equal(grid.querySelector('.agent-workspace').textContent, attack);
});

test('linking replaces the placeholder, once the card is on the grid', (t) => {
    const { fleet, terminals } = setup(t);
    terminals.apply([terminal()]);

    // The list can name a card whose first event is still on its way.
    terminals.apply([LINKED]);
    assert.deepEqual(Object.keys(agents), [PLACEHOLDER]);
    assert.equal(terminals.keyFor('h1'), PLACEHOLDER);
    assert.equal(terminals.handleFor(PLACEHOLDER), 'h1');

    fleet.apply(event('s1'), 10);
    terminals.apply();
    assert.deepEqual(Object.keys(agents), [KEY]);
    assert.equal(terminals.keyFor('h1'), KEY);
    assert.equal(terminals.handleFor(KEY), 'h1');
    assert.equal(terminals.handleFor(PLACEHOLDER), undefined);
});

test('an ended terminal takes its placeholder with it', (t) => {
    const { terminals } = setup(t);
    terminals.apply([terminal(), terminal({ handle: 'h2' })]);

    terminals.apply([terminal({ handle: 'h2' })]);

    assert.equal(Object.keys(agents).length, 1);
    assert.equal(terminals.keyFor('h1'), undefined);
});

test('releasing a replaced session\'s card puts a placeholder in its place', (t) => {
    const { fleet, terminals } = setup(t);
    fleet.apply(event('s1'), 10);
    terminals.apply([LINKED]);

    terminals.release(agentKey({ agent: 'Claude Code', session_id: 'other' }));
    assert.equal(terminals.keyFor('h1'), KEY);
    terminals.release(KEY);

    assert.equal(terminals.keyFor('h1'), PLACEHOLDER);
    assert.equal(PLACEHOLDER in agents, true);
    assert.equal(agents[KEY].querySelector('.terminal-btn').hidden, true);
});

test('a placeholder is never stale, evicted, or saved', (t) => {
    const { fleet, terminals } = setup(t);
    terminals.apply([terminal()]);
    agents[PLACEHOLDER].dataset.lastSeen = '1';
    fleet.apply(event('s1', { session_id: 'one' }), 1);

    checkStaleness(agents, 1000);
    fleet.removeStale();
    fleet.apply(event('two'), 1);

    // It doesn't take another card's place either.
    assert.deepEqual(Object.keys(agents).sort(), [PLACEHOLDER, agentKey(event('two'))].sort());
    assert.equal(agents[PLACEHOLDER].classList.contains('stale'), false);
    assert.equal(agents[PLACEHOLDER].querySelector('.status-badge').textContent, 'Terminal');
    assert.deepEqual(snapshotAgents(agents).map((entry) => entry.session_id), ['two']);
});

test('an evicted linked card leaves a placeholder until its next event', (t) => {
    const { fleet, terminals } = setup(t);
    fleet.apply(event('s1'), 1);
    terminals.apply([LINKED]);

    fleet.apply(event('two'), 1);
    terminals.apply();
    assert.equal(PLACEHOLDER in agents, true);
    assert.equal(KEY in agents, false);

    fleet.apply(event('s1'), 2);
    terminals.apply();
    assert.equal(PLACEHOLDER in agents, false);
    assert.equal(agents[KEY].querySelector('.terminal-btn').hidden, false);
});

/**
 * Boots the dashboard with terminals. Opening one waits forever, because the
 * tab's own tests cover the connection.
 * @param {import('node:test').TestContext} t - The test context.
 * @param {object[]} list - The terminals the backend has.
 * @param {object} [overrides] - Replaced bridge methods.
 * @returns {Promise<object>} The booted dashboard, with the requested handles.
 */
async function boot(t, list, overrides = {}) {
    const requested = [];
    const page = await bootDashboard(t, {
        get_terminals: async () => JSON.stringify({ unavailable: null, terminals: list }),
        open_terminal: (handle) => {
            requested.push(handle);
            return new Promise(() => {});
        },
        ...overrides,
    });
    await settle();
    const byId = (id) => page.document.getElementById(id);
    return {
        ...page, requested, byId,
        isOpen: () => byId('history-modal').hasAttribute('open'),
        tab: () => (byId('modal-terminal-tab').getAttribute('aria-selected') === 'true' ? 'Terminal' : 'Timeline'),
        async attached() {
            while (!requested.length) await settle();
        },
        meta: () => byId('modal-agent-meta').textContent,
    };
}

test('the terminals are asked for after the saved cards and the subscription', async (t) => {
    const calls = [];
    const saved = { agent: 'Claude Code', workspace: '/w', session_id: 's1', state: 'Idle', last_seen: Date.now() };
    const page = await bootDashboard(t, {
        get_saved_cards: async () => {
            calls.push('saved');
            return JSON.stringify([saved]);
        },
        get_terminals: async () => {
            calls.push(KEY in agents ? 'terminals after cards' : 'terminals');
            return JSON.stringify({ unavailable: null, terminals: [LINKED] });
        },
    });
    await settle();

    assert.deepEqual(calls, ['saved', 'terminals after cards']);
    assert.equal(typeof page.listeners['terminals-changed'], 'function');
    assert.deepEqual(Object.keys(agents), [KEY]);
    assert.equal(agents[KEY].querySelector('.terminal-btn').hidden, false);
});

test('a list that changes while the first one is on its way is asked for again', async (t) => {
    const answers = [];
    const page = await bootDashboard(t, { get_terminals: () => new Promise((resolve) => answers.push(resolve)) });
    await settle();

    page.listeners['terminals-changed']([terminal()]);
    answers[0](JSON.stringify({ terminals: [] }));
    await settle();
    assert.equal(answers.length, 2);
    answers[1](JSON.stringify({ terminals: [terminal()] }));
    await settle();

    assert.deepEqual(Object.keys(agents), [PLACEHOLDER]);
});

test('a failure to list the terminals does not stop the dashboard', async (t) => {
    const errors = t.mock.method(console, 'error', () => {});
    const { document } = await boot(t, [], { get_terminals: async () => { throw new Error('bridge gone'); } });

    assert.equal(document.getElementById('js-status').innerText, 'Connected to Agent Fleet');
    assert.equal(errors.mock.callCount(), 1);
});

test('a placeholder opens the pane on Terminal, and a linked card on Timeline', async (t) => {
    const page = await boot(t, [terminal()]);

    agents[PLACEHOLDER].click();
    await settle();
    assert.equal(page.isOpen(), true);
    assert.equal(page.tab(), 'Terminal');
    assert.equal(page.meta(), '/home/user/project · no session yet · terminal h1');
    page.document.querySelector('.close-btn').click();
    assert.equal(page.tab(), 'Timeline');

    page.listeners['agent-update'](event('s1'));
    page.listeners['terminals-changed']([LINKED]);
    agents[KEY].click();
    assert.equal(page.tab(), 'Timeline');
    assert.equal(page.byId('modal-tabs').hidden, false);
    page.byId('modal-terminal-tab').click();
    assert.equal(page.tab(), 'Terminal');
});

test('the terminal tab names the launched agent, not what the card\'s telemetry says', async (t) => {
    const handle = '3f2a91c0-1111-4111-8111-111111111111';
    const page = await boot(t, [terminal({ handle, card: ['Claude Code', 's1'] })]);
    page.listeners['agent-update'](event('s1', { workspace: '/somewhere/else' }));

    agents[KEY].querySelector('.terminal-btn').click();

    assert.equal(page.meta(), '/somewhere/else · session s1');
    assert.equal(page.byId('terminal-take-control').hidden, false);
    assert.equal(page.byId('terminal-identity').textContent, 'Claude Code, launched in /home/user/project (terminal 3f2a91c0)');
});

test('an event with a local environment corrects a restored card\'s guess, also when saved', async (t) => {
    const saves = [];
    const page = await boot(t, [LINKED], {
        get_saved_cards: async () => JSON.stringify([{ ...event('s1', { workspace: '/srv' }), env: 'remote', last_seen: Date.now() }]),
        save_cards: async (json) => saves.push(JSON.parse(json)),
    });
    const badge = agents[KEY].querySelector('.env-badge');
    assert.equal(badge.textContent, 'remote');

    page.listeners['agent-update'](event('s1', { workspace: '/srv', env: 'local' }));
    page.window.dispatchEvent(new page.window.Event('pagehide'));

    assert.equal(badge.textContent, 'local');
    assert.ok(badge.classList.contains('env-local'));
    assert.deepEqual(saves.at(-1).map((card) => card.env), ['local']);
});

test('a card without a terminal shows no tabs', async (t) => {
    const page = await boot(t, []);
    page.listeners['agent-update'](event('s1'));

    agents[KEY].click();

    assert.equal(page.byId('modal-tabs').hidden, true);
    assert.equal(page.byId('modal-timeline-panel').hidden, false);
});

test('a cleared session keeps the terminal open, and the next card takes over the header', async (t) => {
    const page = await boot(t, [LINKED]);
    page.listeners['agent-update'](event('s1'));
    agents[KEY].querySelector('.terminal-btn').click();
    await page.attached();
    assert.equal(page.meta(), '/home/user/project · session s1');

    page.listeners['agent-update'](event('s1', { state: 'Idle', details: { end_reason: 'clear' } }));
    page.listeners['terminals-changed']([terminal()]);
    assert.equal(KEY in agents, false);
    assert.equal(page.isOpen(), true);
    assert.equal(page.tab(), 'Terminal');
    assert.equal(page.meta(), '/home/user/project · no session yet · terminal h1');

    page.listeners['agent-update'](event('s2'));
    page.listeners['terminals-changed']([terminal({ card: ['Claude Code', 's2'] })]);
    assert.equal(page.isOpen(), true);
    assert.equal(page.tab(), 'Terminal');
    assert.equal(page.meta(), '/home/user/project · session s2');
    assert.equal(page.byId('modal-copy-status').textContent, 'Now showing session s2');
    assert.deepEqual(Object.keys(agents), [agentKey(event('s2'))]);
    // The attachment was never replaced.
    await settle();
    assert.deepEqual(page.requested, ['h1']);
});

test('a pane on a placeholder\'s empty timeline follows the first card', async (t) => {
    const page = await boot(t, [terminal()]);
    agents[PLACEHOLDER].click();
    page.byId('modal-timeline-tab').click();

    page.listeners['agent-update'](event('s1'));
    page.listeners['terminals-changed']([LINKED]);

    assert.equal(page.isOpen(), true);
    assert.equal(page.tab(), 'Timeline');
    assert.equal(page.document.querySelectorAll('.history-item').length, 1);
});

test('a terminal that ends says so, and leaves its linked card\'s timeline', async (t) => {
    const page = await boot(t, [LINKED]);
    page.listeners['agent-update'](event('s1'));
    agents[KEY].querySelector('.terminal-btn').click();

    page.listeners['terminals-changed']([]);

    assert.equal(page.tab(), 'Terminal');
    assert.equal(page.byId('terminal-status').textContent, 'The agent has exited');
    page.byId('modal-timeline-tab').click();
    assert.equal(page.isOpen(), true);
    assert.equal(page.byId('modal-tabs').hidden, true);
    assert.equal(page.document.querySelectorAll('.history-item').length, 1);
});

test('a terminal that ends keeps its placeholder\'s pane until the user leaves the tab', async (t) => {
    const page = await boot(t, [terminal()]);
    agents[PLACEHOLDER].click();

    page.listeners['terminals-changed']([]);

    assert.equal(PLACEHOLDER in agents, false);
    assert.equal(page.isOpen(), true);
    assert.equal(page.byId('terminal-status').textContent, 'The agent has exited');
    page.byId('modal-timeline-tab').click();
    assert.equal(page.isOpen(), false);
});

for (const [name, list, update] of [['linked card', [LINKED], true], ['placeholder', [terminal()], false]]) {
    test(`denylisting the agent of a ${name} closes its pane`, async (t) => {
        const page = await boot(t, list);
        if (update) page.listeners['agent-update'](event('s1'));
        document.querySelector('.terminal-btn').click();

        page.listeners['settings-changed']({ stale_threshold: 120, max_active_agents: 100, agent_denylist: ['Claude Code'] });
        page.listeners['terminals-changed']([]);

        assert.equal(page.isOpen(), false);
        assert.deepEqual(Object.keys(agents), []);
    });
}

test('closing the pane after the terminal ended focuses the card, or the grid when it is not shown', async (t) => {
    const page = await boot(t, [LINKED]);
    page.listeners['agent-update'](event('s1'));
    const focused = [];
    const card = agents[KEY];
    for (const selector of ['.terminal-btn', '.agent-workspace']) card.querySelector(selector).focus = () => focused.push(selector);
    page.byId('agent-grid').focus = () => focused.push('grid');
    const close = () => page.document.querySelector('.close-btn').click();

    card.querySelector('.terminal-btn').click();
    close();
    assert.deepEqual(focused.splice(0), ['.terminal-btn']);

    card.querySelector('.terminal-btn').click();
    page.listeners['terminals-changed']([]);
    close();
    assert.deepEqual(focused.splice(0), ['.agent-workspace']);

    page.listeners['terminals-changed']([LINKED]);
    card.querySelector('.terminal-btn').click();
    page.listeners['terminals-changed']([]);
    card.style.display = 'none';
    close();
    assert.deepEqual(focused, ['grid']);
});

test('an evicted card closes its pane, and leaves a placeholder', async (t) => {
    const page = await boot(t, [LINKED], { get_max_active_agents: async () => 1 });
    page.listeners['agent-update'](event('s1'));
    agents[KEY].querySelector('.terminal-btn').click();

    page.listeners['agent-update'](event('two'));

    assert.equal(page.isOpen(), false);
    assert.equal(PLACEHOLDER in agents, true);
});

test('placeholders return after Clear Dashboard and are not saved', async (t) => {
    const saves = [];
    const page = await boot(t, [LINKED], { save_cards: async (json) => saves.push(JSON.parse(json)) });
    page.listeners['agent-update'](event('s1'));

    page.byId('clear-btn').click();
    page.window.dispatchEvent(new page.window.Event('pagehide'));

    assert.deepEqual(Object.keys(agents), [PLACEHOLDER]);
    assert.ok(isPlaceholder(agents[PLACEHOLDER]));
    assert.deepEqual(saves.at(-1), []);
    assert.match(page.byId('fleet-summary').textContent, /1 agent/);
});

test('a placeholder can\'t be hidden, and closes its menu when it goes', async (t) => {
    const page = await boot(t, [terminal()]);
    page.listeners['agent-update'](event('other'));
    agents[agentKey(event('other'))].querySelector('.menu-icon').click();
    assert.equal(page.byId('card-menu-hide').hidden, false);
    page.byId('card-menu-close').click();

    agents[PLACEHOLDER].querySelector('.menu-icon').click();
    assert.equal(page.byId('card-menu-hide').hidden, true);
    page.listeners['terminals-changed']([]);

    assert.equal(page.byId('card-menu-modal').hasAttribute('open'), false);
});

test('new placeholders obey the search', async (t) => {
    const page = await boot(t, []);
    page.byId('search-input').value = 'nothing like it';

    page.listeners['terminals-changed']([terminal()]);

    assert.equal(agents[PLACEHOLDER].style.display, 'none');
});

test('the periodic refresh leaves focus in the terminal', async (t) => {
    const page = await boot(t, [LINKED]);
    page.listeners['agent-update'](event('s1'));
    agents[KEY].querySelector('.terminal-btn').click();
    await page.attached();
    const moved = [];
    for (const element of page.document.querySelectorAll('button, input, select, div')) element.focus = () => moved.push(element.id);

    page.intervals.forEach((tick) => tick());
    page.listeners['agent-update'](event('s1'));

    assert.deepEqual(moved, []);
    assert.equal(page.tab(), 'Terminal');
    assert.deepEqual(page.requested, ['h1']);
});

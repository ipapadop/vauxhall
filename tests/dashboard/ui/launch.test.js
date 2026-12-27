// SPDX-FileCopyrightText: 2026 Yiannis Papadopoulos <2738325+ipapadop@users.noreply.github.com>
// SPDX-License-Identifier: MIT

import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';

import { Event as DOMEvent, parseHTML } from 'linkedom';

import { initEnd, initLaunch } from '../../../vauxhall/dashboard/ui/js/launch.js';
import { agents } from '../../../vauxhall/dashboard/ui/js/state.js';

import { bootTerminals, CHOSEN, INSTALLABLE as AGENTS, LINKED, LINKED_EVENT, LINKED_KEY, PLACEHOLDER_KEY, settle, TERMINAL } from './helpers.js';

const INDEX = readFileSync(new URL('../../../vauxhall/dashboard/ui/index.html', import.meta.url), 'utf8');
const NO_HOOKS = 'no hooks: no activity will be shown';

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
 * @returns {Promise<object>} The page helpers, the handlers, the opened terminals, and the notices.
 */
async function openLaunch(t, replies = {}, unavailable = null) {
    const page = setup(t, { select_install_directory: CHOSEN, launch_agent: { ok: true }, ...replies });
    const opened = [];
    const notices = [];
    const launch = initLaunch(page.ipc, { openTerminal: (...args) => opened.push(args), notify: (text) => notices.push(text) });
    launch.setUnavailable(unavailable);
    await page.click('new-agent-btn');
    const radios = () => [...page.document.querySelectorAll('#launch-agents input')];
    return {
        ...page, launch, opened, notices, radios,
        choose(key) {
            // linkedom doesn't uncheck the group's other buttons.
            for (const radio of radios()) radio.checked = radio.value === key;
            page.$('launch-agents').dispatchEvent(new Event('change'));
        },
    };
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
    const { isOpen, focused, notices } = await openLaunch(t, { select_install_directory: { ok: false } });

    assert.equal(isOpen('launch-dialog'), false);
    assert.deepEqual(notices, []);
    assert.deepEqual(focused, ['new-agent-btn']);
});

test('a picker error is reported in the status line', async (t) => {
    const errors = t.mock.method(console, 'error', () => {});
    const replies = [{ ok: false, error: 'No picker' }];
    const { isOpen, click, notices } = await openLaunch(t, {
        select_install_directory: () => {
            if (!replies.length) throw new Error('bridge gone');
            return replies.shift();
        },
    });
    assert.equal(isOpen('launch-dialog'), false);
    assert.deepEqual(notices, ['No picker']);

    await click('new-agent-btn');
    assert.deepEqual(notices, ['No picker', 'Could not choose a directory']);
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

test('Start sends the selected agent once and locks the choice until launch-done', async (t) => {
    const { called, choose, click, focused, radios, $ } = await openLaunch(t);
    choose('gemini');

    await click('launch-run');
    await click('launch-run');

    assert.deepEqual(called('launch_agent').map(([payload]) => JSON.parse(payload)), [{ path: '/work/a', agent: 'gemini' }]);
    assert.equal($('launch-outcome').textContent, 'Starting Gemini…');
    for (const control of [$('launch-run'), ...radios()]) assert.equal(control.disabled, true);
    // The focused button is now disabled.
    assert.deepEqual(focused, ['launch-cancel']);
});

test('the dialog can be closed while an agent starts, and shows the launch when opened again', async (t) => {
    const { called, click, escape, focused, isOpen, $ } = await openLaunch(t);
    assert.equal($('launch-cancel').textContent, 'Cancel');
    await click('launch-run');

    assert.equal($('launch-cancel').disabled, false);
    assert.equal($('launch-cancel').textContent, 'Close');
    assert.equal(escape('launch-dialog'), false);
    await click('launch-cancel');
    assert.equal(isOpen('launch-dialog'), false);
    assert.equal(focused.at(-1), 'new-agent-btn');

    await click('new-agent-btn');
    assert.ok(isOpen('launch-dialog'));
    assert.equal($('launch-outcome').textContent, 'Starting Codex…');
    assert.equal(called('select_install_directory').length, 1);
});

for (const [outcome, done, notice] of [
    ['success', { ok: true, handle: 'h9', error: null }, 'Codex has started in /work/a'],
    ['failure', { ok: false, handle: null, error: 'tmux failed' }, 'Could not start Codex in /work/a: tmux failed'],
]) {
    test(`after the dialog is closed, a ${outcome} is reported in the status line`, async (t) => {
        const { launch, opened, notices, click, isOpen, $ } = await openLaunch(t);
        await click('launch-run');
        await click('launch-cancel');

        launch.onDone(done);

        assert.deepEqual(notices, [notice]);
        assert.deepEqual(opened, []);
        assert.equal(isOpen('launch-dialog'), false);
        await click('new-agent-btn');
        assert.equal($('launch-error').textContent, '');
        assert.equal($('launch-run').disabled, false);
        assert.equal($('launch-cancel').textContent, 'Cancel');
    });
}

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

const FIRST = { handle: 'h1', name: 'Codex', workspace: '/w/<b>x</b>', card: null };
const SECOND = { handle: 'h2', agent: 'gemini', name: 'Gemini', workspace: '/other', card: null };

/**
 * Wires the End agent dialog and opens it.
 * @param {import('node:test').TestContext} t - The test context.
 * @param {object} [replies] - Replaced bridge replies.
 * @returns {object} The page helpers, the handlers, the listed handles, the
 *     controls to focus again, and the notices.
 */
function openEndDialog(t, replies = {}) {
    const page = setup(t, { end_agent: { ok: true }, ...replies });
    const restored = [];
    const notices = [];
    const listed = new Set(['h1', 'h2']);
    const end = initEnd(page.ipc, {
        restoreFocus: (opener) => restored.push(opener),
        isListed: (handle) => listed.has(handle),
        notify: (text) => notices.push(text),
    });
    end.open(FIRST, 'menu');
    return { ...page, end, listed, restored, notices };
}

const failed = (handle, error = 'The registry is locked') => ({ ok: false, handle, error });
const ended = (handle) => ({ ok: true, handle, error: null });

test('End agent… asks first', async (t) => {
    const { called, click, isOpen, restored, $ } = openEndDialog(t);

    assert.ok(isOpen('end-dialog'));
    assert.equal($('end-message').textContent, 'End Codex, launched in /w/<b>x</b> (terminal h1)? This stops the agent and closes its terminal.');
    assert.equal($('end-cancel').textContent, 'Cancel');
    await click('end-cancel');
    assert.equal(isOpen('end-dialog'), false);
    assert.deepEqual(restored, ['menu']);
    assert.deepEqual(called('end_agent'), []);
});

test('End agent ends it once, and closes on its own end-done', async (t) => {
    const { end, listed, called, click, isOpen, restored, $ } = openEndDialog(t);

    await click('end-run');
    await click('end-run');

    assert.deepEqual(called('end_agent'), [['h1']]);
    assert.equal($('end-outcome').textContent, 'Ending Codex…');
    assert.equal($('end-run').disabled, true);
    assert.equal($('end-cancel').disabled, false);
    assert.equal($('end-cancel').textContent, 'Close');
    // The terminal leaves the list before end-done, which tells the outcome.
    listed.delete('h1');
    end.onTerminalsChanged();
    end.onDone(ended('other'));
    assert.ok(isOpen('end-dialog'));

    end.onDone(ended('h1'));
    assert.equal(isOpen('end-dialog'), false);
    assert.deepEqual(restored, ['menu']);
});

test('a failed end shows its error and can be tried again', async (t) => {
    const errors = t.mock.method(console, 'error', () => {});
    const replies = [{ ok: true }, { ok: false, error: 'No such terminal' }];
    const { end, click, isOpen, $ } = openEndDialog(t, {
        end_agent: () => {
            if (!replies.length) throw new Error('bridge gone');
            return replies.shift();
        },
    });
    await click('end-run');
    end.onDone(failed('h1'));
    assert.ok(isOpen('end-dialog'));
    assert.equal($('end-error').textContent, 'The registry is locked');
    assert.equal($('end-outcome').textContent, '');
    assert.equal($('end-run').disabled, false);
    assert.equal($('end-cancel').textContent, 'Cancel');

    await click('end-run');
    assert.equal($('end-error').textContent, 'No such terminal');
    await click('end-run');
    assert.equal($('end-error').textContent, 'Could not end the agent');
    assert.equal(errors.mock.callCount(), 1);

    end.open(SECOND, 'other menu');
    assert.equal($('end-error').textContent, '');
});

test('an end goes on after its dialog closes, and a second one stays blocked', async (t) => {
    const { end, called, click, isOpen, notices, $ } = openEndDialog(t);
    await click('end-run');
    await click('end-cancel');
    assert.equal(isOpen('end-dialog'), false);

    end.open(FIRST, 'menu');
    assert.equal($('end-outcome').textContent, 'Ending Codex…');
    assert.equal($('end-run').disabled, true);
    await click('end-run');
    assert.deepEqual(called('end_agent'), [['h1']]);
    await click('end-cancel');

    end.onDone(ended('h1'));
    assert.equal(isOpen('end-dialog'), false);
    assert.deepEqual(notices, []);
    end.open(FIRST, 'menu');
    assert.equal($('end-run').disabled, false);
});

test('an end that fails after its dialog closed opens it again with the error', async (t) => {
    const { end, click, isOpen, notices, restored, $ } = openEndDialog(t);
    await click('end-run');
    await click('end-cancel');

    end.onDone(failed('h1'));

    assert.ok(isOpen('end-dialog'));
    assert.match($('end-message').textContent, /^End Codex, /);
    assert.equal($('end-error').textContent, 'The registry is locked');
    assert.equal($('end-run').disabled, false);
    assert.deepEqual(notices, []);
    await click('end-cancel');
    assert.deepEqual(restored, ['menu', 'menu']);
});

test('a refusal after the dialog closed opens it again too', async (t) => {
    let reply;
    const { click, isOpen, $ } = openEndDialog(t, { end_agent: () => new Promise((resolve) => { reply = resolve; }) });
    await click('end-run');
    await click('end-cancel');

    reply({ ok: false, error: 'No such terminal' });
    await settle();

    assert.ok(isOpen('end-dialog'));
    assert.equal($('end-error').textContent, 'No such terminal');
});

test('an end that fails while another dialog is open is reported in the status line', async (t) => {
    const { end, click, isOpen, notices, $ } = openEndDialog(t);
    await click('end-run');
    await click('end-cancel');
    $('settings-dialog').setAttribute('open', '');

    end.onDone(failed('h1'));

    assert.equal(isOpen('end-dialog'), false);
    assert.deepEqual(notices, ['Could not end Codex, launched in /w/<b>x</b> (terminal h1): The registry is locked']);
});

test('ends of two agents keep their outcomes apart', async (t) => {
    const { end, called, click, isOpen, notices, $ } = openEndDialog(t);
    await click('end-run');
    await click('end-cancel');
    end.open(SECOND, 'other menu');
    assert.equal($('end-run').disabled, false);
    assert.equal($('end-outcome').textContent, '');
    await click('end-run');
    assert.deepEqual(called('end_agent'), [['h1'], ['h2']]);

    end.onDone(failed('h1'));
    assert.deepEqual(notices, ['Could not end Codex, launched in /w/<b>x</b> (terminal h1): The registry is locked']);
    assert.match($('end-message').textContent, /^End Gemini, /);
    assert.equal($('end-error').textContent, '');
    assert.equal($('end-outcome').textContent, 'Ending Gemini…');

    end.onDone(ended('h2'));
    assert.equal(isOpen('end-dialog'), false);
});

test('a failed end of a terminal that has left the list is reported in the status line', async (t) => {
    const { end, listed, click, isOpen, notices } = openEndDialog(t);
    await click('end-run');
    listed.delete('h1');
    end.onTerminalsChanged();

    end.onDone(failed('h1'));

    // The next change would close a question about a terminal that has gone.
    assert.equal(isOpen('end-dialog'), false);
    assert.equal(notices.length, 1);
});

test('the question goes when the agent exits by itself', (t) => {
    const { end, listed, isOpen } = openEndDialog(t);

    end.onTerminalsChanged();
    assert.ok(isOpen('end-dialog'));
    listed.delete('h1');
    end.onTerminalsChanged();
    assert.equal(isOpen('end-dialog'), false);
});

test('the menu offers End agent… only on cards with a terminal', async (t) => {
    const { listeners, openMenu, $ } = await bootTerminals(t, []);
    listeners['agent-update'](LINKED_EVENT);
    openMenu(LINKED_KEY);
    assert.equal($('card-menu-end').hidden, true);

    // A link or an exit while the menu is open shows in it.
    listeners['terminals-changed']([LINKED]);
    assert.equal($('card-menu-end').hidden, false);
    listeners['terminals-changed']([]);
    assert.equal($('card-menu-end').hidden, true);
});

test('the End agent dialog names the launched agent, not what the card\'s telemetry says', async (t) => {
    const handle = '3f2a91c0-1111-4111-8111-111111111111';
    const { ended, listeners, click, openMenu, $ } = await bootTerminals(t, [{ ...LINKED, handle }]);
    listeners['agent-update']({ ...LINKED_EVENT, workspace: '/somewhere/else' });

    openMenu(LINKED_KEY);
    await click('card-menu-end');

    assert.equal($('end-message').textContent, 'End Claude Code, launched in /w (terminal 3f2a91c0)? This stops the agent and closes its terminal.');
    await click('end-run');
    assert.deepEqual(ended, [handle]);
});

test('the End agent dialog closes when its agent exits by itself', async (t) => {
    const { listeners, isOpen, openMenu, $ } = await bootTerminals(t, [TERMINAL]);
    openMenu(PLACEHOLDER_KEY);
    $('card-menu-end').click();

    listeners['terminals-changed']([]);

    assert.equal(isOpen('end-dialog'), false);
});

test('the reason why terminals are unavailable reaches the dialog', async (t) => {
    const { isOpen, $ } = await bootTerminals(t, [], {
        get_terminals: async () => JSON.stringify({ unavailable: 'Terminals need tmux', terminals: [] }),
    });

    $('new-agent-btn').click();

    assert.ok(isOpen('launch-dialog'));
    assert.equal($('launch-error').textContent, 'Terminals need tmux');
});

test('a launched agent whose terminal is not listed is reported beside the connection status', async (t) => {
    const page = await bootTerminals(t, []);
    t.mock.timers.enable({ apis: ['setTimeout'] });
    page.$('new-agent-btn').click();
    await settle();
    page.$('launch-run').click();
    await settle();

    page.listeners['launch-done']({ ok: true, handle: 'h1', error: null });
    t.mock.timers.tick(100);

    assert.equal(page.isOpen('launch-dialog'), false);
    assert.equal(page.isOpen('history-modal'), false);
    assert.equal(page.$('js-status').innerText, 'Connected to Agent Fleet · The agent started, but its terminal is not available');
});

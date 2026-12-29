// SPDX-FileCopyrightText: 2026 Yiannis Papadopoulos <2738325+ipapadop@users.noreply.github.com>
// SPDX-License-Identifier: MIT

import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';

import { importXterm } from '../../../vauxhall/dashboard/ui/js/terminal.js';
// xterm.js reads the browser's globals while it loads, and another test's
// window is too small for that. Loaded here, before any test runs, it stays.
import '../../../vauxhall/dashboard/ui/vendor/xterm.js';

const ROOT = new URL('../../../', import.meta.url);

for (const [copy, original] of [
    ['xterm.js', '@xterm/xterm/lib/xterm.mjs'],
    ['xterm.css', '@xterm/xterm/css/xterm.css'],
    ['LICENSE.xterm', '@xterm/xterm/LICENSE'],
    ['addon-fit.js', '@xterm/addon-fit/lib/addon-fit.mjs'],
    ['LICENSE.addon-fit', '@xterm/addon-fit/LICENSE'],
]) {
    test(`the bundled ${copy} is the installed package's file`, () => {
        const bundled = readFileSync(new URL(`vauxhall/dashboard/ui/vendor/${copy}`, ROOT));
        const installed = readFileSync(new URL(`node_modules/${original}`, ROOT));

        // A boolean, since a failing comparison would print both files.
        assert.ok(bundled.equals(installed), `copy node_modules/${original} to ui/vendor/${copy} again`);
    });
}

test('the bundled xterm.js still has the private names that terminal.js replaces', () => {
    const source = readFileSync(new URL('vauxhall/dashboard/ui/vendor/xterm.js', ROOT), 'utf8');

    for (const name of ['._core=', '_renderService=', '_renderer=', '._rowFactory=', '_addStyle(t,e){t.setAttribute("style",']) {
        assert.ok(source.includes(name), `${name} is gone: check openStyled in terminal.js`);
    }
});

test('the bundled modules export what the terminal tab uses', async () => {
    const { Terminal, FitAddon } = await importXterm();

    assert.equal(typeof Terminal, 'function');
    assert.equal(typeof FitAddon, 'function');
});

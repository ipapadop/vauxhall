// SPDX-FileCopyrightText: 2026 Yiannis Papadopoulos <2738325+ipapadop@users.noreply.github.com>
// SPDX-License-Identifier: MIT

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { parseHTML } from 'linkedom';

import { closeDialog, openDialog } from '../../../vauxhall/dashboard/ui/js/dialog.js';
import { createStatusLine } from '../../../vauxhall/dashboard/ui/js/status.js';

/**
 * Builds a status line beside a dialog, with a controlled clock.
 * @param {import('node:test').TestContext} t - The test context.
 * @returns {object} The status line, its dialog, and what it shows.
 */
function setup(t) {
    const { document, window } = parseHTML('<html><body><p id="status">Connecting...</p><dialog></dialog></body></html>');
    const saved = { document: globalThis.document, window: globalThis.window };
    Object.assign(globalThis, { document, window });
    t.after(() => Object.assign(globalThis, saved));
    t.mock.timers.enable({ apis: ['setTimeout'] });
    const element = document.getElementById('status');
    // linkedom exposes innerText as a getter.
    Object.defineProperty(element, 'innerText', { value: element.textContent, writable: true });
    return { line: createStatusLine(element), dialog: document.querySelector('dialog'), text: () => element.innerText };
}

test('a notice shows beside the connection status, which can change, and then goes', (t) => {
    const { line, text } = setup(t);
    line.notify('Failed');
    t.mock.timers.tick(100);
    assert.equal(text(), 'Connecting... · Failed');

    line.setConnection('Disconnected');
    assert.equal(text(), 'Disconnected · Failed');

    t.mock.timers.tick(30000);
    assert.equal(text(), 'Disconnected');
});

test('a notice behind a dialog stays until the dialog closes, and is then announced again', (t) => {
    const { line, dialog, text } = setup(t);
    openDialog(dialog);
    line.notify('First');
    line.notify('Second');
    t.mock.timers.tick(60000);
    assert.equal(text(), 'Connecting... · First · Second');

    closeDialog(dialog);
    assert.equal(text(), 'Connecting...');
    t.mock.timers.tick(100);
    assert.equal(text(), 'Connecting... · First · Second');
    t.mock.timers.tick(30000);
    assert.equal(text(), 'Connecting...');
});

test('a notice that was announced is replaced, and not repeated when a dialog closes', (t) => {
    const { line, dialog, text } = setup(t);
    line.notify('First');
    t.mock.timers.tick(100);
    openDialog(dialog);
    closeDialog(dialog);
    assert.equal(text(), 'Connecting... · First');

    line.notify('Second');
    t.mock.timers.tick(100);
    assert.equal(text(), 'Connecting... · Second');
});

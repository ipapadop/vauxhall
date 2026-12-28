/**
 * SPDX-FileCopyrightText: 2026 Yiannis Papadopoulos <2738325+ipapadop@users.noreply.github.com>
 * SPDX-License-Identifier: MIT
 */

/**
 * @file status.js
 * @description The header's status line: the connection status and passing notices.
 */

import { isAnyDialogOpen } from './dialog.js';

// How long a notice stays once nothing covers it.
const NOTICE_MS = 30000;
// Screen readers miss a change made while a closing dialog still covers the line.
const ANNOUNCE_DELAY_MS = 100;

/**
 * Creates the status line's operations. A notice shows after the connection
 * status. An open dialog hides the line from screen readers, so a notice made
 * meanwhile stays, and is announced again when the dialog closes.
 * @param {HTMLElement | null} element - The status line, a live region.
 * @returns {{setConnection: (text: string) => void, notify: (text: string) => void}}
 *     The functions that change the connection status and show a notice.
 */
export function createStatusLine(element) {
    let connection = element?.textContent ?? '';
    let notice = '';
    let unheard = false;
    let timer;

    const render = (text) => {
        if (element) element.innerText = [connection, text].filter(Boolean).join(' · ');
    };
    const show = () => {
        unheard = isAnyDialogOpen();
        render(notice);
        if (unheard) return;
        timer = setTimeout(() => {
            notice = '';
            render(notice);
        }, NOTICE_MS);
    };
    const announce = () => {
        clearTimeout(timer);
        if (isAnyDialogOpen()) {
            show();
            return;
        }
        render('');
        timer = setTimeout(show, ANNOUNCE_DELAY_MS);
    };

    for (const dialog of document.querySelectorAll('dialog')) {
        dialog.addEventListener('close', () => { if (unheard) announce(); });
    }

    return {
        setConnection(text) {
            connection = text;
            render(notice);
        },
        notify(text) {
            notice = unheard ? `${notice} · ${text}` : text;
            unheard = true;
            announce();
        },
    };
}

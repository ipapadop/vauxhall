/**
 * SPDX-FileCopyrightText: 2026 Yiannis Papadopoulos <2738325+ipapadop@users.noreply.github.com>
 * SPDX-License-Identifier: MIT
 */

/**
 * @file terminals.js
 * @description Matches the launched terminals to the grid's cards.
 */

import { showTerminalButton } from './card.js';
import { agentKey, agents, isPlaceholder } from './state.js';

/**
 * Returns the key of the card a terminal is linked to.
 * @param {object} terminal - The terminal, as the backend lists it.
 * @returns {string | null} The key, or `null` without a link.
 */
const linkedKey = ({ card }) => (card ? agentKey({ agent: card[0], session_id: card[1] }) : null);

/**
 * Returns the key of the card that stands in for a terminal's missing one.
 * @param {object} terminal - The terminal, as the backend lists it.
 * @returns {string} The key.
 */
const placeholderKey = ({ name, handle }) => agentKey({ agent: name, session_id: `terminal:${handle}` });

/**
 * Keeps one card on the grid for each launched terminal: the linked card, or
 * a placeholder while that card is missing.
 * @param {object} fleet - The card operations, from `createFleet`.
 * @param {object} callbacks - What the cards' controls do.
 * @param {(handle: string, opener: HTMLElement) => void} callbacks.openTerminal -
 *   Opens a terminal; `opener` is the control to focus again.
 * @returns {object} The terminals' operations.
 */
export function createTerminals(fleet, { openTerminal }) {
    let terminals = [];

    const keyOf = (terminal) => {
        const key = linkedKey(terminal);
        return key !== null && agents[key] ? key : placeholderKey(terminal);
    };

    /**
     * Updates the placeholders and terminal buttons. Call it after the
     * terminals change, and after cards are added or removed.
     * @param {object[]} [list] - The new terminals.
     */
    const apply = (list = terminals) => {
        terminals = list;
        const handles = new Map(terminals.map((terminal) => [keyOf(terminal), terminal]));
        for (const [key, card] of Object.entries(agents)) {
            const terminal = handles.get(key);
            if (!terminal && isPlaceholder(card)) fleet.removePlaceholder(key);
            else showTerminalButton(card, terminal ? (opener) => openTerminal(terminal.handle, opener) : null);
        }
        for (const [key, { name, handle, workspace }] of handles) {
            if (!agents[key]) fleet.addPlaceholder(key, { agent: name, workspace, handle }, (opener) => openTerminal(handle, opener));
        }
    };

    return {
        apply,

        /**
         * Returns the terminal of a card.
         * @param {string} key - The card's key.
         * @returns {string | undefined} The terminal's handle.
         */
        handleFor: (key) => terminals.find((terminal) => keyOf(terminal) === key)?.handle,

        /**
         * Returns the card that stands for a terminal.
         * @param {string} handle - The terminal's handle.
         * @returns {string | undefined} The card's key.
         */
        keyFor(handle) {
            const terminal = terminals.find((candidate) => candidate.handle === handle);
            return terminal && keyOf(terminal);
        },

        /**
         * Unlinks the terminal of a session that the agent replaced, before
         * its card goes. The backend's list says so only after that event.
         * @param {string} key - The card's key.
         */
        release(key) {
            apply(terminals.map((terminal) => (linkedKey(terminal) === key ? { ...terminal, card: null } : terminal)));
        },
    };
}

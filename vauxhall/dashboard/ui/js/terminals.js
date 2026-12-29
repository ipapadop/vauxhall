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
 * No telemetry has it, because `agentKey` returns a JSON array.
 * @param {object} terminal - The terminal, as the backend lists it.
 * @returns {string} The key.
 */
const placeholderKey = ({ handle }) => `terminal:${handle}`;

/**
 * Names the agent that Vauxhall launched in a terminal. Show this where the
 * user acts on the terminal, not what its card says: anyone who can publish to
 * the broker can link a terminal to a card of their choice.
 * @param {object} terminal - The terminal, as the backend lists it.
 * @returns {string} The agent, its directory, and the start of the handle.
 */
export const describeTerminal = ({ name, workspace, handle }) => `${name}, launched in ${workspace} (terminal ${handle.slice(0, 8)})`;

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

    const get = (handle) => terminals.find((terminal) => terminal.handle === handle);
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
         * Returns a terminal as the backend lists it.
         * @param {string} [handle] - The terminal's handle.
         * @returns {object | undefined} The terminal.
         */
        get,

        /**
         * Returns the card that stands for a terminal.
         * @param {string} handle - The terminal's handle.
         * @returns {string | undefined} The card's key.
         */
        keyFor(handle) {
            const terminal = get(handle);
            return terminal && keyOf(terminal);
        },

        /**
         * Unlinks the terminal of a session that the agent replaced, before
         * its card goes. The backend's list says so only after that event. Call
         * `apply` to update the cards.
         * @param {string} key - The card's key.
         */
        release(key) {
            terminals = terminals.map((terminal) => (linkedKey(terminal) === key ? { ...terminal, card: null } : terminal));
        },
    };
}

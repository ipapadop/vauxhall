/**
 * SPDX-FileCopyrightText: 2026 Yiannis Papadopoulos <2738325+ipapadop@users.noreply.github.com>
 * SPDX-License-Identifier: MIT
 */

/**
 * @file launch.js
 * @description The New agent and End agent dialogs.
 */

import { closeDialog, isAnyDialogOpen, isOpen, onClosed, openDialog } from './dialog.js';
import { element } from './dom.js';
import { request } from './ipc.js';
import { describeTerminal } from './terminals.js';

/**
 * Finds a dialog's elements.
 * @param {string} prefix - What their IDs start with.
 * @param {string[]} names - The rest of each ID.
 * @returns {Object<string, HTMLElement> | null} The elements by name, or
 *     `null` when one is missing.
 */
function findParts(prefix, names) {
    const parts = Object.fromEntries(names.map((name) => [name, document.getElementById(`${prefix}-${name}`)]));
    return Object.values(parts).every(Boolean) ? parts : null;
}

/**
 * Describes an agent's hooks in the directory.
 * @param {object} agent - A `detect_agents` entry.
 * @returns {string} The agent's label.
 */
function agentLabel({ name, installed, error }) {
    if (error) return `${name} — ${error}`;
    return installed ? name : `${name} — no hooks: no activity will be shown`;
}

/**
 * Wires the New agent button and dialog. A launch can wait long for the
 * registry, so the dialog can be closed while it runs.
 * @param {object} ipc - The DashboardIPC bridge.
 * @param {object} callbacks - What the dialog leads to.
 * @param {(handle: string, opener: HTMLElement) => void} callbacks.openTerminal -
 *   Opens the new terminal; `opener` is the control to focus again.
 * @param {(text: string) => void} callbacks.notify - Reports a picker error,
 *   or the outcome of a launch, outside the dialog.
 * @returns {{onDone: Function, setUnavailable: Function} | null} The handler
 *     for the `launch-done` event and the setter of the reason why terminals
 *     are unavailable, or `null` without the bridge or markup.
 */
export function initLaunch(ipc, { openTerminal, notify }) {
    const button = document.getElementById('new-agent-btn');
    const parts = findParts('launch', ['dialog', 'choices', 'path', 'agents', 'error', 'outcome', 'cancel', 'run']);
    if (!ipc?.select_install_directory || !ipc.launch_agent || !button || !parts) return null;
    const { dialog, choices, path: pathText, agents: list, error, outcome, cancel, run } = parts;

    let unavailable = null;
    let agents = [];
    let choosing = false;
    // The launch whose outcome is awaited.
    let running = null;

    const radios = () => [...list.querySelectorAll('input')];
    const selected = () => radios().find((radio) => radio.checked);
    const refreshControls = () => {
        for (const radio of radios()) radio.disabled = Boolean(running);
        run.disabled = Boolean(running || unavailable || !selected());
        cancel.textContent = running ? 'Close' : 'Cancel';
        outcome.textContent = running ? `Starting ${running.name}…` : '';
    };

    const renderAgents = () => {
        for (const row of list.querySelectorAll('.launch-agent')) row.remove();
        const initial = agents.find((agent) => agent.installed) ?? agents.find((agent) => agent.detected) ?? agents[0];
        for (const agent of agents) {
            const row = element('div', 'launch-agent');
            const radio = element('input');
            radio.type = 'radio';
            radio.name = 'launch-agent';
            radio.id = `launch-agent-${agent.agent}`;
            radio.value = agent.agent;
            radio.checked = agent === initial;
            const label = element('label', '', agentLabel(agent));
            label.setAttribute('for', radio.id);
            row.append(radio, label);
            list.append(row);
        }
    };

    /**
     * Ends the wait for a launch. Its outcome goes to the status line once the
     * user has closed the dialog.
     * @param {{ok: boolean, handle?: string, error?: string}} result - The outcome.
     */
    const finish = ({ ok, handle, error: failure }) => {
        const { name, path } = running;
        running = null;
        refreshControls();
        if (!isOpen(dialog)) {
            notify(ok ? `${name} has started in ${path}` : `Could not start ${name} in ${path}: ${failure}`);
            return;
        }
        if (ok) {
            closeDialog(dialog);
            openTerminal(handle, button);
            return;
        }
        error.textContent = failure;
        run.focus();
    };

    const show = () => {
        error.textContent = '';
        choices.hidden = Boolean(unavailable);
        refreshControls();
        openDialog(dialog);
        // Set once the alert is shown, so it is announced.
        if (unavailable) error.textContent = unavailable;
        // The browser focuses the first radio button, selected or not.
        else selected()?.focus();
    };

    button.addEventListener('click', async () => {
        if (running || unavailable) {
            show();
            return;
        }
        if (choosing) return;
        choosing = true;
        const result = await request(() => ipc.select_install_directory(), 'Could not choose a directory');
        choosing = false;
        if (!result.ok) {
            if (result.error) notify(result.error);
            button.focus();
            return;
        }
        pathText.textContent = result.path;
        agents = result.agents;
        renderAgents();
        show();
    });
    cancel.addEventListener('click', () => closeDialog(dialog));
    list.addEventListener('change', refreshControls);
    onClosed(dialog, () => button.focus());

    run.addEventListener('click', async () => {
        const agent = agents.find((candidate) => candidate.agent === selected()?.value);
        if (running || unavailable || !agent) return;
        const path = pathText.textContent;
        const started = { path, name: agent.name };
        running = started;
        error.textContent = '';
        refreshControls();
        // The focused button is now disabled.
        cancel.focus();
        const result = await request(() => ipc.launch_agent(JSON.stringify({ path, agent: agent.agent })), 'The agent could not start');
        // On success, launch-done ends the launch; it may arrive before this reply.
        if (!result.ok && running === started) finish(result);
    });

    return {
        onDone: (result) => { if (running) finish(result); },
        setUnavailable: (reason) => { unavailable = reason; },
    };
}

/**
 * Wires the End agent dialog. An end can wait long for the registry, so the
 * dialog can be closed while it runs.
 * @param {object} ipc - The DashboardIPC bridge.
 * @param {object} callbacks - What the dialog needs from the page.
 * @param {(opener: HTMLElement) => void} callbacks.restoreFocus - Moves focus
 *   to the control that opened the dialog, or near it when it has gone.
 * @param {(handle: string) => boolean} callbacks.isListed - Whether a terminal exists.
 * @param {(text: string) => void} callbacks.notify - Reports a failure when
 *   the dialog can't show it.
 * @returns {{open: Function, onDone: Function, onTerminalsChanged: Function} | null}
 *     The function that asks about an agent, and the handlers for the
 *     `end-done` event and a changed list of terminals, or `null` without the
 *     bridge or markup.
 */
export function initEnd(ipc, { restoreFocus, isListed, notify }) {
    const parts = findParts('end', ['dialog', 'message', 'error', 'outcome', 'cancel', 'run']);
    if (!ipc?.end_agent || !parts) return null;
    const { dialog, message, error, outcome, cancel, run } = parts;

    // The terminal asked about, with the control to focus again as `opener`.
    let target = null;
    // The terminals whose agents are being ended, by handle.
    const running = new Map();

    const refresh = () => {
        const isRunning = running.has(target.handle);
        run.disabled = isRunning;
        cancel.textContent = isRunning ? 'Close' : 'Cancel';
        outcome.textContent = isRunning ? `Ending ${target.name}…` : '';
    };

    const show = (agent, failure = '') => {
        target = agent;
        message.textContent = `End ${describeTerminal(agent)}? This stops the agent and closes its terminal.`;
        error.textContent = '';
        refresh();
        openDialog(dialog);
        // Set once the alert is shown, so it is announced.
        error.textContent = failure;
        cancel.focus();
    };

    const finish = (agent, { ok, error: failure }) => {
        running.delete(agent.handle);
        const isShown = isOpen(dialog) && target.handle === agent.handle;
        const listed = isListed(agent.handle);
        if (!ok && listed && isShown) {
            show(target, failure);
            return;
        }
        if (isShown) closeDialog(dialog);
        if (ok) return;
        if (!listed || isAnyDialogOpen()) {
            notify(`Could not end ${describeTerminal(agent)}: ${failure}`);
            return;
        }
        // The user has moved on, so focus returns to where it is now.
        const active = document.activeElement;
        show({ ...agent, opener: active && active !== document.body ? active : agent.opener }, failure);
    };

    cancel.addEventListener('click', () => closeDialog(dialog));
    onClosed(dialog, () => restoreFocus(target.opener));

    run.addEventListener('click', async () => {
        const agent = target;
        if (running.has(agent.handle)) return;
        running.set(agent.handle, agent);
        error.textContent = '';
        refresh();
        // The focused button is now disabled.
        cancel.focus();
        const result = await request(() => ipc.end_agent(agent.handle), 'Could not end the agent');
        // On success, end-done tells the outcome. A refusal has none.
        if (!result.ok && running.get(agent.handle) === agent) finish(agent, result);
    });

    return {
        /**
         * Asks whether to end an agent, or shows that it is being ended.
         * @param {object} terminal - The agent's terminal, as the backend lists it.
         * @param {HTMLElement} opener - The control to focus again.
         */
        open: (terminal, opener) => show({ ...terminal, opener }),
        onDone: (result) => {
            const agent = running.get(result.handle);
            if (agent) finish(agent, result);
        },
        /** Closes the question about an agent that has exited by itself. */
        onTerminalsChanged() {
            if (isOpen(dialog) && !running.has(target.handle) && !isListed(target.handle)) closeDialog(dialog);
        },
    };
}

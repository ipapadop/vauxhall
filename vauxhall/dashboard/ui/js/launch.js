/**
 * SPDX-FileCopyrightText: 2026 Yiannis Papadopoulos <2738325+ipapadop@users.noreply.github.com>
 * SPDX-License-Identifier: MIT
 */

/**
 * @file launch.js
 * @description The New agent and End agent dialogs.
 */

import { closeDialog, openDialog } from './dialog.js';
import { element } from './dom.js';

const isOpen = (dialog) => dialog.hasAttribute('open');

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
 * Keeps a dialog open while its request runs, so the outcome has a place to
 * show. Chromium can let a repeated Escape through despite preventDefault, so
 * a close during a request opens the dialog again.
 * @param {HTMLDialogElement} dialog - The dialog.
 * @param {() => boolean} isRunning - Whether a request runs.
 * @param {() => void} onClosed - Called when the dialog has closed.
 */
function holdWhileRunning(dialog, isRunning, onClosed) {
    dialog.addEventListener('cancel', (event) => { if (isRunning()) event.preventDefault(); });
    dialog.addEventListener('close', () => {
        if (isRunning()) openDialog(dialog);
        // The event is queued, so an outcome may have opened the dialog again.
        else if (!isOpen(dialog)) onClosed();
    });
}

/**
 * Sends a request to the bridge.
 * @param {() => Promise<string>} send - Calls the bridge.
 * @param {string} failure - The error to show when the call itself fails.
 * @returns {Promise<{ok: boolean, error?: string}>} The reply.
 */
async function request(send, failure) {
    try {
        return JSON.parse(await send());
    } catch (err) {
        console.error(`${failure}:`, err);
        return { ok: false, error: failure };
    }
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
 * Wires the New agent button and dialog.
 * @param {object} ipc - The DashboardIPC bridge.
 * @param {object} callbacks - What the dialog leads to.
 * @param {(handle: string, opener: HTMLElement) => void} callbacks.openTerminal -
 *   Opens the new terminal; `opener` is the control to focus again.
 * @returns {{onDone: Function, setUnavailable: Function} | null} The handler
 *     for the `launch-done` event and the setter of the reason why terminals
 *     are unavailable, or `null` without the bridge or markup.
 */
export function initLaunch(ipc, { openTerminal }) {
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
        cancel.disabled = Boolean(running);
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

    const finish = (failure) => {
        running = null;
        outcome.textContent = '';
        refreshControls();
        if (failure === null) {
            closeDialog(dialog);
            return;
        }
        openDialog(dialog);
        error.textContent = failure;
        run.focus();
    };

    const show = () => {
        outcome.textContent = '';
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
            if (running) openDialog(dialog);
            else show();
            return;
        }
        if (choosing) return;
        choosing = true;
        const result = await request(() => ipc.select_install_directory(), 'Could not choose a directory');
        choosing = false;
        if (!result.ok) {
            const status = document.getElementById('js-status');
            if (result.error && status) status.textContent = result.error;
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
    holdWhileRunning(dialog, () => Boolean(running), () => button.focus());

    run.addEventListener('click', async () => {
        const agent = agents.find((candidate) => candidate.agent === selected()?.value);
        if (running || unavailable || !agent) return;
        const launch = { path: pathText.textContent, agent: agent.agent };
        running = launch;
        error.textContent = '';
        outcome.textContent = `Starting ${agent.name}…`;
        refreshControls();
        const result = await request(() => ipc.launch_agent(JSON.stringify(launch)), 'The agent could not start');
        // On success, launch-done ends the launch; it may arrive before this reply.
        if (!result.ok && running === launch) finish(result.error);
    });

    return {
        onDone: ({ ok, handle, error: failure }) => {
            if (!running) return;
            finish(ok ? null : failure);
            if (ok) openTerminal(handle, button);
        },
        setUnavailable: (reason) => { unavailable = reason; },
    };
}

/**
 * Wires the End agent dialog.
 * @param {object} ipc - The DashboardIPC bridge.
 * @param {object} callbacks - What the dialog leads to.
 * @param {(opener: HTMLElement) => void} callbacks.restoreFocus - Moves focus
 *   to the control that opened the dialog, or near it when it has gone.
 * @returns {{open: Function, onDone: Function, onTerminalsChanged: Function} | null}
 *     The function that asks about an agent, and the handlers for the
 *     `end-done` event and a changed list of terminals, or `null` without the
 *     bridge or markup.
 */
export function initEnd(ipc, { restoreFocus }) {
    const parts = findParts('end', ['dialog', 'message', 'error', 'outcome', 'cancel', 'run']);
    if (!ipc?.end_agent || !parts) return null;
    const { dialog, message, error, outcome, cancel, run } = parts;

    // The agent asked about: its handle, name, workspace, and opener.
    let target = null;
    let running = false;

    const setRunning = (value) => {
        running = value;
        run.disabled = value;
        cancel.disabled = value;
        outcome.textContent = value ? `Ending ${target.agent}…` : '';
    };

    const fail = (failure) => {
        setRunning(false);
        openDialog(dialog);
        error.textContent = failure;
        cancel.focus();
    };

    cancel.addEventListener('click', () => closeDialog(dialog));
    holdWhileRunning(dialog, () => running, () => restoreFocus(target.opener));

    run.addEventListener('click', async () => {
        if (running) return;
        const { handle } = target;
        error.textContent = '';
        setRunning(true);
        const result = await request(() => ipc.end_agent(handle), 'Could not end the agent');
        // On success, end-done tells the outcome. A refusal has none.
        if (!result.ok) fail(result.error);
    });

    return {
        /**
         * Asks whether to end an agent.
         * @param {{handle: string, agent: string, workspace: string, opener: HTMLElement}} agent -
         *   The agent, and the control to focus again.
         */
        open(agent) {
            target = agent;
            error.textContent = '';
            message.textContent = `End ${agent.agent} in ${agent.workspace}? This stops the agent and closes its terminal.`;
            openDialog(dialog);
            cancel.focus();
        },
        onDone: ({ ok, handle, error: failure }) => {
            if (!running || handle !== target.handle) return;
            if (!ok) {
                fail(failure);
                return;
            }
            setRunning(false);
            closeDialog(dialog);
        },
        /**
         * Closes the question about an agent that has exited by itself.
         * @param {(handle: string) => boolean} isListed - Whether a terminal exists.
         */
        onTerminalsChanged(isListed) {
            if (isOpen(dialog) && !running && !isListed(target.handle)) closeDialog(dialog);
        },
    };
}

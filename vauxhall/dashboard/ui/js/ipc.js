/**
 * SPDX-FileCopyrightText: 2026 Yiannis Papadopoulos <2738325+ipapadop@users.noreply.github.com>
 * SPDX-License-Identifier: MIT
 */

/**
 * @file ipc.js
 * @description Manages communication with the Python backend.
 */

/**
 * Initializes the IPC connection and sets up listeners.
 * @param {IPCCallbacks} callbacks - An object containing callback functions for various events.
 */
export function initIPC(callbacks) {
    const pyloidEvent = window.pyloid.event || window.pyloid.EventAPI;
    const dashboardIpc = window.ipc?.DashboardIPC;

    if (pyloidEvent?.listen) {
        pyloidEvent.listen('agent-update', callbacks.onAgentUpdate);
        pyloidEvent.listen('status-update', callbacks.onStatusUpdate);
        if (callbacks.onSettingsChanged) pyloidEvent.listen('settings-changed', callbacks.onSettingsChanged);
        if (callbacks.onInstallOutput) pyloidEvent.listen('install-output', callbacks.onInstallOutput);
        if (callbacks.onInstallDone) pyloidEvent.listen('install-done', callbacks.onInstallDone);
        if (callbacks.onTerminalsChanged) pyloidEvent.listen('terminals-changed', callbacks.onTerminalsChanged);
        if (callbacks.onLaunchDone) pyloidEvent.listen('launch-done', callbacks.onLaunchDone);
        if (callbacks.onEndDone) pyloidEvent.listen('end-done', callbacks.onEndDone);
    }

    if (!dashboardIpc) {
        callbacks.onError?.("DashboardIPC not found");
        return;
    }

    // Verify bridge health before signaling ready
    dashboardIpc.ping().then(alive => {
        if (alive) dashboardIpc.set_ready().then(() => callbacks.onReady?.());
    }).catch(err => {
        console.error("IPC Health Check Failed:", err);
        callbacks.onError?.("IPC Connection Failed");
    });
}

/**
 * Sends a request to the bridge.
 * @param {() => Promise<string>} send - Calls the bridge.
 * @param {string} failure - The error to show when the call itself fails.
 * @returns {Promise<{ok: boolean, error?: string}>} The reply.
 */
export async function request(send, failure) {
    try {
        return JSON.parse(await send());
    } catch (err) {
        console.error(`${failure}:`, err);
        return { ok: false, error: failure };
    }
}

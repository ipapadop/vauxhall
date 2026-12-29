/**
 * SPDX-FileCopyrightText: 2026 Yiannis Papadopoulos <2738325+ipapadop@users.noreply.github.com>
 * SPDX-License-Identifier: MIT
 */

/**
 * @file terminal.js
 * @description The activity pane's tabs, and the terminal that the second one shows.
 */

const VIEWING = 'Viewing: keystrokes are not sent';
const CONTROLLING = 'Controlling: keystrokes go to the agent. Ctrl+Shift+F6 leaves the terminal.';
const CLOSED = 'The terminal has closed';
const EXITED = 'The agent has exited';
const DISCONNECTED = 'Terminal disconnected';

const SOCKET_OPEN = 1;

// Sequences that xterm.js would answer on the terminal's input, or that would
// let the program reach the clipboard or the colors.
const CSI = [
    { final: 'n' }, { prefix: '?', final: 'n' }, { final: 'c' }, { prefix: '>', final: 'c' },
    { prefix: '=', final: 'c' }, { intermediates: '$', final: 'p' }, { prefix: '?', intermediates: '$', final: 'p' },
    { final: 't' }, { prefix: '>', final: 'q' },
];
const OSC = [4, 10, 11, 12, 52];
const DCS = [{ intermediates: '$', final: 'q' }];

/**
 * Loads the bundled xterm.js.
 * @returns {Promise<{Terminal: Function, FitAddon: Function}>} Its classes.
 */
export async function importXterm() {
    const [{ Terminal }, { FitAddon }] = await Promise.all([
        import('../vendor/xterm.js'),
        import('../vendor/addon-fit.js'),
    ]);
    return { Terminal, FitAddon };
}

/**
 * Returns the terminal's colors in the current theme.
 * @returns {object} An xterm.js theme.
 */
function themeColors() {
    const styles = window.getComputedStyle(document.documentElement);
    const color = (name) => styles.getPropertyValue(name).trim();
    return {
        background: color('--log-bg'),
        foreground: color('--text-color'),
        cursor: color('--accent-color'),
        cursorAccent: color('--log-bg'),
        selectionBackground: color('--border-color'),
        red: color('--error-color'),
        green: color('--working-color'),
        yellow: color('--waiting-color'),
        blue: color('--accent-color'),
    };
}

/**
 * Opens a terminal in an element, so that the content security policy lets it
 * style its output. It admits a `<style>` element only with the nonce, and no
 * style attribute, but it doesn't govern style objects.
 * @param {object} terminal - The xterm.js terminal.
 * @param {HTMLElement} parent - The element.
 * @param {string} nonce - The page's style nonce.
 */
function openStyled(terminal, parent, nonce) {
    const { createElement } = document;
    document.createElement = (tag, ...rest) => {
        const element = createElement.call(document, tag, ...rest);
        if (String(tag).toLowerCase() === 'style') element.nonce = nonce;
        return element;
    };
    try {
        terminal.open(parent);
    } finally {
        document.createElement = createElement;
    }
    // xterm.js puts colors outside its palette, such as 24-bit ones, in a style
    // attribute, and has no option for it. Its version is pinned, and
    // vendor.test.js checks that these private names still exist.
    terminal._core._renderService._renderer.value._rowFactory._addStyle = (element, style) => {
        element.style.cssText += style;
    };
}

/**
 * Runs the activity pane's Timeline and Terminal tabs.
 *
 * Only a terminal on show is attached. Each attachment starts view-only, and
 * late results of an earlier one are ignored.
 * @param {object} options - What the tab works with.
 * @param {object} options.ipc - The DashboardIPC bridge.
 * @param {() => Promise<{Terminal: Function, FitAddon: Function}>} [options.loadXterm] -
 *   Loads xterm.js on first use.
 * @param {typeof WebSocket} [options.WebSocketClass] - Opens the socket.
 * @param {(handle: string) => string} options.describe - Names the agent that
 *   was launched in a terminal.
 * @param {(text: string) => void} options.announce - Shows the terminal's
 *   state in a live region.
 * @param {() => void} [options.onTimeline] - Called when the pane returns
 *   from the terminal to the timeline.
 * @returns {object} The tab's operations.
 */
export function createTerminalTab({ ipc, loadXterm = importXterm, WebSocketClass = globalThis.WebSocket, describe, announce, onTimeline }) {
    const byId = (id) => document.getElementById(id);
    const tabs = byId('modal-tabs');
    const timelineTab = byId('modal-timeline-tab');
    const terminalTab = byId('modal-terminal-tab');
    const screen = byId('terminal-screen');
    const takeButton = byId('terminal-take-control');
    const releaseButton = byId('terminal-release-control');
    const keyboardButton = byId('terminal-release-keyboard');
    const reconnectButton = byId('terminal-reconnect');

    let available = null; // The handle that the Terminal tab opens.
    let shown = null; // The handle on show, or null on the timeline.
    // The connection to the terminal on show. `ended` is '' until it is over.
    // Then it is 'closed' or 'failed', or 'exited' once the terminal is gone.
    let attachment = null;
    const newAttachment = () => ({ handle: shown, token: '', live: false, asking: false, controlling: false, ended: '' });
    const isRunning = (mine) => attachment === mine && !mine.ended;

    const render = () => {
        const focused = document.activeElement;
        const onTerminal = shown !== null;
        const { live = false, controlling = false, ended = '' } = attachment ?? {};
        tabs.hidden = available === null && !onTerminal;
        for (const [tab, selected] of [[timelineTab, !onTerminal], [terminalTab, onTerminal]]) {
            tab.setAttribute('aria-selected', String(selected));
            tab.setAttribute('tabindex', selected ? '0' : '-1');
        }
        byId('modal-filters').hidden = onTerminal;
        byId('modal-timeline-panel').hidden = onTerminal;
        byId('modal-terminal-panel').hidden = !onTerminal;
        takeButton.hidden = controlling || ended !== '';
        takeButton.disabled = !live;
        releaseButton.hidden = !controlling;
        keyboardButton.hidden = !controlling;
        reconnectButton.hidden = ended !== 'failed' && ended !== 'closed';
        // A hidden control loses focus to the page behind the pane.
        if (focused?.closest?.('[hidden]')) {
            if (onTerminal) terminalTab.focus();
            else (tabs.hidden ? byId('modal-history-body') : timelineTab).focus();
        }
    };

    const detach = () => {
        // Focus would otherwise fall to the page behind the pane.
        if (screen.contains(document.activeElement)) terminalTab.focus();
        const old = attachment;
        attachment = null;
        old?.observer?.disconnect();
        old?.socket?.close();
        old?.terminal?.dispose();
        screen.replaceChildren();
    };

    const setControlling = (mine, controlling) => {
        mine.controlling = controlling;
        if (mine.terminal) mine.terminal.options.disableStdin = !controlling;
    };

    const end = (mine, ended, message) => {
        mine.ended = ended;
        setControlling(mine, false);
        mine.socket?.close();
        announce(message);
        render();
    };

    const requestControl = async ({ handle, token }, controlling) => {
        try {
            return JSON.parse(await ipc.control_terminal(JSON.stringify({ handle, token, controlling }))).ok === true;
        } catch (err) {
            console.error('Failed to change control of the terminal:', err);
            // The backend may have granted control before the answer was lost.
            if (controlling) requestControl({ handle, token }, false);
            return false;
        }
    };

    const takeControl = async () => {
        const mine = attachment;
        if (!mine?.live || mine.asking) return;
        mine.asking = true;
        // Cleared first, so a repeated refusal is announced again.
        announce('');
        const granted = await requestControl(mine, true);
        mine.asking = false;
        if (!isRunning(mine)) return;
        setControlling(mine, granted);
        announce(granted ? CONTROLLING : `Could not take control. ${VIEWING}`);
        render();
        if (granted) mine.terminal.focus();
    };

    const releaseControl = () => {
        const mine = attachment;
        if (!mine?.controlling) return;
        setControlling(mine, false);
        announce(VIEWING);
        render();
        takeButton.focus();
        requestControl(mine, false);
    };

    const createTerminal = (mine, { Terminal, FitAddon }, nonce) => {
        const terminal = mine.terminal = new Terminal({
            disableStdin: true,
            fontFamily: '"SFMono-Regular", Consolas, "Liberation Mono", Menlo, monospace',
            fontSize: 13,
            // Programs choose colors for a dark or a light terminal.
            minimumContrastRatio: 4.5,
            linkHandler: { activate() {} },
            theme: themeColors(),
        });
        const swallow = () => true;
        CSI.forEach((id) => terminal.parser.registerCsiHandler(id, swallow));
        OSC.forEach((id) => terminal.parser.registerOscHandler(id, swallow));
        DCS.forEach((id) => terminal.parser.registerDcsHandler(id, swallow));

        // While viewing, xterm.js handles no key, so Escape closes the pane
        // and Tab moves on.
        terminal.attachCustomKeyEventHandler((event) => {
            if (!mine.controlling) return false;
            if (!(event.key === 'F6' && event.ctrlKey && event.shiftKey)) return true;
            if (event.type === 'keydown') {
                event.preventDefault();
                releaseButton.focus();
            }
            return false;
        });
        const send = (bytes) => {
            if (mine.controlling && mine.socket.readyState === SOCKET_OPEN) mine.socket.send(bytes);
        };
        const encoder = new TextEncoder();
        terminal.onData((text) => send(encoder.encode(text)));
        terminal.onBinary((text) => send(Uint8Array.from(text, (character) => character.charCodeAt(0))));
        terminal.onResize(({ rows, cols }) => {
            if (mine.socket?.readyState === SOCKET_OPEN) mine.socket.send(JSON.stringify({ rows, cols }));
        });

        const fitting = new FitAddon();
        terminal.loadAddon(fitting);
        openStyled(terminal, screen, nonce);
        fitting.fit();
        if (globalThis.ResizeObserver) {
            mine.observer = new ResizeObserver(() => fitting.fit());
            mine.observer.observe(screen);
        }
    };

    const connect = (mine) => {
        const socket = mine.socket = new WebSocketClass(`ws://${window.location.host}/terminal`);
        socket.binaryType = 'arraybuffer';
        socket.onopen = () => {
            const { rows, cols } = mine.terminal;
            socket.send(JSON.stringify({ token: mine.token, rows, cols }));
        };
        socket.onmessage = ({ data }) => {
            if (!isRunning(mine)) return;
            if (typeof data === 'string') {
                // The user may only have detached from tmux: the agent exited
                // once its terminal leaves the list.
                if (JSON.parse(data).exited === true) end(mine, 'closed', CLOSED);
                return;
            }
            mine.terminal.write(new Uint8Array(data));
            // The backend can give control only once it has attached.
            if (!mine.live) {
                mine.live = true;
                render();
            }
        };
        socket.onclose = () => {
            if (isRunning(mine)) end(mine, 'failed', DISCONNECTED);
        };
    };

    const attach = async () => {
        detach();
        if (document.visibilityState === 'hidden') return;
        const mine = attachment = newAttachment();
        announce(VIEWING);
        try {
            const xterm = await loadXterm();
            if (!isRunning(mine)) return;
            const opened = JSON.parse(await ipc.open_terminal(mine.handle));
            if (!isRunning(mine)) return;
            if (!opened.ok) {
                end(mine, 'failed', opened.error);
                return;
            }
            mine.token = opened.token;
            createTerminal(mine, xterm, opened.nonce);
            connect(mine);
        } catch (err) {
            console.error('Failed to open the terminal:', err);
            if (isRunning(mine)) end(mine, 'failed', DISCONNECTED);
        }
    };

    const showTerminal = (handle) => {
        shown = handle;
        byId('terminal-identity').textContent = describe(handle);
        attach();
        render();
    };

    const showTimeline = () => {
        detach();
        shown = null;
        render();
        onTimeline?.();
    };

    const select = (tab) => {
        if (tab === terminalTab && shown === null && available !== null) showTerminal(available);
        if (tab === timelineTab && shown !== null) showTimeline();
    };

    for (const tab of [timelineTab, terminalTab]) {
        const other = tab === timelineTab ? terminalTab : timelineTab;
        const targets = { ArrowLeft: other, ArrowRight: other, Home: timelineTab, End: terminalTab };
        tab.addEventListener('click', () => select(tab));
        tab.addEventListener('keydown', (event) => {
            if (!Object.hasOwn(targets, event.key)) return;
            event.preventDefault();
            targets[event.key].focus();
            select(targets[event.key]);
        });
    }
    takeButton.addEventListener('click', takeControl);
    releaseButton.addEventListener('click', releaseControl);
    keyboardButton.addEventListener('click', () => releaseButton.focus());
    reconnectButton.addEventListener('click', () => {
        attach();
        render();
    });
    document.addEventListener('visibilitychange', () => {
        if (shown === null || ['closed', 'exited'].includes(attachment?.ended)) return;
        if (document.visibilityState === 'hidden') detach();
        else attach();
        render();
    });
    window.addEventListener('pagehide', detach);

    return {
        /** The handle of the terminal on show, or `null` on the timeline. */
        get handle() {
            return shown;
        },

        /**
         * Shows a terminal, and focuses its tab. One already on show keeps
         * its attachment.
         * @param {string} handle - The terminal's handle.
         */
        show(handle) {
            available = handle;
            if (shown !== handle || !attachment || attachment.ended) showTerminal(handle);
            terminalTab.focus();
        },

        /**
         * Sets the terminal that the pane's card has now. When that isn't the
         * one on show, its agent has exited: the tab says so, and keeps the
         * last output, until the user leaves it.
         * @param {string | null} [handle] - The terminal's handle, if any.
         */
        retarget(handle = null) {
            available = handle;
            if (shown !== null && handle !== shown && attachment?.ended !== 'exited') {
                attachment ??= newAttachment();
                end(attachment, 'exited', EXITED);
            } else {
                render();
            }
        },

        /** Leaves the terminal because the pane closed. */
        hide() {
            detach();
            available = null;
            shown = null;
            render();
        },

        /** Applies the page's current theme to the terminal. */
        updateTheme() {
            if (attachment?.terminal) attachment.terminal.options.theme = themeColors();
        },
    };
}

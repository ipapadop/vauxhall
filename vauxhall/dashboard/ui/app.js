/**
 * SPDX-FileCopyrightText: 2026 Yiannis Papadopoulos <2738325+ipapadop@users.noreply.github.com>
 * SPDX-License-Identifier: MIT
 */

/**
 * @file app.js
 * @description Main entry point for the Vauxhall Dashboard frontend.
 */

import { agentKey, agents, cardIdentity, isPlaceholder, isReplacedSession, setHidden, snapshotAgents } from './js/state.js';
import { copyWorkspacePath } from './js/card.js';
import { checkStaleness, filterGrid, renderSummary, sortGrid } from './js/grid.js';
import { closeHistoryModal, openHistoryModal } from './js/history.js';
import { closeDialog, openDialog } from './js/dialog.js';
import { addToDenylist } from './js/denylist.js';
import { createFleet } from './js/fleet.js';
import { initInstall } from './js/install.js';
import { initIPC } from './js/ipc.js';
import { initEnd, initLaunch } from './js/launch.js';
import { initSettings } from './js/settings.js';
import { createStatusLine } from './js/status.js';
import { createTerminalTab } from './js/terminal.js';
import { createTerminals, describeTerminal } from './js/terminals.js';
import { cacheTheme, cachedTheme, createDebounce, createPreferenceSaver, isTheme, restorePreferences } from './js/preferences.js';

/**
 * Builds the dashboard, restores preferences, and starts the telemetry feed.
 */
async function init() {
    console.log("Vauxhall Dashboard Initialized");
    const grid = document.getElementById('agent-grid');

    if (!grid) return;

    const statusLine = createStatusLine(document.getElementById('js-status'));
    const logoLink = document.getElementById('logo-link');
    const searchInput = document.getElementById('search-input');
    const sortSelect = document.getElementById('sort-select');
    const attentionFirstToggle = document.getElementById('attention-first-toggle');
    const notifyToggle = document.getElementById('notify-toggle');
    const modal = document.getElementById('history-modal');
    const historyFilter = document.getElementById('modal-state-filter');
    const summaryContainer = document.getElementById('fleet-summary');
    const refreshSummary = () => renderSummary(summaryContainer, agents);
    refreshSummary();

    // Theme and view preferences. Saving starts once the Python bridge is available,
    // and preferences changed before the saved ones load are not overwritten.
    let preferences = { save: () => {}, flush: () => {} };
    const changedPreferences = new Set();
    const changePreference = (key, value) => {
        changedPreferences.add(key);
        preferences.save({ [key]: value });
    };
    const applyTheme = (theme) => {
        document.documentElement.setAttribute('data-theme', theme);
        terminalTab.updateTheme();
        cacheTheme(theme);
    };
    const initialTheme = cachedTheme();
    document.documentElement.setAttribute('data-theme', isTheme(initialTheme) ? initialTheme : 'dark');
    document.getElementById('theme-toggle')?.addEventListener('click', () => {
        const newTheme = document.documentElement.getAttribute('data-theme') === 'dark' ? 'light' : 'dark';
        applyTheme(newTheme);
        changePreference('theme', newTheme);
    });

    logoLink?.addEventListener('click', (e) => {
        e.preventDefault();
        const url = logoLink.getAttribute('href');
        if (url) window.ipc?.DashboardIPC?.open_url(url);
    });

    // Tracks which card a dialog acts on and the control that opened it. The
    // close button, the backdrop, and Escape all end in the dialog's close
    // event, so the target is reset and focus returned in one place. An opener
    // evicted while the dialog was open, or in a card that is now hidden or
    // filtered out, hands focus to the grid: a hidden control can't take focus.
    // A terminal button hidden because its terminal ended hands it to its card.
    const canTakeFocus = (control) =>
        control?.isConnected && control.closest('.agent-card')?.style.display !== 'none';
    const focusTarget = (opener) => {
        if (!canTakeFocus(opener)) return grid;
        return opener.hidden ? opener.closest('.agent-card').querySelector('.agent-workspace') : opener;
    };
    const dialogTarget = (dialog) => {
        const target = { key: null, opener: null };
        dialog?.addEventListener('close', () => {
            target.key = null;
            focusTarget(target.opener).focus?.();
            target.opener = null;
        });
        return target;
    };

    // The card's activity pane (the history modal) follows its live updates.
    const historyTarget = dialogTarget(modal);
    const closeModal = () => closeHistoryModal();
    const refreshModal = () => {
        if (historyTarget.key) openHistoryModal(historyTarget.key, agents, true);
    };
    const announceInPane = (text) => {
        const status = document.getElementById('modal-copy-status');
        if (status) status.textContent = text;
    };
    const terminalTab = createTerminalTab({
        ipc: window.ipc?.DashboardIPC,
        describe: (handle) => describeTerminal(terminals.get(handle)),
        announce: (text) => {
            document.getElementById('terminal-status').textContent = text;
        },
        onTimeline: () => {
            // An ended terminal's placeholder has left no timeline to show.
            if (!agents[historyTarget.key]) {
                closeModal();
                return;
            }
            refreshModal();
            const body = document.getElementById('modal-history-body');
            body.scrollTop = body.scrollHeight;
        },
    });
    modal?.addEventListener('close', () => terminalTab.hide());

    const cardMenuModal = document.getElementById('card-menu-modal');
    const menuTarget = dialogTarget(cardMenuModal);
    const closeMenu = () => closeDialog(cardMenuModal);
    document.getElementById('card-menu-close')?.addEventListener('click', closeMenu);
    document.getElementById('card-menu-hide')?.addEventListener('click', () => {
        const card = agents[menuTarget.key];
        if (card) setHidden(card, true);
        closeMenu();
    });
    document.getElementById('card-menu-denylist')?.addEventListener('click', async () => {
        const card = agents[menuTarget.key];
        const agentName = card && cardIdentity(card).agent;
        closeMenu();
        if (agentName && window.ipc?.DashboardIPC) await addToDenylist(window.ipc.DashboardIPC, agentName);
    });

    const end = initEnd(window.ipc?.DashboardIPC, {
        restoreFocus: (opener) => focusTarget(opener).focus?.(),
        isListed: (handle) => terminals.keyFor(handle) !== undefined,
        notify: statusLine.notify,
    });
    const menuEnd = document.getElementById('card-menu-end');
    menuEnd?.addEventListener('click', () => {
        const { key, opener } = menuTarget;
        const terminal = terminals.get(terminals.handleFor(key));
        if (!terminal) return;
        closeMenu();
        end?.open(terminal, opener);
    });
    // Offers what the menu's card allows; its terminal can come and go.
    const refreshMenu = () => {
        // No event would bring a hidden placeholder back.
        document.getElementById('card-menu-hide').hidden = isPlaceholder(agents[menuTarget.key]);
        if (!menuEnd) return;
        const hidden = !terminals.handleFor(menuTarget.key);
        if (hidden && document.activeElement === menuEnd) document.getElementById('card-menu-close').focus();
        menuEnd.hidden = hidden;
    };

    // Closes the dialogs acting on any of the given cards, which are leaving
    // the grid.
    const closeDialogsFor = (keys) => {
        if (keys.includes(historyTarget.key)) closeModal();
        if (keys.includes(menuTarget.key)) closeMenu();
    };
    const fleet = createFleet(grid, {
        openPane: (key, opener) => {
            historyTarget.key = key;
            historyTarget.opener = opener;
            terminalTab.retarget(terminals.handleFor(key));
            openHistoryModal(key, agents);
        },
        openMenu: (key, opener) => {
            menuTarget.key = key;
            menuTarget.opener = opener;
            refreshMenu();
            openDialog(cardMenuModal);
        },
        onRemoved: closeDialogsFor,
    });

    // Opens the pane on a terminal's tab, from its card or once it is launched.
    // Returns whether the terminal has a card to open.
    const openTerminal = (handle, opener = null) => {
        const key = terminals.keyFor(handle);
        if (!agents[key]) return false;
        historyTarget.key = key;
        historyTarget.opener = opener;
        openHistoryModal(key, agents);
        terminalTab.show(handle);
        return true;
    };
    const terminals = createTerminals(fleet, { openTerminal });

    // Updates the terminals' cards. The open pane stays with its terminal when
    // another card takes over, and with one that ended until the user leaves.
    const applyTerminals = (list) => {
        const key = historyTarget.key;
        const followed = terminalTab.handle ?? (isPlaceholder(agents[key]) ? terminals.handleFor(key) : null);
        terminals.apply(list);
        end?.onTerminalsChanged();
        if (menuTarget.key) {
            if (agents[menuTarget.key]) refreshMenu();
            else closeMenu();
        }
        if (!key) return;

        const next = terminals.keyFor(followed);
        if (next && next !== key) {
            historyTarget.key = next;
            historyTarget.opener = agents[next].querySelector('.agent-workspace');
            refreshModal();
            announceInPane(isPlaceholder(agents[next]) ? '' : `Now showing session ${cardIdentity(agents[next]).session_id}`);
        }
        terminalTab.retarget(terminals.handleFor(historyTarget.key));
        if (terminalTab.handle === null && !agents[historyTarget.key]) closeModal();
    };

    // Re-applies the filter, sort, and totals after the cards change.
    const refreshGrid = () => {
        if (searchInput?.value) filterGrid(searchInput.value.toLowerCase(), agents);
        if (sortSelect?.value) sortGrid(sortSelect.value, grid, attentionFirstToggle?.checked);
        refreshSummary();
    };

    // Persists card identity and last known state (never prompt, message,
    // command, error, token, or history content) so the grid can be redrawn
    // on the next start. Debounced like preferences, flushed on pagehide.
    const cardSave = createDebounce(() => {
        if (!window.ipc?.DashboardIPC?.save_cards) return;
        Promise.resolve(window.ipc.DashboardIPC.save_cards(JSON.stringify(snapshotAgents(agents))))
            .then(saved => { if (saved === false) console.error('Failed to save card state'); })
            .catch(err => console.error('Failed to save card state:', err));
    }, 500);
    const scheduleCardSave = () => {
        if (window.ipc?.DashboardIPC?.save_cards) cardSave.schedule();
    };
    window.addEventListener?.('pagehide', cardSave.flush);

    // Set when Clear runs while the startup restore (below) is still awaiting
    // get_saved_cards(), so that in-flight response doesn't repopulate the
    // grid the user just emptied.
    let restoreCancelled = false;

    document.getElementById('clear-btn')?.addEventListener('click', () => {
        fleet.clear();
        applyTerminals();
        restoreCancelled = true;
        refreshGrid();
        scheduleCardSave();
    });

    document.getElementById('clear-stale-btn')?.addEventListener('click', () => {
        fleet.removeStale();
        applyTerminals();
        refreshGrid();
        scheduleCardSave();
    });

    searchInput?.addEventListener('input', (e) => filterGrid(e.target.value.toLowerCase(), agents));
    sortSelect?.addEventListener('change', (e) => {
        sortGrid(e.target.value, grid, attentionFirstToggle?.checked);
        changePreference('sort', e.target.value);
    });
    attentionFirstToggle?.addEventListener('change', (e) => {
        if (sortSelect?.value) sortGrid(sortSelect.value, grid, e.target.checked);
        changePreference('attention_first', e.target.checked);
    });
    notifyToggle?.addEventListener('change', (e) => {
        changePreference('notify', e.target.checked);
    });
    document.querySelector('.close-btn')?.addEventListener('click', closeModal);
    document.getElementById('modal-copy-path')?.addEventListener('click', async () => {
        const key = historyTarget.key;
        const card = agents[key];
        const status = document.getElementById('modal-copy-status');
        if (!card || !status) return;
        // Cleared first, so a repeated outcome is announced again.
        status.textContent = '';
        const { workspace } = cardIdentity(card);
        const outcome = await copyWorkspacePath(window.ipc?.DashboardIPC, workspace);
        // The pane may have closed, moved to another card, or shown the
        // session's next workspace meanwhile, or the card may have been
        // removed and built again.
        if (historyTarget.key === key && agents[key] === card && cardIdentity(card).workspace === workspace) {
            status.textContent = outcome;
        }
    });
    document.getElementById('modal-search')?.addEventListener('input', refreshModal);
    historyFilter?.addEventListener('change', (e) => {
        refreshModal();
        changePreference('history_filter', e.target.value);
    });

    // Close modal on background click
    window.onclick = (event) => {
        if (event.target === modal) closeModal();
        if (event.target === cardMenuModal) closeMenu();
    };

    // Initialize IPC with Python backend
    let staleThresholdMs = 120000;
    let maxActiveAgents = 100;
    try {
        if (!window.pyloid) return;

        // Restoring preferences must not delay IPC setup, so it isn't awaited.
        preferences = createPreferenceSaver(window.ipc?.DashboardIPC);
        window.addEventListener?.('pagehide', preferences.flush);
        restorePreferences(window.ipc?.DashboardIPC, {
            changed: changedPreferences,
            applyTheme,
            applySort: (sort, attentionFirst) => {
                if (grid.children.length) sortGrid(sort, grid, attentionFirst);
            },
            sortSelect,
            historyFilter,
            attentionFirstToggle,
            notifyToggle,
        });

        initSettings(window.ipc?.DashboardIPC);
        const install = initInstall(window.ipc?.DashboardIPC, { notify: statusLine.notify });
        const launch = initLaunch(window.ipc?.DashboardIPC, {
            openTerminal: (handle, opener) => {
                // The list lacks the terminal when the registry can't be read.
                if (!openTerminal(handle, opener)) statusLine.notify('The agent started, but its terminal is not available');
            },
            notify: statusLine.notify,
        });

        if (window.ipc?.DashboardIPC) {
            try {
                maxActiveAgents = await window.ipc.DashboardIPC.get_max_active_agents();
                console.log(`Maximum active agents set to ${maxActiveAgents}`);
            } catch (err) {
                console.error("Failed to fetch maximum active agents:", err);
            }
            try {
                staleThresholdMs = (await window.ipc.DashboardIPC.get_stale_threshold()) * 1000;
                console.log(`Stale threshold set to ${staleThresholdMs}ms`);
            } catch (err) {
                console.error("Failed to fetch stale threshold:", err);
            }
        }

        // Restore card shells from the previous run before live telemetry
        // starts, so an incoming event for a restored session updates it in
        // place instead of creating a duplicate card.
        if (window.ipc?.DashboardIPC?.get_saved_cards) {
            try {
                const saved = JSON.parse(await window.ipc.DashboardIPC.get_saved_cards());
                // A Clear click while the call above was in flight already
                // emptied the grid; don't let this response undo it.
                if (!restoreCancelled) {
                    fleet.restore(saved, maxActiveAgents);
                    checkStaleness(agents, staleThresholdMs);
                    if (grid.children.length) sortGrid(sortSelect?.value, grid, attentionFirstToggle?.checked);
                    refreshSummary();
                }
            } catch (err) {
                console.error("Failed to restore saved cards:", err);
            }
        }

        let terminalChanges = 0;
        initIPC({
            onAgentUpdate: (data) => {
                if (isReplacedSession(data)) {
                    terminals.release(agentKey(data));
                    applyTerminals();
                }
                const update = fleet.apply(data, maxActiveAgents);
                if (!update) return;
                applyTerminals();
                if (update.removed) {
                    refreshGrid();
                    scheduleCardSave();
                    return;
                }
                if (update.enteredAttention && notifyToggle?.checked) {
                    window.ipc?.DashboardIPC?.notify(`${data.agent || 'Agent'} needs attention`, update.message);
                }

                // Push live updates to the history modal if it's viewing this agent
                if (historyTarget.key === update.key) openHistoryModal(update.key, agents, true);

                refreshGrid();
                scheduleCardSave();
            },
            onStatusUpdate: (msg) => {
                statusLine.setConnection(msg);
            },
            onSettingsChanged: (changed) => {
                staleThresholdMs = changed.stale_threshold * 1000;
                maxActiveAgents = changed.max_active_agents;

                fleet.applySettings(changed.agent_denylist ?? [], maxActiveAgents);
                applyTerminals();

                checkStaleness(agents, staleThresholdMs);
                refreshGrid();
                scheduleCardSave();
            },
            onInstallOutput: install?.onOutput,
            onInstallDone: install?.onDone,
            onTerminalsChanged: (list) => {
                terminalChanges++;
                applyTerminals(list);
                refreshGrid();
            },
            onLaunchDone: launch?.onDone,
            onEndDone: end?.onDone,
            onReady: () => {
                statusLine.setConnection("Connected to Agent Fleet");
            },
            onError: (err) => {
                console.error("IPC Error:", err);
                statusLine.setConnection(err);
            }
        });

        // Not awaited, like the preferences. A list that changed while the
        // reply was on its way may be newer than the reply, so it asks again.
        const loadTerminals = async () => {
            let list, unavailable, changes;
            do {
                changes = terminalChanges;
                ({ terminals: list, unavailable } = JSON.parse(await window.ipc.DashboardIPC.get_terminals()));
            } while (changes !== terminalChanges);
            launch?.setUnavailable(unavailable);
            applyTerminals(list);
            refreshGrid();
        };
        if (window.ipc?.DashboardIPC?.get_terminals) {
            loadTerminals().catch(err => console.error('Failed to list the terminals:', err));
        }

        // Start staleness check every 10 seconds; the open pane's newest
        // entry counts up with it.
        setInterval(() => {
            checkStaleness(agents, staleThresholdMs);
            refreshSummary();
            refreshModal();
        }, 10000);
    } catch (err) {
        console.error("Initialization error:", err);
    }
}

// Entry Point
if (window.pyloid) {
    init();
} else {
    // Whichever of the event and the poll sees Pyloid first starts the
    // dashboard; the other does nothing.
    let started = false;
    const start = () => {
        if (started) return;
        started = true;
        clearInterval(interval);
        init();
    };
    window.addEventListener('pyloidReady', start);

    // Fallback: Check every 100ms for 2 seconds
    let checks = 0;
    const interval = setInterval(() => {
        checks++;
        if (window.pyloid) {
            start();
        } else if (checks > 20) {
            clearInterval(interval);
            console.error("Pyloid not found after 2 seconds");
        }
    }, 100);
}

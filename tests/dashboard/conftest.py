# SPDX-FileCopyrightText: 2026 Yiannis Papadopoulos <2738325+ipapadop@users.noreply.github.com>
# SPDX-License-Identifier: MIT

"""Dashboard test collection."""

import importlib.util

import pytest

# The dashboard extra installs no Pyloid on Python 3.14, where only the hooks
# are supported, so the modules that import it (or PySide6, or aiohttp) are
# left out there.
collect_ignore = (
    []
    if importlib.util.find_spec("pyloid")
    else [
        "test_card_state.py",
        "test_dashboard_app.py",
        "test_ipc.py",
        "test_main.py",
        "test_settings_editor.py",
        "test_terminal_socket.py",
        "test_ui_dispatch.py",
        "test_ui_server.py",
        "test_ui_state.py",
    ]
)

# diavlos is installed only where the dashboard can open terminals.
if importlib.util.find_spec("diavlos"):
    from tests.dashboard.terminal_host import host
else:
    collect_ignore += ["test_terminal_child.py", "test_terminal_sessions.py"]

    @pytest.fixture
    def host() -> None:
        """Skip a test that opens a real terminal."""
        pytest.skip("diavlos is not installed")

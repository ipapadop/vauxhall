# SPDX-FileCopyrightText: 2026 Yiannis Papadopoulos <2738325+ipapadop@users.noreply.github.com>
# SPDX-License-Identifier: MIT

"""Tests for the dashboard settings editor backend."""

import json
import logging
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import ANY, MagicMock, call, patch

import pytest

from vauxhall.core.config import PASSWORD_ENV, LoggingConfig, MQTTConfig
from vauxhall.core.config_store import user_config_path
from vauxhall.dashboard.app import DashboardApp
from vauxhall.dashboard.config import DashboardConfig, UIConfig, dashboard_settings
from vauxhall.dashboard.ipc import DashboardIPC
from vauxhall.dashboard.settings_editor import (
    DASHBOARD_FILE,
    HOOKS_FILE,
    describe_settings,
    error_field,
)
from vauxhall.dashboard.terminal_links import Terminal

pytestmark = pytest.mark.usefixtures("isolated_cwd")


@pytest.fixture(autouse=True)
def default_settings(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Run each test with default running settings and restore the root log level.

    Args:
        monkeypatch: Pytest monkeypatch fixture.

    Yields:
        Nothing; the previous root log level is restored afterwards.
    """
    monkeypatch.setattr(dashboard_settings, "mqtt", MQTTConfig())
    monkeypatch.setattr(dashboard_settings, "logging", LoggingConfig())
    monkeypatch.setattr(dashboard_settings, "dashboard", UIConfig())
    root = logging.getLogger()
    level = root.level
    yield
    root.setLevel(level)


@pytest.fixture
def dashboard() -> DashboardApp:
    """Return a dashboard whose frontend is ready and MQTT is not started.

    Returns:
        The dashboard.
    """
    app = DashboardApp(MagicMock(), queue_to_ui=lambda handler: handler)
    app.window = MagicMock()
    app.ipc.is_ready = True
    return app


def write_user_file(filename: str, content: str) -> Path:
    """Write raw content to a per-user configuration file.

    Args:
        filename: Name of the per-user configuration file.
        content: Raw text to write to the file.

    Returns:
        The path written.
    """
    path = user_config_path(filename)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def test_describe_settings_lists_every_field() -> None:
    """Every field is described with its constraints, source, and apply mode."""
    described = describe_settings(dashboard_settings)
    fields = {field["key"]: field for field in described["fields"]}

    assert len(fields) == 20
    assert fields["mqtt.port"] == {
        "key": "mqtt.port",
        "section": "mqtt",
        "name": "port",
        "value": 1883,
        "default": 1883,
        "type": "integer",
        "min": 1,
        "max": 65535,
        "choices": None,
        "required": False,
        "source": "default",
        "location": None,
        "editable": True,
        "apply": "reconnect",
        "hooks_synced": True,
    }
    assert fields["mqtt.host"]["required"] is True
    assert fields["mqtt.username"]["hooks_synced"] is False
    assert fields["logging.level"]["hooks_synced"] is False
    assert fields["logging.level"]["choices"] == [
        "CRITICAL",
        "DEBUG",
        "ERROR",
        "INFO",
        "WARNING",
    ]
    assert fields["logging.level"]["apply"] == "live"
    assert fields["dashboard.debug"]["type"] == "boolean"
    assert fields["dashboard.window_title"]["apply"] == "restart"
    assert fields["dashboard.graphics_backend"]["choices"] == [
        "auto",
        "opengl",
        "software",
        "vulkan",
    ]
    assert fields["dashboard.graphics_backend"]["apply"] == "restart"
    assert "dashboard.agent_denylist" not in fields
    assert described["agent_denylist"] == []
    assert described["agent_denylist_editable"] is True
    assert described["paths"] == {
        "dashboard": str(user_config_path(DASHBOARD_FILE)),
        "hooks": str(user_config_path(HOOKS_FILE)),
    }
    assert described["hooks_error"] is None
    assert described["hooks_mqtt"] == {
        "host": "localhost",
        "port": 1883,
        "keepalive": 60,
        "tls": False,
        "ca_certs": "",
    }


def test_describe_settings_reports_hooks_mqtt_values() -> None:
    """The MQTT values the hooks use are reported for comparison with the form."""
    write_user_file(HOOKS_FILE, '{"mqtt": {"host": "hooks-broker"}}')

    described = describe_settings(dashboard_settings)

    assert described["hooks_mqtt"]["host"] == "hooks-broker"


def test_describe_settings_reports_hooks_file_error() -> None:
    """A malformed hooks file disables hook updates without hiding the fields."""
    write_user_file(HOOKS_FILE, "{")

    described = describe_settings(dashboard_settings)

    assert "not valid JSON" in described["hooks_error"]
    assert described["hooks_mqtt"] is None
    assert len(described["fields"]) == 20


def test_describe_settings_ignores_a_hooks_file_in_the_current_directory(
    isolated_cwd: Path,
) -> None:
    """Hooks never read a current-directory file, so it can't hide the user file.

    Args:
        isolated_cwd: Empty working directory holding no configuration file.
    """
    (isolated_cwd / HOOKS_FILE).write_text('{"mqtt": {"host": "local"}}')

    described = describe_settings(dashboard_settings)

    assert described["hooks_error"] is None
    assert described["hooks_mqtt"]["host"] == MQTTConfig().host


def test_describe_settings_marks_agent_denylist_read_only_behind_a_cwd_file(
    isolated_cwd: Path,
) -> None:
    """A dashboard file in the current directory makes the denylist read-only too.

    Args:
        isolated_cwd: Empty working directory holding no configuration file.
    """
    (isolated_cwd / DASHBOARD_FILE).write_text("{}")

    described = describe_settings(dashboard_settings)

    assert described["agent_denylist_editable"] is False


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        (
            (
                "Invalid configuration value from /h/vauxhall_dashboard.json:mqtt.port "
                "for mqtt.port: 0; expected an integer in range 1..65535"
            ),
            "mqtt.port",
        ),
        ("mqtt.host cannot be saved to /h/x.json: it is set by X", "mqtt.host"),
        ("Unknown configuration field: mqtt.password", None),
        ("/h/vauxhall_dashboard.json: is not valid JSON", None),
    ],
)
def test_error_field(message: str, expected: str | None) -> None:
    """The field named in an error message is found, ignoring file names.

    Args:
        message: The case's message.
        expected: The result the case expects.
    """
    assert error_field(message) == expected


def test_save_applies_live_settings(dashboard: DashboardApp) -> None:
    """Live settings are saved, applied, and sent to the frontend.

    Args:
        dashboard: Dashboard whose frontend is ready and MQTT is not started.
    """
    result = dashboard.save_settings({"dashboard": {"stale_threshold": 300}})

    assert result == {
        "ok": True,
        "restart_required": [],
        "reconnecting": False,
        "hooks_updated": False,
        "hooks_error": None,
    }
    assert dashboard_settings.dashboard.stale_threshold == 300
    assert json.loads(user_config_path(DASHBOARD_FILE).read_text()) == {
        "dashboard": {"stale_threshold": 300}
    }
    dashboard.window.invoke.assert_called_once_with(
        "settings-changed",
        {"stale_threshold": 300, "max_active_agents": 100, "agent_denylist": []},
    )


def test_save_applies_agent_denylist_live(dashboard: DashboardApp) -> None:
    """Adding an agent to the denylist saves, applies live, and is broadcast.

    Args:
        dashboard: Dashboard whose frontend is ready and MQTT is not started.
    """
    result = dashboard.save_settings({"dashboard": {"agent_denylist": ["codex"]}})

    assert result["ok"] is True
    assert result["restart_required"] == []
    assert dashboard_settings.dashboard.agent_denylist == ["codex"]
    assert json.loads(user_config_path(DASHBOARD_FILE).read_text()) == {
        "dashboard": {"agent_denylist": ["codex"]}
    }
    dashboard.window.invoke.assert_called_once_with(
        "settings-changed",
        {
            "stale_threshold": 120,
            "max_active_agents": 100,
            "agent_denylist": ["codex"],
        },
    )


def test_a_denylist_change_updates_the_terminals(dashboard: DashboardApp) -> None:
    """The agent's terminals leave the page, and return with it.

    Args:
        dashboard: Dashboard whose frontend is ready and MQTT is not started.
    """
    codex = Terminal("h1", "codex", "Codex", "/workspace", None)
    claude = Terminal("h2", "claude", "Claude Code", "/workspace", None)
    dashboard._post("terminals-found", [codex, claude])
    dashboard.window.invoke.reset_mock()

    dashboard.save_settings({"dashboard": {"agent_denylist": ["Codex"]}})
    dashboard.save_settings({"dashboard": {"agent_denylist": []}})

    sent = [sent.args for sent in dashboard.window.invoke.call_args_list]
    assert [name for name, _ in sent] == ["settings-changed", "terminals-changed"] * 2
    assert [terminal["handle"] for terminal in sent[1][1]] == ["h2"]
    assert [terminal["handle"] for terminal in sent[3][1]] == ["h1", "h2"]


def test_save_removing_the_last_denylist_entry_clears_the_file(
    dashboard: DashboardApp,
) -> None:
    """Emptying the denylist drops it from the saved file, like any default value.

    Args:
        dashboard: Dashboard whose frontend is ready and MQTT is not started.
    """
    dashboard.save_settings({"dashboard": {"agent_denylist": ["codex"]}})

    result = dashboard.save_settings({"dashboard": {"agent_denylist": []}})

    assert result["ok"] is True
    assert dashboard_settings.dashboard.agent_denylist == []
    assert json.loads(user_config_path(DASHBOARD_FILE).read_text()) == {}


def test_save_applies_logging_level(dashboard: DashboardApp) -> None:
    """A new logging level is applied to the root logger immediately.

    Args:
        dashboard: Dashboard whose frontend is ready and MQTT is not started.
    """
    dashboard.save_settings({"logging": {"level": "DEBUG"}})

    assert logging.getLogger().level == logging.DEBUG


def test_save_reports_restart_required(dashboard: DashboardApp) -> None:
    """Changes that need a restart are reported.

    Args:
        dashboard: Dashboard whose frontend is ready and MQTT is not started.
    """
    result = dashboard.save_settings(
        {"dashboard": {"window_title": "Fleet", "stale_threshold": 60}}
    )

    assert result["restart_required"] == ["dashboard.window_title"]


def test_frontend_not_notified_before_ready(dashboard: DashboardApp) -> None:
    """Settings changes are not sent to a frontend that is not ready.

    Args:
        dashboard: Dashboard whose frontend is ready and MQTT is not started.
    """
    dashboard.ipc.is_ready = False

    dashboard.save_settings({"dashboard": {"stale_threshold": 60}})

    dashboard.window.invoke.assert_not_called()


def test_invalid_save_changes_nothing(dashboard: DashboardApp) -> None:
    """An invalid value is reported for its field and nothing is saved or applied.

    Args:
        dashboard: Dashboard whose frontend is ready and MQTT is not started.
    """
    result = dashboard.save_settings({"mqtt": {"port": 0}})

    assert result["ok"] is False
    assert result["field"] == "mqtt.port"
    assert result["file"] == "dashboard"
    assert not user_config_path(DASHBOARD_FILE).exists()
    assert dashboard_settings.mqtt.port == 1883
    dashboard.window.invoke.assert_not_called()


def test_environment_field_is_rejected(
    dashboard: DashboardApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A field set by an environment variable is reported as not saved.

    Args:
        dashboard: Dashboard whose frontend is ready and MQTT is not started.
        monkeypatch: Pytest monkeypatch fixture.
    """
    monkeypatch.setenv("VAUXHALL_MQTT_HOST", "env-broker")

    result = dashboard.save_settings({"mqtt": {"host": "b"}})

    assert result["ok"] is False
    assert result["field"] == "mqtt.host"


def test_mqtt_change_reconnects(dashboard: DashboardApp) -> None:
    """Broker changes close the subscriber and start one with the new settings.

    Args:
        dashboard: Dashboard whose frontend is ready and MQTT is not started.
    """
    old_subscriber = MagicMock()
    dashboard.mqtt = old_subscriber

    with patch("vauxhall.dashboard.app.DashboardSubscriber") as subscriber_type:
        result = dashboard.save_settings({"mqtt": {"host": "broker", "keepalive": 30}})

    assert result["reconnecting"] is True
    assert result["restart_required"] == []
    old_subscriber.close.assert_called_once_with(dashboard.mqtt_closer)
    subscriber_type.assert_called_once_with(
        dashboard.on_telemetry,
        ANY,
        "broker",
        1883,
    )
    subscriber_type.return_value.start.assert_called_once_with()
    assert dashboard.mqtt is subscriber_type.return_value
    assert dashboard_settings.mqtt.keepalive == 30


def test_second_mqtt_change_replaces_reconnected_subscriber(
    dashboard: DashboardApp,
) -> None:
    """A later broker change closes the subscriber started by the previous one.

    Args:
        dashboard: Dashboard whose frontend is ready and MQTT is not started.
    """
    dashboard.mqtt = MagicMock()
    first, second = MagicMock(), MagicMock()

    with patch(
        "vauxhall.dashboard.app.DashboardSubscriber", side_effect=[first, second]
    ):
        dashboard.save_settings({"mqtt": {"host": "one"}})
        dashboard.save_settings({"mqtt": {"host": "two"}})

    first.close.assert_called_once_with(dashboard.mqtt_closer)
    second.start.assert_called_once_with()
    assert dashboard.mqtt is second


def test_replaced_subscriber_status_is_dropped(dashboard: DashboardApp) -> None:
    """A status the closed subscriber posts after its replacement is dropped.

    Its network thread can be past its stopping check when it is closed.

    Args:
        dashboard: Dashboard whose frontend is ready and MQTT is not started.
    """
    dashboard.mqtt = MagicMock()

    with patch("vauxhall.dashboard.app.DashboardSubscriber") as subscriber_type:
        dashboard.save_settings({"mqtt": {"host": "one"}})
        dashboard.save_settings({"mqtt": {"host": "two"}})
    old_status, new_status = (args.args[1] for args in subscriber_type.call_args_list)
    dashboard.window.invoke.reset_mock()

    new_status("Connecting...")
    old_status("Connected to Agent Fleet")

    assert dashboard.window.invoke.call_args_list == [
        call("status-update", "Connecting...")
    ]
    assert dashboard.last_status == "Connecting..."


def test_reconnect_failure_keeps_saved_settings(dashboard: DashboardApp) -> None:
    """A subscriber that fails to start does not undo the saved settings.

    Args:
        dashboard: Dashboard whose frontend is ready and MQTT is not started.
    """
    dashboard.mqtt = MagicMock()

    with patch("vauxhall.dashboard.app.DashboardSubscriber") as subscriber_type:
        subscriber_type.return_value.start.side_effect = OSError("unreachable")
        result = dashboard.save_settings({"mqtt": {"port": 1884}})

    assert result["ok"] is True
    assert dashboard_settings.mqtt.port == 1884


def test_mqtt_change_before_start_does_not_reconnect(dashboard: DashboardApp) -> None:
    """Without a running subscriber, broker changes are only saved.

    Args:
        dashboard: Dashboard whose frontend is ready and MQTT is not started.
    """
    with patch("vauxhall.dashboard.app.DashboardSubscriber") as subscriber_type:
        result = dashboard.save_settings({"mqtt": {"port": 1884}})

    assert result["reconnecting"] is False
    subscriber_type.assert_not_called()


def test_update_hooks_writes_differing_mqtt_values(dashboard: DashboardApp) -> None:
    """Hook updates save only the MQTT values that differ from the hooks' values.

    Args:
        dashboard: Dashboard whose frontend is ready and MQTT is not started.
    """
    result = dashboard.save_settings(
        {"mqtt": {"host": "broker"}, "dashboard": {"stale_threshold": 300}},
        update_hooks=True,
    )

    assert result["hooks_updated"] is True
    assert json.loads(user_config_path(HOOKS_FILE).read_text()) == {
        "mqtt": {"host": "broker"}
    }


def test_update_hooks_without_dashboard_changes(dashboard: DashboardApp) -> None:
    """The hooks file can be brought in line with unchanged dashboard values.

    Args:
        dashboard: Dashboard whose frontend is ready and MQTT is not started.
    """
    hooks_path = write_user_file(HOOKS_FILE, '{"mqtt": {"port": 1884}}')

    result = dashboard.save_settings({}, update_hooks=True)

    assert result["ok"] is True
    assert result["hooks_updated"] is True
    assert json.loads(hooks_path.read_text()) == {}
    assert not user_config_path(DASHBOARD_FILE).exists()
    dashboard.window.invoke.assert_not_called()


def test_update_hooks_when_hooks_match_writes_nothing(
    dashboard: DashboardApp,
) -> None:
    """When the hooks already use the dashboard's MQTT values, nothing is written.

    Args:
        dashboard: Dashboard whose frontend is ready and MQTT is not started.
    """
    result = dashboard.save_settings(
        {"dashboard": {"stale_threshold": 300}}, update_hooks=True
    )

    assert result["ok"] is True
    assert result["hooks_updated"] is False
    assert not user_config_path(HOOKS_FILE).exists()


def test_update_hooks_syncs_tls_but_not_credentials(
    dashboard: DashboardApp, tmp_path: Path
) -> None:
    """The hooks learn where the broker is and whom to trust, not who the dashboard is.

    Args:
        dashboard: Dashboard whose frontend is ready and MQTT is not started.
        tmp_path: Pytest temporary directory.
    """
    ca_file = tmp_path / "ca.pem"
    ca_file.write_text("ca", encoding="utf-8")
    secret = tmp_path / "secret"
    secret.write_text("secret", encoding="utf-8")

    result = dashboard.save_settings(
        {
            "mqtt": {
                "tls": True,
                "ca_certs": str(ca_file),
                "username": "dashboard",
                "password_file": str(secret),
                "certfile": str(secret),
                "keyfile": str(secret),
            }
        },
        update_hooks=True,
    )

    assert result["ok"] is True
    assert json.loads(user_config_path(HOOKS_FILE).read_text()) == {
        "mqtt": {"tls": True, "ca_certs": str(ca_file)}
    }
    assert dashboard_settings.mqtt.username == "dashboard"


def test_settings_open_when_the_password_comes_from_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The password variable never breaks the dialog's default-config lookups.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
    """
    monkeypatch.setenv(PASSWORD_ENV, "pw")
    write_user_file(DASHBOARD_FILE, '{"mqtt": {"username": "dashboard"}}')
    write_user_file(HOOKS_FILE, '{"mqtt": {"username": "agent-host"}}')

    described = describe_settings(DashboardConfig.load())

    assert described["hooks_error"] is None
    assert {field["key"] for field in described["fields"]} >= {"mqtt.username"}


def test_hooks_file_rejection_is_not_blamed_on_a_dashboard_field(
    dashboard: DashboardApp, tmp_path: Path
) -> None:
    """Turning TLS off can break a hooks file that still has a certificate.

    The error names a hooks field, so no dashboard field is highlighted.

    Args:
        dashboard: Dashboard whose frontend is ready and MQTT is not started.
        tmp_path: Pytest temporary directory.
    """
    secret = tmp_path / "secret"
    secret.write_text("secret", encoding="utf-8")
    hooks = {"mqtt": {"tls": True, "certfile": str(secret), "keyfile": str(secret)}}
    write_user_file(HOOKS_FILE, json.dumps(hooks))

    result = dashboard.save_settings({"mqtt": {"port": 1884}}, update_hooks=True)

    assert result["ok"] is False
    assert result["file"] == "hooks"
    assert result["field"] is None
    assert "mqtt.certfile requires mqtt.tls" in result["error"]
    assert not user_config_path(DASHBOARD_FILE).exists()


def test_credential_change_alone_writes_nothing_to_hooks(
    dashboard: DashboardApp,
) -> None:
    """Changing only the dashboard's identity leaves the hooks file alone.

    Args:
        dashboard: Dashboard whose frontend is ready and MQTT is not started.
    """
    result = dashboard.save_settings(
        {"mqtt": {"username": "dashboard"}}, update_hooks=True
    )

    assert result["hooks_updated"] is False
    assert not user_config_path(HOOKS_FILE).exists()


def test_credential_change_reconnects(dashboard: DashboardApp) -> None:
    """A new identity takes effect by replacing the subscriber.

    Args:
        dashboard: Dashboard whose frontend is ready and MQTT is not started.
    """
    old_subscriber = MagicMock()
    dashboard.mqtt = old_subscriber

    with patch("vauxhall.dashboard.app.DashboardSubscriber") as subscriber_type:
        result = dashboard.save_settings({"mqtt": {"username": "dashboard"}})

    assert result["reconnecting"] is True
    old_subscriber.close.assert_called_once_with(dashboard.mqtt_closer)
    subscriber_type.return_value.start.assert_called_once_with()


def test_invalid_hooks_file_blocks_both_saves(dashboard: DashboardApp) -> None:
    """If the hooks file cannot be read, the dashboard file is not written either.

    Args:
        dashboard: Dashboard whose frontend is ready and MQTT is not started.
    """
    write_user_file(HOOKS_FILE, "{")

    result = dashboard.save_settings({"mqtt": {"host": "broker"}}, update_hooks=True)

    assert result["ok"] is False
    assert result["file"] == "hooks"
    assert not user_config_path(DASHBOARD_FILE).exists()
    assert dashboard_settings.mqtt.host == "localhost"


def test_hooks_file_is_ignored_without_update_hooks(dashboard: DashboardApp) -> None:
    """Without a hooks update, a malformed hooks file does not block saving.

    Args:
        dashboard: Dashboard whose frontend is ready and MQTT is not started.
    """
    write_user_file(HOOKS_FILE, "{")

    result = dashboard.save_settings({"dashboard": {"stale_threshold": 300}})

    assert result["ok"] is True
    assert result["hooks_updated"] is False


def test_hooks_write_failure_is_reported(dashboard: DashboardApp) -> None:
    """A hooks file that cannot be written is reported after the dashboard saves.

    Args:
        dashboard: Dashboard whose frontend is ready and MQTT is not started.
    """
    with patch(
        "vauxhall.dashboard.app.save_user_config",
        side_effect=[user_config_path(DASHBOARD_FILE), OSError("read-only")],
    ):
        result = dashboard.save_settings({"mqtt": {"host": "b"}}, update_hooks=True)

    assert result["ok"] is True
    assert result["hooks_updated"] is False
    assert result["hooks_error"] == "read-only"


def test_ipc_get_settings_returns_json() -> None:
    """The bridge returns the settings description as JSON."""
    described = json.loads(DashboardIPC().get_settings())

    assert len(described["fields"]) == 20


def test_ipc_get_settings_reports_malformed_file() -> None:
    """A malformed dashboard file is reported instead of raising."""
    write_user_file(DASHBOARD_FILE, '{"mqtt": 5}')

    described = json.loads(DashboardIPC().get_settings())

    assert "mqtt must be an object" in described["error"]


def test_ipc_get_settings_reports_an_unexpected_error(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Any other failure is logged with its traceback and reported to the window.

    Args:
        caplog: Pytest log capture fixture.
    """
    with (
        patch("vauxhall.dashboard.ipc.describe_settings", side_effect=TypeError("x")),
        caplog.at_level("ERROR"),
    ):
        described = json.loads(DashboardIPC().get_settings())

    assert "dashboard log" in described["error"]
    assert "Failed to describe settings" in caplog.text
    assert caplog.records[-1].exc_info is not None


def test_ipc_save_settings_forwards_request() -> None:
    """A valid request is passed to the save callback and its result returned."""
    callback = MagicMock(return_value={"ok": True})
    ipc = DashboardIPC(on_save_settings=callback)

    response = ipc.save_settings(
        json.dumps({"changes": {"mqtt": {"port": 1884}}, "update_hooks": True})
    )

    assert json.loads(response) == {"ok": True}
    callback.assert_called_once_with({"mqtt": {"port": 1884}}, update_hooks=True)

    ipc.save_settings('{"changes": {}}')
    callback.assert_called_with({}, update_hooks=False)


@pytest.mark.parametrize(
    "payload",
    [
        "not json",
        "[]",
        '{"changes": {"mqtt": 5}}',
        '{"changes": {}, "update_hooks": "yes"}',
    ],
)
def test_ipc_save_settings_rejects_invalid_requests(payload: str) -> None:
    """Malformed requests are rejected without calling the save callback.

    Args:
        payload: The case's payload.
    """
    callback = MagicMock()
    ipc = DashboardIPC(on_save_settings=callback)

    assert json.loads(ipc.save_settings(payload))["ok"] is False
    callback.assert_not_called()


def test_ipc_save_settings_reports_callback_failure() -> None:
    """An unexpected save failure is reported instead of raising."""
    ipc = DashboardIPC(on_save_settings=MagicMock(side_effect=RuntimeError("boom")))

    response = json.loads(ipc.save_settings('{"changes": {}}'))

    assert response == {"ok": False, "error": "Settings could not be saved"}


def test_update_hooks_refuses_a_file_valid_only_in_the_dashboard_environment(
    dashboard: DashboardApp, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Hooks don't see the dashboard's variables, so its TLS flag can't vouch.

    Args:
        dashboard: Dashboard whose frontend is ready and MQTT is not started.
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    monkeypatch.setenv("VAUXHALL_MQTT_TLS", "true")
    ca_file = tmp_path / "ca.pem"
    ca_file.write_text("ca", encoding="utf-8")

    result = dashboard.save_settings(
        {"mqtt": {"ca_certs": str(ca_file)}}, update_hooks=True
    )

    assert result["ok"] is False
    assert result["file"] == "hooks"
    assert "mqtt.ca_certs requires mqtt.tls" in result["error"]
    assert not user_config_path(HOOKS_FILE).exists()


def test_describe_settings_reports_hooks_mqtt_without_the_dashboard_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The hooks' values come from their file, not the dashboard's variables.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
    """
    monkeypatch.setenv("VAUXHALL_MQTT_HOST", "dashboard-broker")
    write_user_file(HOOKS_FILE, '{"mqtt": {"port": 1884}}')

    described = describe_settings(dashboard_settings)

    assert described["hooks_mqtt"]["host"] == MQTTConfig().host
    assert described["hooks_mqtt"]["port"] == 1884

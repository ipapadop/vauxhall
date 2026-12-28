# SPDX-FileCopyrightText: 2026 Yiannis Papadopoulos <2738325+ipapadop@users.noreply.github.com>
# SPDX-License-Identifier: MIT

"""Dashboard configuration for Vauxhall."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import ClassVar

from vauxhall.core.config import (
    ConfigResolver,
    LoggingConfig,
    MQTTConfig,
)


@dataclass
class UIConfig:
    """UI configuration for the dashboard."""

    port: int = field(default=8080, metadata={"min": 1, "max": 65535})
    debug: bool = False
    window_title: str = field(
        default="Vauxhall Agent Dashboard", metadata={"non_empty": True}
    )
    width: int = field(default=1000, metadata={"min": 320, "max": 16384})
    height: int = field(default=800, metadata={"min": 320, "max": 16384})
    stale_threshold: int = field(default=120, metadata={"min": 1, "max": 86400})
    pending_update_limit: int = field(default=500, metadata={"min": 1, "max": 10000})
    max_active_agents: int = field(default=100, metadata={"min": 1, "max": 1000})
    max_payload_bytes: int = field(
        default=65536, metadata={"min": 1024, "max": 1048576}
    )
    agent_denylist: list[str] = field(default_factory=list[str])
    # "auto" is Vulkan on Linux, where Qt's default OpenGL backend can leave
    # the window blank on Wayland, and Qt's own choice elsewhere.
    graphics_backend: str = field(
        default="auto", metadata={"choices": {"auto", "vulkan", "opengl", "software"}}
    )


@dataclass
class DashboardConfig:
    """Consolidated configuration for the dashboard."""

    mqtt: MQTTConfig = field(default_factory=MQTTConfig)
    logging: LoggingConfig = field(default_factory=LoggingConfig)
    dashboard: UIConfig = field(default_factory=UIConfig)

    SEARCHES_CURRENT_DIRECTORY: ClassVar[bool] = True
    SAVER_ENVIRONMENT_APPLIES: ClassVar[bool] = True

    @classmethod
    def load(
        cls,
        config_path: Path | None = None,
        environment: Mapping[str, str] | None = None,
    ) -> "DashboardConfig":
        """Load configuration from environment or file.

        Args:
            config_path: Optional path to the configuration file.
            environment: The environment variables that override the file,
                defaulting to the process environment.

        Returns:
            DashboardConfig: The loaded configuration.
        """
        resolver = ConfigResolver(
            "vauxhall_dashboard.json",
            config_path,
            search_current_directory=cls.SEARCHES_CURRENT_DIRECTORY,
            environment=environment,
        )

        return cls(
            mqtt=resolver.resolve_dataclass(MQTTConfig, "mqtt"),
            logging=resolver.resolve_dataclass(LoggingConfig, "logging"),
            dashboard=resolver.resolve_dataclass(UIConfig, "dashboard"),
        )


dashboard_settings = DashboardConfig.load()

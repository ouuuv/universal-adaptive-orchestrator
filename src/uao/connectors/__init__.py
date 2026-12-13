"""Connector registry: maps a manifest protocol to a connector implementation."""

from __future__ import annotations

from ..config import Settings
from ..errors import ConnectorError, ErrorCategory
from ..models import CapabilityManifest
from .a2a import A2AConnector
from .base import Connector, InvocationContext
from .builtin import BuiltinConnector
from .http import HttpConnector
from .human import HumanConnector
from .mcp import McpConnector
from .process import ProcessConnector

CONNECTORS: dict[str, type[Connector]] = {
    "builtin": BuiltinConnector,
    "process-json-stdio": ProcessConnector,
    "process": ProcessConnector,
    "http": HttpConnector,
    "rest": HttpConnector,
    "human": HumanConnector,
    "mcp": McpConnector,
    "a2a": A2AConnector,
}


class ConnectorRegistry:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def create(self, manifest: CapabilityManifest) -> Connector:
        connector_cls = CONNECTORS.get(manifest.protocol)
        if connector_cls is None:
            raise ConnectorError(
                f"unsupported protocol: {manifest.protocol}",
                category=ErrorCategory.UNSUPPORTED_OPERATION,
            )
        return connector_cls(manifest, self.settings)

    @staticmethod
    def protocols() -> list[str]:
        return sorted(CONNECTORS)


__all__ = [
    "Connector",
    "ConnectorRegistry",
    "InvocationContext",
    "BuiltinConnector",
    "ProcessConnector",
    "HttpConnector",
    "HumanConnector",
    "McpConnector",
    "A2AConnector",
]

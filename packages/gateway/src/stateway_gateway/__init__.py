"""MCP tool gateway: disabled-by-default catalog, description approval, per-agent allowlists."""

from .catalog import (
    CatalogEntry,
    CatalogError,
    CatalogFile,
    DiscoveryReport,
    ToolCatalog,
    ToolDescriptor,
    descriptor_digest,
)
from .gateway import (
    USER_META,
    DenialCode,
    Gateway,
    GatewayDenied,
    McpClientConnection,
    McpConnection,
    ToolOutcome,
)

__all__ = [
    "USER_META",
    "CatalogEntry",
    "CatalogError",
    "CatalogFile",
    "DenialCode",
    "DiscoveryReport",
    "Gateway",
    "GatewayDenied",
    "McpClientConnection",
    "McpConnection",
    "ToolCatalog",
    "ToolDescriptor",
    "ToolOutcome",
    "descriptor_digest",
]

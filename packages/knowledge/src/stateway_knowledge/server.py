"""A folder source as an MCP server with one search tool."""

import re
from pathlib import Path

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.transport_security import TransportSecuritySettings

from .folder import FolderSource
from .results import USER_META, SearchResults

__all__ = ["build_folder_server", "serve_folder"]

_NAME = re.compile(r"[a-z][a-z0-9_]{0,55}")


def build_folder_server(name: str, root: Path) -> MCPServer:
    """An MCP server whose tool ``search_<name>`` searches the files under ``root``.

    The person the call is for comes from the call's ``_meta``, where the stateway gateway
    puts it, and never from an argument a model could write."""
    if not _NAME.fullmatch(name):
        raise ValueError("A source name is lowercase letters, digits and underscores")
    source = FolderSource(root)
    server = MCPServer(f"knowledge-{name}")

    @server.tool(
        name=f"search_{name}",
        description=(
            f"Search the {name} documents by keyword. Returns matching passages, each with "
            "an id to cite."
        ),
    )
    def search(query: str, ctx: Context, limit: int = 5) -> SearchResults:
        stated = ctx.request_context.meta.get(USER_META) if ctx.request_context.meta else None
        user = stated if isinstance(stated, str) and stated else None
        return source.search(query, user=user, limit=limit)

    return server


def serve_folder(name: str, root: Path, *, host: str, port: int, allowed_hosts: list[str]) -> None:
    """Serve the source over Streamable HTTP at ``/mcp`` until interrupted."""
    build_folder_server(name, root).run(
        "streamable-http",
        host=host,
        port=port,
        streamable_http_path="/mcp",
        stateless_http=True,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True, allowed_hosts=allowed_hosts
        ),
    )

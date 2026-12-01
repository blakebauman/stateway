"""A small MCP server over an in-memory document store."""

from mcp.server.mcpserver import MCPServer

__all__ = ["SAMPLE_DOCUMENTS", "build_docs_server"]

SAMPLE_DOCUMENTS = {
    "docs/onboarding.md": "New hires request repository access in their first week.",
    "docs/oncall.md": "The on-call rotation changes every Monday.",
}


def build_docs_server(documents: dict[str, str]) -> MCPServer:
    """Expose list, read, write and delete tools. ``delete_doc`` exists on the server but is
    never enabled in the gateway catalog, so no agent can see it."""
    server = MCPServer("docs")

    @server.tool()
    def list_docs() -> str:
        """List the available documents."""
        return "\n".join(sorted(documents))

    @server.tool()
    def read_doc(path: str) -> str:
        """Read a document by path."""
        if path not in documents:
            raise ValueError(f"No document at {path}")
        return documents[path]

    @server.tool()
    def write_doc(path: str, content: str) -> str:
        """Replace a document's content."""
        documents[path] = content
        return f"Wrote {len(content)} characters to {path}"

    @server.tool()
    def delete_doc(path: str) -> str:
        """Delete a document."""
        documents.pop(path, None)
        return f"Deleted {path}"

    return server

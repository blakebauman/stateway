# stateway-gateway

An MCP tool gateway. Discovered tools start **disabled**. An owner enables a tool and
declares which of its arguments are policy inputs. Any change to a tool's description or
input schema hides the tool until the owner approves the new digest. Each agent sees only
the usable tools on its allowlist.

```python
from stateway_gateway import Gateway, McpClientConnection, ToolCatalog

async with McpClientConnection("https://mcp.example.com/mcp") as connection:
    catalog = ToolCatalog()
    catalog.discover("docs", await connection.list_tools())
    catalog.enable("read_doc", owner="docs-team", policy_inputs={"path": "string"})
    gateway = Gateway(
        catalog,
        allowlists={"docs-assistant": frozenset({"read_doc"})},
        connections={"docs": connection},
    )
    await gateway.call("docs-assistant", "read_doc", {"path": "docs/a.md"})
```

`McpClientConnection` also accepts an in-process MCP server, which the tests and the example
use. Calls to hidden tools raise `GatewayDenied` with a code (`unknown_tool`,
`tool_disabled`, `description_unapproved`, `not_allowlisted`). An optional `redact` function
filters result text. The gateway decides what an agent can *see*; the decision point in
`stateway-policy` decides whether each call fits the session (ADR-0002).

Format: [docs/formats.md](docs/formats.md).

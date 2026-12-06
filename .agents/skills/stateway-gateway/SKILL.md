---
name: stateway-gateway
description: Change the stateway MCP tool catalog, per-agent visibility, description approval, upstream connections or the service's MCP proxy.
---

# MCP gateway

`ToolCatalog` in `packages/gateway/src/stateway_gateway/catalog.py` holds every discovered tool.
`discover` adds new tools disabled. A changed description gets a new `descriptor_digest` and the
tool stops being usable until the owner calls `approve_description`. `enable` approves the
current digest and sets the declared `policy_inputs`, which must be tool arguments. Those inputs
are the only argument fields policy can see or record, so declare as few as policy needs.

`Gateway.denial` in `gateway.py` is the capability plane. A tool is visible only when it is in the
catalog, enabled, its current description is approved and it is on the agent's allowlist; unknown
agents see nothing. The denial codes (`unknown_tool`, `tool_disabled`, `description_unapproved`,
`server_unverified`, `not_allowlisted`) are passed to `Enforcer.enforce` as `hidden`, so they
are recorded as denials in the decision log. `Gateway.call` re-checks visibility, bounds the
upstream call by `call_timeout_seconds`, applies the optional redactor and truncates output at
64 KiB. Upstream failures and timeouts become error results, not exceptions.

`Gateway.call` takes the verified `user` and sends it only when the tool's entry has
`passes_user`, in the call's `_meta` under `USER_META`. Never put the user in the arguments: the
model writes those. An entry's `knowledge` names the source a tool searches; the service's
`ToolCalls` presents that reply with `stateway_knowledge.present` (ADR-0013).

Discovery fails closed. `McpClientConnection.list_tools` drops a descriptor the catalog can't
represent on its own, `ToolCatalog.discover` checks a whole listing before changing anything,
and when a server's listing fails the service calls `Gateway.mark_unverified`, hiding all its
tools until a later check calls `mark_verified`. `Gateway.allowlists` is swapped by the
service's `SIGHUP` reload.

In the harness, `GatewayToolSource` in `packages/harness/src/stateway_harness/tools.py` adapts the
gateway; in central mode, `build_app` in `packages/service/src/stateway_service/app.py` serves it
over stateless Streamable HTTP at `/mcp` with DNS-rebinding protection from `allowed_hosts` and
`allowed_origins`. Both validate arguments against the tool's JSON Schema before policy runs.
Keep `list_tools` and `call_tool` agreeing on visibility.

A change to `CatalogFile` or its entries is a format change; follow
[stateway-formats](../stateway-formats/SKILL.md). Run
`uv run pytest packages/gateway/tests/test_gateway.py` and
`packages/service/tests/test_service.py::test_mcp_proxy_enforces_intent_and_records_every_call`.
See [ADR-0002](../../../docs/architecture/adr/0002-gateway-placement.md).

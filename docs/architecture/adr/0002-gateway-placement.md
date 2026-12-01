# ADR-0002: The tool gateway is a library that can also run as a central MCP proxy

**Status:** proposed, 2026-11-30

## Context

Uber runs one central MCP gateway: tools start disabled, owners approve every description
change, and access policies apply per server with per-tool overrides [U-GW]. Uber's
*behavioral* checks, by contrast, are embedded hooks and "not a standalone security gateway"
[U-SEC]. The brief asks for per-agent allowlists, with new tools disabled by default.
Separately, managed MCP portals exist that curate tools per portal and apply identity-based
access policies. Cloudflare's MCP server portals are an example: open beta, with
`default_disabled` mappings and data-loss-prevention scanning when traffic is routed through
its secure web gateway (Cloudflare docs, checked 2026-11-30).

## Options

| Option | For | Against |
|---|---|---|
| **Library in the harness process, with the same code deployable as a central Streamable HTTP proxy** | No network hop for a single agent. One codebase. The central mode serves many agents and non-Python clients. | Two deployment shapes to test. |
| Central proxy only | One place to enforce and observe. | Every local run and test needs a service. Adds latency and a failure point even for the offline example. |
| Managed portal only | Identity, data-loss prevention and logging come built in. | Its policies are per user or per portal, not per agent and *intent*. Vendor-specific. Can't enforce stateway's catalog-approval workflow. |
| Hooks only, no gateway | Simplest. | No shared tool catalog, no description-change control, no reuse of allowlists across agents. |

## Decision

`stateway-gateway` exposes `Gateway.visible_tools(agent)` and `Gateway.call(agent, tool, args)`.
The harness calls it in-process. The same package runs as a central proxy speaking MCP over
Streamable HTTP, with `/health` and `/ready` endpoints. In both modes the gateway enforces the
catalog state (disabled by default, approved description digest) and the per-agent
allowlist.

The PEP still asks the decision point about each call. **The gateway decides what an agent
may see; the decision point decides whether this particular call fits the session.**

A managed portal may sit *in front of* the central proxy to handle user authentication and
data-loss prevention, as defence in depth. It does not replace either layer.

## Why the others lost

- **Central-only:** it taxes the common single-agent case.
- **Portal-only:** it can't express intents.
- **Hooks-only:** it loses the capability-plane controls that [U-GW] shows are needed.

## Consequences

The tool catalog persists independently of the harness: a file store locally, an object
store in service mode. Description digests use SHA-256 over the canonical JSON of each tool
definition.

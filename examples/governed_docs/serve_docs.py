"""Serve the example docs MCP server over Streamable HTTP, as an upstream for central mode.

Run with ``python -m examples.governed_docs.serve_docs [--host HOST] [--port PORT]``. It needs
only the ``mcp`` package, so it also runs inside the service image. The documents live in
memory and reset on restart.
"""

import argparse

from mcp.server.transport_security import TransportSecuritySettings

from .docs_server import SAMPLE_DOCUMENTS, build_docs_server


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="serve_docs")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8081)
    parser.add_argument(
        "--allowed-host",
        action="append",
        default=["127.0.0.1:*", "localhost:*"],
        help="Host header to accept, for DNS-rebinding protection (repeatable)",
    )
    args = parser.parse_args(argv)
    server = build_docs_server(dict(SAMPLE_DOCUMENTS))
    server.run(
        "streamable-http",
        host=args.host,
        port=args.port,
        streamable_http_path="/mcp",
        stateless_http=True,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True, allowed_hosts=args.allowed_host
        ),
    )


if __name__ == "__main__":
    main()

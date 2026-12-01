"""``stateway serve --config PATH``: run the central service."""

import argparse
import sys
from pathlib import Path

import uvicorn

from .app import build_app
from .config import ConfigurationError, dependencies, load_config

__all__ = ["main"]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="stateway")
    commands = parser.add_subparsers(dest="command", required=True)
    serve = commands.add_parser("serve", help="Run the gateway proxy and decision API")
    serve.add_argument("--config", type=Path, required=True)
    serve.add_argument("--host")
    serve.add_argument("--port", type=int)
    args = parser.parse_args(argv)
    try:
        config = load_config(args.config)
        app = build_app(dependencies(config, config_path=args.config))
    except (ConfigurationError, OSError, ValueError) as error:
        print(f"stateway: {error}", file=sys.stderr)
        return 2
    uvicorn.run(
        app,
        host=args.host or config.host,
        port=args.port or config.port,
        proxy_headers=False,
        server_header=False,
        limit_concurrency=config.max_concurrent_requests,
        log_level="info",
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())

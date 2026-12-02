"""The ``stateway`` command: run the central service and verify its decision log.

- ``stateway serve --config PATH`` runs the service.
- ``stateway verify-log --config PATH`` checks the local log and every shipped copy.
- ``stateway verify-segments DESTINATION`` checks a shipped copy from storage alone.
- ``stateway approvals list|approve|deny`` lists and decides pending approvals on a running
  service, as an approver. The token comes from ``STATEWAY_TOKEN``, never the command line.

The verify commands exit 0 when everything verifies, 1 when a check fails and 2 when the
arguments or configuration are unusable. They print a JSON report, take no locks and only
read, so they can run while the service is writing.
"""

import argparse
import asyncio
import ipaddress
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from functools import partial
from pathlib import Path

import uvicorn
from stateway_policy import DecisionLogError, cross_verify, verify_decision_log, verify_segments

from .app import build_app
from .config import (
    ConfigurationError,
    Destination,
    dependencies,
    load_config,
    shipping_destinations,
)
from .storage import store_from_url

__all__ = ["main"]

type Report = dict[str, dict[str, object]]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="stateway")
    commands = parser.add_subparsers(dest="command", required=True)
    serve = commands.add_parser("serve", help="Run the gateway proxy and decision API")
    serve.add_argument("--config", type=Path, required=True)
    serve.add_argument("--host")
    serve.add_argument("--port", type=int)
    local = commands.add_parser(
        "verify-log", help="Verify the local decision log and each shipped copy"
    )
    local.add_argument("--config", type=Path, required=True)
    shipped = commands.add_parser(
        "verify-segments", help="Verify a shipped decision log from storage alone"
    )
    shipped.add_argument("destination", help="s3://bucket/prefix or file:///path, as shipped to")
    shipped.add_argument("--tenant", default="default", help="the deployment's tenant_id")
    shipped.add_argument("--log-id", default="default", help="the [shipping] log_id")
    shipped.add_argument("--endpoint-url", help="for S3-compatible storage other than AWS")
    shipped.add_argument("--region")
    approvals = commands.add_parser("approvals", help="List or decide pending approvals")
    approvals.add_argument("--url", default=os.environ.get("STATEWAY_URL", "http://127.0.0.1:8080"))
    actions = approvals.add_subparsers(dest="action", required=True)
    actions.add_parser("list", help="List pending approvals")
    for verb in ("approve", "deny"):
        action = actions.add_parser(verb, help=f"{verb.capitalize()} a pending approval")
        action.add_argument("decision_id")
        action.add_argument("--reason", required=True)
    args = parser.parse_args(argv)
    if args.command == "approvals":
        return _approvals(args)
    if args.command == "verify-log":
        return _run(lambda: _verify_log(args.config))
    if args.command == "verify-segments":
        return _run(lambda: _verify_segments(args))
    return _serve(args)


def _approvals(args: argparse.Namespace) -> int:
    """Call the approval routes as the approver whose token is in ``STATEWAY_TOKEN``.
    Prints the service's JSON; exits 1 when the service refuses, for example 409 when the
    approval is no longer pending."""
    token = os.environ.get("STATEWAY_TOKEN")
    if not token:
        print("stateway: set STATEWAY_TOKEN to an approver token", file=sys.stderr)
        return 2
    base = args.url.rstrip("/")
    if not base.startswith(("http://", "https://")):
        print("stateway: --url must be http:// or https://", file=sys.stderr)
        return 2
    if base.startswith("http://") and not _loopback(base):
        # The approver token would cross the network in clear text.
        print("stateway: use https:// for a service that isn't on this host", file=sys.stderr)
        return 2
    url, body = f"{base}/v1/approvals", None
    if args.action != "list":
        url = f"{url}/{urllib.parse.quote(args.decision_id, safe='')}"
        body = json.dumps({"approved": args.action == "approve", "reason": args.reason}).encode()
    request = urllib.request.Request(  # noqa: S310 - the scheme is checked above
        url,
        data=body,
        method="GET" if body is None else "POST",
        headers={"authorization": f"Bearer {token}", "content-type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310
            print(json.dumps(json.loads(response.read()), indent=2))
            return 0
    except urllib.error.HTTPError as error:
        print(f"stateway: {error.code} {error.read().decode(errors='replace')}", file=sys.stderr)
        return 1
    except (urllib.error.URLError, OSError) as error:
        print(f"stateway: {error}", file=sys.stderr)
        return 2


def _loopback(url: str) -> bool:
    host = urllib.parse.urlsplit(url).hostname or ""
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _serve(args: argparse.Namespace) -> int:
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


def _run(verify: Callable[[], Report]) -> int:
    try:
        report = verify()
    except (ConfigurationError, OSError, ValueError) as error:
        print(f"stateway: {error}", file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2))
    return 0 if all(check["ok"] for check in report.values()) else 1


def _check(report: Report, name: str, count: Callable[[], int]) -> None:
    try:
        report[name] = {"ok": True, "records": count()}
    except (DecisionLogError, OSError, ValueError) as error:
        report[name] = {"ok": False, "error": str(error)}


def _verify_log(path: Path) -> Report:
    """The local chain, then each destination's chain checked against the local log."""
    config = load_config(path)
    destinations = shipping_destinations(config)
    log = config.decision_log
    report: Report = {}
    if log.exists():
        _check(report, "local", lambda: verify_decision_log(log))
    else:
        report["local"] = {"ok": True, "records": 0}
    for destination in destinations:
        _check(report, destination.name, partial(_against_local, log, destination))
    return report


def _against_local(log: Path, destination: Destination) -> int:
    """Verify the shipped chain and that the local log agrees with it."""
    store, prefix, log_id = destination.store, destination.prefix, destination.log_id
    if log.exists():
        return asyncio.run(cross_verify(log, store, prefix=prefix, log_id=log_id))
    shipped = asyncio.run(verify_segments(store, prefix=prefix, log_id=log_id))
    if shipped:
        raise DecisionLogError(f"The local log is missing, but {shipped} records were shipped")
    return 0


def _verify_segments(args: argparse.Namespace) -> Report:
    store, prefix = store_from_url(
        args.destination, endpoint_url=args.endpoint_url, region=args.region
    )
    report: Report = {}
    _check(
        report,
        "segments",
        lambda: asyncio.run(
            verify_segments(store, prefix=f"{prefix}/{args.tenant}", log_id=args.log_id)
        ),
    )
    return report


if __name__ == "__main__":
    sys.exit(main())

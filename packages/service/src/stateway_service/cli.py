"""The ``stateway`` command: run the central service and verify its decision log.

- ``stateway serve --config PATH`` runs the service.
- ``stateway verify-log --config PATH`` checks the local log and every shipped copy.
- ``stateway verify-segments DESTINATION`` checks a shipped copy from storage alone.
- ``stateway check [--manifest PATH]`` validates an app's manifest, registry, skills and tool
  lock without the network.
- ``stateway build --out DIR [--server NAME=URL] [--update-lock]`` builds the app into a
  pinned release directory and prints its ``release_digest``.
- ``stateway init [DIR]`` writes a starting manifest, registry and skill.
- ``stateway dev`` builds the app and runs it on this machine with hosted runs on, for
  development only.
- ``stateway approvals list|approve|deny`` lists and decides pending approvals on a running
  service, as an approver. The token comes from ``STATEWAY_TOKEN``, never the command line.

The verify, check and build commands exit 0 on success, 1 when a check fails and 2 when the
arguments or configuration are unusable. They print a JSON report, take no locks and only
read, so they can run while the service is writing.
"""

import argparse
import asyncio
import importlib
import ipaddress
import json
import logging
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from functools import partial
from pathlib import Path

import uvicorn
from stateway_policy import DecisionLogError, cross_verify, verify_decision_log, verify_segments

from .app import build_app
from .authoring import Authoring
from .config import (
    ConfigurationError,
    Destination,
    dependencies,
    load_config,
    shipping_destinations,
)
from .dev import CALLER, init_app, prepare_dev, rebuild_dev
from .manifest import MANIFEST_NAME
from .release import BuildError, build_release, check_app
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
    check = commands.add_parser("check", help="Validate an app without the network")
    check.add_argument("--manifest", type=Path, default=Path(MANIFEST_NAME))
    build = commands.add_parser("build", help="Build an app into a pinned release directory")
    build.add_argument("--manifest", type=Path, default=Path(MANIFEST_NAME))
    build.add_argument("--out", type=Path, required=True, help="an empty or new directory")
    build.add_argument(
        "--server",
        action="append",
        default=[],
        metavar="NAME=URL",
        help="where to reach an upstream server; overrides [dev] in the manifest",
    )
    build.add_argument(
        "--update-lock",
        action="store_true",
        help="rewrite stateway.lock from what the servers offer now, for review",
    )
    init = commands.add_parser("init", help="Write a starting manifest, registry and skill")
    init.add_argument("directory", type=Path, nargs="?", default=Path("."))
    dev = commands.add_parser("dev", help="Build the app and run it locally, for development")
    dev.add_argument("--manifest", type=Path, default=Path(MANIFEST_NAME))
    dev.add_argument("--dir", type=Path, default=Path(".stateway/dev"), help="local state")
    dev.add_argument("--port", type=int)
    dev.add_argument(
        "--workbench",
        type=Path,
        help="a built workbench directory to serve at /workbench (default: the packaged one)",
    )
    approvals = commands.add_parser("approvals", help="List or decide pending approvals")
    approvals.add_argument("--url", default=os.environ.get("STATEWAY_URL", "http://127.0.0.1:8080"))
    actions = approvals.add_subparsers(dest="action", required=True)
    actions.add_parser("list", help="List pending approvals")
    for verb in ("approve", "deny"):
        action = actions.add_parser(verb, help=f"{verb.capitalize()} a pending approval")
        action.add_argument("decision_id")
        action.add_argument("--reason", required=True)
    slack = commands.add_parser("slack", help="Run the Slack channel against a service")
    slack.add_argument("--config", type=Path, required=True, help="channels.toml")
    knowledge = commands.add_parser("knowledge", help="Run a knowledge source")
    sources = knowledge.add_subparsers(dest="action", required=True)
    folder = sources.add_parser("serve", help="Serve keyword search over a folder of files")
    folder.add_argument("--name", required=True, help="the source's name; the tool is search_NAME")
    folder.add_argument("--dir", type=Path, required=True, help="the folder of documents")
    folder.add_argument("--host", default="127.0.0.1")
    folder.add_argument("--port", type=int, default=8082)
    folder.add_argument(
        "--allowed-host",
        action="append",
        default=["127.0.0.1:*", "localhost:*"],
        help="Host header to accept, for DNS-rebinding protection (repeatable)",
    )
    args = parser.parse_args(argv)
    if args.command == "knowledge":
        return _knowledge(args)
    if args.command == "slack":
        return _slack(args)
    if args.command == "approvals":
        return _approvals(args)
    if args.command == "init":
        return _init(args)
    if args.command == "dev":
        return _dev(args)
    if args.command == "check":
        return _check_app(args)
    if args.command == "build":
        return _build(args)
    if args.command == "verify-log":
        return _run(lambda: _verify_log(args.config))
    if args.command == "verify-segments":
        return _run(lambda: _verify_segments(args))
    return _serve(args)


def _knowledge(args: argparse.Namespace) -> int:
    """Serve a folder of documents as a knowledge source, at ``/mcp``."""
    from stateway_knowledge import serve_folder

    try:
        serve_folder(
            args.name, args.dir, host=args.host, port=args.port, allowed_hosts=args.allowed_host
        )
    except (OSError, ValueError) as error:
        print(f"stateway knowledge: {error}", file=sys.stderr)
        return 2
    return 0


def _slack(args: argparse.Namespace) -> int:
    """Run the Slack channel. It is a client of the service and a separate distribution, so
    a service image without ``stateway-channels`` has no chat code in it."""
    try:
        channels = importlib.import_module("stateway_channels")
    except ImportError:
        print("stateway slack needs the stateway-channels distribution", file=sys.stderr)
        return 2
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        config = channels.load_channels(args.config)
        asyncio.run(channels.run_slack(config, os.environ))
    except (OSError, ValueError, RuntimeError) as error:
        print(f"stateway slack: {error}", file=sys.stderr)
        return 2
    return 0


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


def _check_app(args: argparse.Namespace) -> int:
    if not args.manifest.is_file():
        print(f"stateway: no manifest at {args.manifest}", file=sys.stderr)
        return 2
    problems = check_app(args.manifest)
    for problem in problems:
        print(f"stateway: {problem}", file=sys.stderr)
    if not problems:
        print(f"{args.manifest}: ok")
    return 1 if problems else 0


def _build(args: argparse.Namespace) -> int:
    if not args.manifest.is_file():
        print(f"stateway: no manifest at {args.manifest}", file=sys.stderr)
        return 2
    servers: dict[str, str] = {}
    for item in args.server:
        name, separator, url = item.partition("=")
        if not separator or not name or not url:
            print("stateway: --server takes NAME=URL", file=sys.stderr)
            return 2
        servers[name] = url
    try:
        built = asyncio.run(
            build_release(args.manifest, args.out, servers=servers, update_lock=args.update_lock)
        )
    except BuildError as error:
        for problem in error.problems:
            print(f"stateway: {problem}", file=sys.stderr)
        return 1
    print(
        json.dumps(
            {
                "release": str(built.directory),
                "release_digest": built.digest,
                "app": built.release.app,
                "version": built.release.version,
            },
            indent=2,
        )
    )
    return 0


def _init(args: argparse.Namespace) -> int:
    try:
        written = init_app(args.directory, today=datetime.now(UTC).date().isoformat())
    except OSError as error:
        print(f"stateway: {error}", file=sys.stderr)
        return 2
    for path in written:
        print(f"wrote {path}")
    print("Edit the placeholders, then run `stateway build --out release --update-lock`.")
    return 0


def _dev(args: argparse.Namespace) -> int:
    if not args.manifest.is_file():
        print(f"stateway: no manifest at {args.manifest}", file=sys.stderr)
        return 2
    try:
        local = asyncio.run(
            prepare_dev(args.manifest, args.dir, port=args.port, workbench=args.workbench)
        )
        config = load_config(local.config)
        service = dependencies(config, local.environ, config_path=local.config)
        # Authoring exists only here: `stateway serve` has no route that edits an app.
        authoring = Authoring(
            args.manifest,
            lambda update_lock: rebuild_dev(
                args.manifest,
                args.dir,
                port=local.port,
                workbench=args.workbench,
                update_lock=update_lock,
            ),
            subject=CALLER,
        )
        app = build_app(replace(service, authoring=authoring))
    except BuildError as error:
        for problem in error.problems:
            print(f"stateway: {problem}", file=sys.stderr)
        return 1
    except (ConfigurationError, OSError, ValueError) as error:
        print(f"stateway: {error}", file=sys.stderr)
        return 2
    url = f"http://127.0.0.1:{local.port}"
    print(f"stateway dev: {url} serving agents {', '.join(local.agents)}")
    print(f"  caller token:   {local.caller_token}")
    print(f"  approver token: {local.approver_token}")
    if local.workbench:
        # The token rides in the fragment, which a browser never sends to a server.
        token = local.caller_token.read_text(encoding="utf-8").strip()
        print(f"  workbench:      {url}/workbench/#token={token}")
        # A second person decides approvals, so that link carries the approver's token.
        approver = local.approver_token.read_text(encoding="utf-8").strip()
        print(f"  approvals:      {url}/workbench/approvals#token={approver}")
    print(
        f'  start a run:    curl -s {url}/v1/runs -H "authorization: Bearer '
        f'$(cat {local.caller_token})" -d \'{{"agent": "{local.agents[0]}", '
        '"intent": "...", "input": "..."}\''
    )
    uvicorn.run(
        app,
        host="127.0.0.1",
        port=local.port,
        proxy_headers=False,
        server_header=False,
        limit_concurrency=config.max_concurrent_requests,
        log_level="info",
    )
    return 0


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

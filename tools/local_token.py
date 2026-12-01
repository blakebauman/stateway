"""Mint a token for the local central-mode stack, signed with ``build/local/signing-key.pem``.

    python -m tools.local_token --intent answer_question
    python -m tools.local_token --intent update_docs --user dana@example.com
    python -m tools.local_token --approver

An agent token binds the session intent, and ``--user`` makes it a delegated token (RFC 8693
``act``): the user is the subject and the agent acts for them. An approver token can only use
the approval routes. Tokens are for local use only and expire after ``--hours``.
"""

import argparse
import sys
import time
from pathlib import Path

import jwt

from tools.local_service import (
    AGENT_SUBJECT,
    APPROVER_SUBJECT,
    AUDIENCE,
    INTENT_CLAIM,
    ISSUER,
    KEY_ID,
    OUT,
    signing_key,
)


def mint(
    out: Path,
    *,
    intent: str | None = None,
    user: str | None = None,
    approver: bool = False,
    hours: float = 8,
) -> str:
    now = int(time.time())
    claims: dict[str, object] = {
        "iss": ISSUER,
        "aud": AUDIENCE,
        "iat": now,
        "exp": now + int(hours * 3600),
    }
    if approver:
        if intent is not None or user is not None:
            raise ValueError("An approver token takes no intent or user")
        claims["sub"] = APPROVER_SUBJECT
    else:
        if intent is None:
            raise ValueError("An agent token needs --intent")
        claims[INTENT_CLAIM] = intent
        if user is None:
            claims["sub"] = AGENT_SUBJECT
        else:
            claims["sub"] = user
            claims["act"] = {"sub": AGENT_SUBJECT}
    return jwt.encode(claims, signing_key(out), algorithm="ES256", headers={"kid": KEY_ID})


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="local_token")
    parser.add_argument("--intent", help="the session intent an agent token binds")
    parser.add_argument("--user", help="the user a delegated agent token acts for")
    parser.add_argument("--approver", action="store_true", help="mint an approver token")
    parser.add_argument("--hours", type=float, default=8)
    args = parser.parse_args(argv)
    if not (OUT / "signing-key.pem").exists():
        print("local_token: run `make local` (or `make serve`) first", file=sys.stderr)
        return 2
    try:
        token = mint(
            OUT, intent=args.intent, user=args.user, approver=args.approver, hours=args.hours
        )
    except ValueError as error:
        print(f"local_token: {error}", file=sys.stderr)
        return 2
    print(token)
    return 0


if __name__ == "__main__":
    sys.exit(main())

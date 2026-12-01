"""Verified caller identity. The agent ID always comes from a verified subject, never from a
request header or body the caller controls."""

import asyncio
import hashlib
import hmac
from collections.abc import Mapping
from dataclasses import dataclass
from time import monotonic
from typing import Protocol

import jwt
from jwt import PyJWKClient, PyJWKClientConnectionError, PyJWKSet

__all__ = [
    "Caller",
    "IdentityMap",
    "IdentityVerifier",
    "JwtVerifier",
    "StaticTokenVerifier",
    "hash_token",
]


@dataclass(frozen=True, slots=True)
class Caller:
    """A verified caller. ``subject`` identifies the agent or approver; ``on_behalf_of`` is
    the user an agent acts for, present only when the token carries a delegation. ``intent``
    is the session intent the token binds, present only when the verifier reads one."""

    subject: str
    on_behalf_of: str | None = None
    intent: str | None = None


class IdentityVerifier(Protocol):
    async def verify(self, headers: Mapping[str, str]) -> Caller | None:
        """Return the verified caller, or None when the caller is not authenticated."""
        ...


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _bearer(headers: Mapping[str, str], header: str) -> str | None:
    value = headers.get(header)
    if value is None:
        return None
    if header == "authorization":
        scheme, _, token = value.partition(" ")
        return token.strip() or None if scheme.lower() == "bearer" else None
    return value.strip() or None


class StaticTokenVerifier:
    """Bearer tokens for local and test use. Only SHA-256 hashes are held, and every
    configured hash is compared in constant time."""

    def __init__(self, token_hashes: Mapping[str, str]) -> None:
        self._hashes = tuple((digest.lower(), subject) for digest, subject in token_hashes.items())

    async def verify(self, headers: Mapping[str, str]) -> Caller | None:
        token = _bearer(headers, "authorization")
        if token is None:
            return None
        presented = hash_token(token)
        match: str | None = None
        for digest, subject in self._hashes:
            if hmac.compare_digest(presented, digest):
                match = subject
        return Caller(match) if match is not None else None


class JwtVerifier:
    """Verify a signed JWT issued by an identity-aware proxy in front of the service.

    Signature, expiry, audience and issuer are all required. Only asymmetric algorithms are
    accepted, so a shared secret can never be used to mint identities.
    """

    def __init__(
        self,
        keys: PyJWKClient | PyJWKSet,
        *,
        audience: str,
        issuer: str,
        header: str = "authorization",
        subject_claim: str = "sub",
        algorithms: tuple[str, ...] = ("RS256", "ES256"),
        required_claims: Mapping[str, str] | None = None,
        intent_claim: str | None = None,
    ) -> None:
        """With ``intent_claim``, every token must carry the session intent in that claim,
        and the agent cannot choose another one per call."""
        if not set(algorithms) <= {"RS256", "RS384", "RS512", "ES256", "ES384", "PS256"}:
            raise ValueError("Only asymmetric JWT algorithms are allowed")
        self._keys = keys
        self._audience = audience
        self._issuer = issuer
        self._header = header.lower()
        self._claim = subject_claim
        self._algorithms = list(algorithms)
        self._required = dict(required_claims or {})
        self._intent_claim = intent_claim
        self._fetch_lock = asyncio.Lock()
        self._failed_at: float | None = None
        self._backoff_seconds = 30.0

    async def _key(self, token: str) -> object:
        if isinstance(self._keys, PyJWKClient):
            # While the key endpoint is failing, reject at once instead of starting a fetch
            # per request; one fetch at a time keeps a slow endpoint from tying up threads.
            if (
                self._failed_at is not None
                and monotonic() - self._failed_at < self._backoff_seconds
            ):
                raise jwt.InvalidKeyError("Key endpoint is unavailable")
            async with self._fetch_lock:
                try:
                    key = await asyncio.to_thread(self._keys.get_signing_key_from_jwt, token)
                except PyJWKClientConnectionError:
                    self._failed_at = monotonic()
                    raise jwt.InvalidKeyError("Key endpoint is unavailable") from None
            self._failed_at = None
            return key.key
        kid = jwt.get_unverified_header(token).get("kid")
        for key in self._keys.keys:
            if key.key_id == kid:
                return key.key
        raise jwt.InvalidKeyError("Unknown signing key")

    async def verify(self, headers: Mapping[str, str]) -> Caller | None:
        """A token with an RFC 8693 ``act`` claim is a delegation: ``act.sub`` is the agent
        and the token subject is the user it acts for. Nested ``act`` chains are refused."""
        token = _bearer(headers, self._header)
        if token is None:
            return None
        try:
            claims = jwt.decode(
                token,
                await self._key(token),  # type: ignore[arg-type]
                algorithms=self._algorithms,
                audience=self._audience,
                issuer=self._issuer,
                options={"require": ["exp", "iss", "aud", self._claim, *self._bound_claims]},
            )
        except jwt.PyJWTError, ValueError:
            return None
        if any(claims.get(name) != value for name, value in self._required.items()):
            return None
        subject = claims.get(self._claim)
        if not isinstance(subject, str) or not subject:
            return None
        intent: str | None = None
        if self._intent_claim is not None:
            intent = claims.get(self._intent_claim)
            if not isinstance(intent, str) or not 1 <= len(intent) <= 128:
                return None
        actor = claims.get("act")
        if actor is None:
            return Caller(subject, intent=intent)
        if not isinstance(actor, dict) or "act" in actor:
            return None
        agent = actor.get("sub")
        if not isinstance(agent, str) or not agent or len(subject) > 256:
            return None
        return Caller(agent, on_behalf_of=subject, intent=intent)

    @property
    def _bound_claims(self) -> list[str]:
        names = list(self._required)
        if self._intent_claim is not None:
            names.append(self._intent_claim)
        return names


class IdentityMap:
    """Map verified subjects to registered agents. Unknown subjects get no agent."""

    def __init__(self, subjects: Mapping[str, str]) -> None:
        self._subjects = dict(subjects)

    def agent_for(self, caller: Caller | None) -> str | None:
        return self._subjects.get(caller.subject) if caller is not None else None

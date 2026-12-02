"""Verified caller identity. The agent ID always comes from a verified subject, never from a
request header or body the caller controls."""

import asyncio
import hashlib
import hmac
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from time import monotonic
from typing import Protocol

import jwt
from jwt import PyJWK, PyJWKClient, PyJWKClientError, PyJWKSet, PyJWKSetError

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
        refresh_seconds: float | None = None,
        max_stale_seconds: float = 600,
    ) -> None:
        """With ``intent_claim``, a token's session intent is read from that claim. The service
        requires it on agent tokens; approver tokens don't need one.

        With a ``PyJWKClient``, the verifier caches the key set itself for ``refresh_seconds``
        (by default the client's cache ``lifespan``) and reads it without a lock. Create the
        client with ``cache_jwk_set=False``: its own cache rejects an empty key set, which
        would hide that the provider removed every key. When the set expires, one request
        fetches it again while the others wait for that fetch. If the fetch fails, the last
        key set keeps verifying for up to ``max_stale_seconds`` past its expiry, so a short
        outage of the key endpoint doesn't reject every caller; a key the provider removed
        while its endpoint was reachable is never kept. ``max_stale_seconds = 0`` turns
        this off."""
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
        self._max_stale = max_stale_seconds
        self._refresh = refresh_seconds
        self._fetch_lock = asyncio.Lock()
        self._key_set: tuple[PyJWK, ...] = ()
        self._fetched_at: float | None = None
        self._failed_at: float | None = None
        self._backoff_seconds = 30.0

    @property
    def _lifespan(self) -> float:
        if self._refresh is not None:
            return self._refresh
        cache = getattr(self._keys, "jwk_set_cache", None)
        return float(cache.lifespan) if cache is not None else 0.0

    async def _fetch(self, client: PyJWKClient, seen: float | None) -> tuple[PyJWK, ...] | None:
        """Fetch the key set, unless another request already replaced the one fetched at
        ``seen``. Return None when the endpoint fails; while it keeps failing, fetch at most
        once per backoff, so a down endpoint isn't called once per request."""
        async with self._fetch_lock:
            if self._fetched_at is not None and self._fetched_at != seen:
                return self._key_set
            if (
                self._failed_at is not None
                and monotonic() - self._failed_at < self._backoff_seconds
            ):
                return None
            try:
                data = await asyncio.to_thread(client.fetch_data)
                keys = _parse_keys(data)
            except PyJWKClientError, PyJWKSetError, ValueError, TypeError:
                self._failed_at = monotonic()
                return None
            self._key_set, self._fetched_at, self._failed_at = keys, monotonic(), None
            return keys

    async def _current(self, client: PyJWKClient) -> tuple[PyJWK, ...] | None:
        fetched = self._fetched_at
        if fetched is not None and monotonic() - fetched < self._lifespan:
            return self._key_set  # fresh: no lock and no thread
        keys = await self._fetch(client, fetched)
        if keys is not None:
            return keys
        if fetched is not None and monotonic() - fetched < self._lifespan + self._max_stale:
            return self._key_set  # the endpoint is failing: keep the last set, for a while
        return None

    async def _key(self, token: str) -> object:
        kid = jwt.get_unverified_header(token).get("kid")
        if not isinstance(self._keys, PyJWKClient):
            if (key := _match(self._keys.keys, kid)) is not None:
                return key.key
            raise jwt.InvalidKeyError("Unknown signing key")
        client = self._keys
        keys = await self._current(client)
        if keys is None:
            raise jwt.InvalidKeyError("Key endpoint is unavailable")
        key = _match(keys, kid)
        if key is None:
            # A key rotated in since the last fetch: fetch again, at most once per cooldown.
            cooldown = float(getattr(client, "cooldown_duration", 30.0))
            fetched = self._fetched_at
            if fetched is None or monotonic() - fetched >= cooldown:
                refreshed = await self._fetch(client, fetched)
                key = _match(refreshed, kid) if refreshed is not None else None
        if key is None:
            raise jwt.InvalidKeyError("Unknown signing key")
        return key.key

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
                options={"require": ["exp", "iss", "aud", self._claim, *self._required]},
            )
        except jwt.PyJWTError, ValueError:
            return None
        if any(claims.get(name) != value for name, value in self._required.items()):
            return None
        subject = claims.get(self._claim)
        if not isinstance(subject, str) or not subject:
            return None
        intent: str | None = None
        if self._intent_claim is not None and self._intent_claim in claims:
            intent = claims[self._intent_claim]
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


def _match(keys: Sequence[PyJWK], kid: object) -> PyJWK | None:
    return next((key for key in keys if key.key_id == kid), None)


def _parse_keys(data: object) -> tuple[PyJWK, ...]:
    """The usable keys of a JWK set document. An empty set is valid: every key was removed."""
    if not isinstance(data, dict) or not isinstance(data.get("keys"), list):
        raise ValueError("Not a JWK set")
    keys: list[PyJWK] = []
    for item in data["keys"]:
        try:
            keys.append(PyJWK(item))
        except jwt.PyJWTError:
            continue  # a key with an unsupported type or algorithm can't verify anything
    return tuple(keys)


class IdentityMap:
    """Map verified subjects to registered agents. Unknown subjects get no agent."""

    def __init__(self, subjects: Mapping[str, str]) -> None:
        self._subjects = dict(subjects)

    def agent_for(self, caller: Caller | None) -> str | None:
        return self._subjects.get(caller.subject) if caller is not None else None

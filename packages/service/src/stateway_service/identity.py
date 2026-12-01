"""Verified caller identity. The agent ID always comes from a verified subject, never from a
request header or body the caller controls."""

import asyncio
import hashlib
import hmac
from collections.abc import Mapping
from typing import Protocol

import jwt
from jwt import PyJWKClient, PyJWKSet

__all__ = ["IdentityMap", "IdentityVerifier", "JwtVerifier", "StaticTokenVerifier", "hash_token"]


class IdentityVerifier(Protocol):
    async def verify(self, headers: Mapping[str, str]) -> str | None:
        """Return the verified subject, or None when the caller is not authenticated."""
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

    async def verify(self, headers: Mapping[str, str]) -> str | None:
        token = _bearer(headers, "authorization")
        if token is None:
            return None
        presented = hash_token(token)
        match: str | None = None
        for digest, subject in self._hashes:
            if hmac.compare_digest(presented, digest):
                match = subject
        return match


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
    ) -> None:
        if not set(algorithms) <= {"RS256", "RS384", "RS512", "ES256", "ES384", "PS256"}:
            raise ValueError("Only asymmetric JWT algorithms are allowed")
        self._keys = keys
        self._audience = audience
        self._issuer = issuer
        self._header = header.lower()
        self._claim = subject_claim
        self._algorithms = list(algorithms)

    async def _key(self, token: str) -> object:
        if isinstance(self._keys, PyJWKClient):
            return (await asyncio.to_thread(self._keys.get_signing_key_from_jwt, token)).key
        kid = jwt.get_unverified_header(token).get("kid")
        for key in self._keys.keys:
            if key.key_id == kid:
                return key.key
        raise jwt.InvalidKeyError("Unknown signing key")

    async def verify(self, headers: Mapping[str, str]) -> str | None:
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
                options={"require": ["exp", "iss", "aud", self._claim]},
            )
        except jwt.PyJWTError, ValueError:
            return None
        subject = claims.get(self._claim)
        return subject if isinstance(subject, str) and subject else None


class IdentityMap:
    """Map verified subjects to registered agents. Unknown subjects get no agent."""

    def __init__(self, subjects: Mapping[str, str]) -> None:
        self._subjects = dict(subjects)

    def agent_for(self, subject: str | None) -> str | None:
        return self._subjects.get(subject) if subject is not None else None

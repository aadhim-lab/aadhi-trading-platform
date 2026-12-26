"""The other side of an organization's sign-in: its OpenID Connect provider (ADR 0065).

Authorization code flow with PKCE. Everything a provider answers is untrusted until the ID token
has been verified against the provider's own keys, for our client and for this one sign-in.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, urlencode, urlsplit

import httpx
import jwt
from aadhi_sdk.errors import ApiError

__all__ = ["OpenIdProvider", "ProviderRefused", "checked_address", "client_for"]

log = logging.getLogger("aadhi.control.openid")

ALGORITHMS = ["RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "EdDSA"]
"""Signatures made with a private key. Never ``none``, and never a shared secret."""
MAX_ANSWER_BYTES = 256 * 1024
MAX_ANSWER_SECONDS = 10.0
"""For a whole answer. The limits of the HTTP client count for each part of one."""
CLOCK_DRIFT_SECONDS = 60


class ProviderRefused(Exception):
    """The provider's answer does not prove who this is. The text is for the operator's log."""


@dataclass(frozen=True, slots=True)
class Person:
    subject: str
    email: str | None
    email_verified: bool | None


def checked_address(url: object, *, local: bool = False) -> str:
    """An address a provider may have: https on the usual port, with nothing hidden in it."""
    if not isinstance(url, str) or len(url) > 1000:
        raise ProviderRefused("an address is missing")
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError as error:
        raise ProviderRefused("an address cannot be read") from error
    if local and parts.scheme == "http" and parts.hostname == "127.0.0.1":
        return url
    if (
        parts.scheme != "https"
        or not parts.hostname
        or port not in (None, 443)
        or parts.username is not None
        or parts.password is not None
        or parts.fragment
    ):
        raise ProviderRefused("an address is not a plain https address")
    return url


def client_for(relay: str | None) -> httpx.AsyncClient:
    """Reaches the provider through the relay, which knows the hosts that are allowed. Settings
    of the machine (proxies, .netrc) are not used, and no redirect is followed."""
    return httpx.AsyncClient(proxy=relay, trust_env=False, follow_redirects=False, timeout=10.0)


class OpenIdProvider:
    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        issuer: str,
        client_id: str,
        client_secret: str,
        local: bool = False,
    ) -> None:
        self._http = client
        self.issuer = issuer
        self.client_id = client_id
        self._secret = client_secret
        self._local = local

    async def _json(self, method: str, url: str, **request: Any) -> dict[str, Any]:
        address = checked_address(url, local=self._local)
        try:
            async with (
                asyncio.timeout(MAX_ANSWER_SECONDS),
                self._http.stream(method, address, **request) as answer,
            ):
                body = b""
                async for part in answer.aiter_bytes():
                    body += part
                    if len(body) > MAX_ANSWER_BYTES:
                        raise ProviderRefused("an answer is too large")
                status = answer.status_code
        except (httpx.HTTPError, TimeoutError) as error:
            log.warning("identity provider not reached: %s", type(error).__name__)
            raise ApiError.dependency_unavailable("Your organization's sign-in") from error
        if status >= 500:
            raise ApiError.dependency_unavailable("Your organization's sign-in")
        if status != 200:
            raise ProviderRefused(f"the provider answered {status}")
        try:
            read = json.loads(body)
        except ValueError as error:
            raise ProviderRefused("an answer is not JSON") from error
        if not isinstance(read, dict):
            raise ProviderRefused("an answer is not an object")
        return read

    async def discover(self) -> dict[str, Any]:
        """The provider's own description, which must be about this issuer."""
        found = await self._json(
            "GET", self.issuer.rstrip("/") + "/.well-known/openid-configuration"
        )
        if found.get("issuer") != self.issuer:
            raise ProviderRefused("the description is about another issuer")
        for name in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
            checked_address(found.get(name), local=self._local)
        return found

    async def authorization_url(
        self, *, state: str, nonce: str, verifier: str, redirect_uri: str
    ) -> str:
        endpoint = str((await self.discover())["authorization_endpoint"])
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        query = urlencode(
            {
                "response_type": "code",
                "client_id": self.client_id,
                "redirect_uri": redirect_uri,
                "scope": "openid email profile",
                "state": state,
                "nonce": nonce,
                "code_challenge": challenge.decode().rstrip("="),
                "code_challenge_method": "S256",
            },
            quote_via=quote,
        )
        return f"{endpoint}{'&' if '?' in endpoint else '?'}{query}"

    async def person(self, *, code: str, nonce: str, verifier: str, redirect_uri: str) -> Person:
        """Exchange the code and return who the provider says signed in."""
        found = await self.discover()
        form = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
            "code_verifier": verifier,
        }
        request: dict[str, Any] = {"headers": {"Accept": "application/json"}}
        # Left out, the standard says that the method is client_secret_basic.
        methods = found.get("token_endpoint_auth_methods_supported") or ["client_secret_basic"]
        if "client_secret_basic" in methods:
            request["auth"] = httpx.BasicAuth(quote(self.client_id, ""), quote(self._secret, ""))
        elif "client_secret_post" in methods:
            form |= {"client_id": self.client_id, "client_secret": self._secret}
        else:
            raise ProviderRefused("the provider takes no client secret")
        answer = await self._json("POST", found["token_endpoint"], data=form, **request)
        token = answer.get("id_token")
        if not isinstance(token, str):
            raise ProviderRefused("the answer has no ID token")
        claims = self._verified(token, await self._json("GET", found["jwks_uri"]))
        if claims.get("nonce") != nonce:
            raise ProviderRefused("the ID token is for another sign-in")
        email, verified = claims.get("email"), claims.get("email_verified")
        return Person(
            subject=claims["sub"],
            email=email if isinstance(email, str) else None,
            # Some providers send the word instead of the value.
            email_verified={True: True, "true": True, None: None}.get(verified, False)
            if isinstance(verified, bool | str | None)
            else False,
        )

    def _verified(self, token: str, key_set: dict[str, Any]) -> dict[str, Any]:
        try:
            header = jwt.get_unverified_header(token)
            algorithm = header.get("alg")
            if algorithm not in ALGORITHMS:
                raise ProviderRefused("the ID token is signed in a way that is not accepted")
            keys = [
                key
                for key in key_set.get("keys", [])
                if isinstance(key, dict)
                and key.get("kty") in ("RSA", "EC", "OKP")
                and key.get("use", "sig") == "sig"
                and key.get("alg", algorithm) == algorithm
            ]
            named = [key for key in keys if key.get("kid") == header.get("kid")]
            if header.get("kid") is None and len(keys) == 1:
                named = keys
            if len(named) != 1:
                raise ProviderRefused("the provider has no such key")
            claims: dict[str, Any] = jwt.decode(
                token,
                jwt.PyJWK(named[0], algorithm=algorithm).key,
                algorithms=[str(algorithm)],
                issuer=self.issuer,
                audience=self.client_id,
                leeway=CLOCK_DRIFT_SECONDS,
                options={"require": ["exp", "iat", "iss", "aud", "sub"]},
            )
        except (jwt.PyJWTError, ValueError, TypeError) as error:
            raise ProviderRefused(f"the ID token is not valid: {type(error).__name__}") from error
        audience = claims["aud"]
        several = isinstance(audience, list) and len(audience) > 1
        if claims.get("azp", None if several else self.client_id) != self.client_id:
            raise ProviderRefused("the ID token was made for another program")
        if not isinstance(claims["sub"], str) or not 1 <= len(claims["sub"]) <= 255:
            raise ProviderRefused("the ID token names nobody")
        return claims

"""Configuration of the control service, read once from the environment.

Secrets come from the environment or from files named by ``*_FILE`` variables (the server's
secret store mounts them); nothing secret has a default outside development. In development
and tests a throwaway signing key is generated at start and the data key is derived from a
fixed label, so the service runs with no setup and nothing real is ever in the repository.
Outside development a missing secret is never replaced: the service starts, reports not
ready, and every operation that needs the secret answers 503.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from aadhi_sdk import tokens
from aadhi_sdk.config import secret
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey as Signer
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import load_pem_private_key

__all__ = ["Settings"]

_DEVELOPMENT = {"development", "test"}
MFA_AUDIENCE = "aadhi-control-mfa"


@dataclass(frozen=True, slots=True)
class Settings:
    signing_key: Signer | None
    data_key: bytes | None
    environment: str = "development"
    database_url: str | None = None
    issuer: str = tokens.DEFAULT_ISSUER
    retired_keys: tuple[Ed25519PublicKey, ...] = ()
    """Public keys of earlier signing keys, still accepted until their tokens expire."""
    service_secret_hashes: Mapping[str, str] = field(default_factory=dict)
    """SHA-256 (hex) of each platform service's secret. The secrets are never stored here."""
    brand_file: Path | None = None
    access_ttl_seconds: int = 600
    mfa_token_ttl_seconds: int = 300
    refresh_idle_ttl_seconds: int = 14 * 86400
    session_max_ttl_seconds: int = 30 * 86400
    step_up_ttl_seconds: int = 300
    invitation_ttl_seconds: int = 7 * 86400
    service_token_ttl_seconds: int = 300
    web_url: str | None = None
    """Address of the web app. An organization's identity provider sends people back there."""
    provider_relay: str | None = None
    """The way out to identity providers. Outside development there is no other (ADR 0065)."""
    max_failed_attempts: int = 5
    password_time_cost: int = 3
    password_memory_kib: int = 65536

    @classmethod
    def from_env(cls) -> Settings:
        environment = os.environ.get("AADHI_ENV", "development")
        development = environment in _DEVELOPMENT

        pem = secret("AADHI_CONTROL_SIGNING_KEY")
        if pem:
            signing_key: Signer | None
            loaded = load_pem_private_key(pem.encode("utf-8"), password=None)
            if not isinstance(loaded, Signer):
                raise RuntimeError("AADHI_CONTROL_SIGNING_KEY must be an Ed25519 private key")
            signing_key = loaded
        else:
            # Outside development there is no fallback: with no key the service starts,
            # reports not ready and issues nothing (see Control.signing_key).
            signing_key = Signer.generate() if development else None

        data_key: bytes | None = None
        encoded = secret("AADHI_CONTROL_DATA_KEY")
        if encoded:
            decoded = base64.b64decode(encoded, validate=True)
            if len(decoded) != 32:
                raise RuntimeError("AADHI_CONTROL_DATA_KEY must be 32 bytes, base64-encoded")
            data_key = decoded
        elif development:
            data_key = hashlib.sha256(b"aadhi control development data key").digest()

        retired: tuple[Ed25519PublicKey, ...] = ()
        retired_jwks = secret("AADHI_CONTROL_RETIRED_KEYS")
        if retired_jwks:
            retired = tuple(tokens.keys_from_jwks(json.loads(retired_jwks)).values())

        hashes: dict[str, str] = {}
        raw_hashes = secret("AADHI_CONTROL_SERVICE_SECRET_HASHES")
        if raw_hashes:
            for service, digest in json.loads(raw_hashes).items():
                if len(str(digest)) != 64:
                    raise RuntimeError(f"service secret hash for {service} must be SHA-256 hex")
                hashes[str(service)] = str(digest).lower()

        brand = os.environ.get("AADHI_BRAND_FILE", "").strip()
        return cls(
            signing_key=signing_key,
            data_key=data_key,
            environment=environment,
            database_url=secret("AADHI_DATABASE_URL"),
            issuer=os.environ.get("AADHI_AUTH_ISSUER", tokens.DEFAULT_ISSUER),
            retired_keys=retired,
            service_secret_hashes=hashes,
            brand_file=Path(brand) if brand else None,
            web_url=os.environ.get("AADHI_WEB_URL", "").strip() or None,
            provider_relay=os.environ.get("AADHI_SIGN_IN_RELAY", "").strip() or None,
        )

    @property
    def development(self) -> bool:
        return self.environment in _DEVELOPMENT

    @property
    def public_keys(self) -> tuple[Ed25519PublicKey, ...]:
        if self.signing_key is None:
            return self.retired_keys
        return (self.signing_key.public_key(), *self.retired_keys)

    @property
    def missing_secrets(self) -> list[str]:
        """Names of required secrets that are not configured."""
        missing = []
        if self.signing_key is None:
            missing.append("AADHI_CONTROL_SIGNING_KEY")
        if self.data_key is None:
            missing.append("AADHI_CONTROL_DATA_KEY")
        return missing

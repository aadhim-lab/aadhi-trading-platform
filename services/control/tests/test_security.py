"""Credential rules on their own: authenticator codes, passwords, secrets at rest, tokens."""

from __future__ import annotations

import pytest
from aadhi_control import security
from aadhi_sdk.errors import ApiError
from aadhi_sdk.ids import new_id
from hypothesis import given, settings
from hypothesis import strategies as st

pytestmark = [pytest.mark.req("V3-15.01"), pytest.mark.at("AT-09")]

RFC_SECRET = b"12345678901234567890"
# RFC 6238 appendix B (SHA-1), last six digits of each eight-digit value.
RFC_VECTORS = [(59, "287082"), (1111111109, "081804"), (1111111111, "050471"), (1234567890, "005924"), (2000000000, "279037"), (20000000000, "353130")]  # fmt: skip


@pytest.mark.parametrize(("at", "code"), RFC_VECTORS)
def test_authenticator_codes_match_the_published_vectors(at: int, code: str) -> None:
    assert security.totp_code(RFC_SECRET, at // 30) == code
    assert security.verify_totp(RFC_SECRET, code, last_step=0, now=at) == at // 30


def test_a_code_is_accepted_one_step_either_side_and_no_further() -> None:
    step = 1_000_000
    code = security.totp_code(RFC_SECRET, step)
    for drift in (-30, 0, 30):
        assert security.verify_totp(RFC_SECRET, code, last_step=0, now=step * 30 + drift) == step
    for drift in (-60, 60, 3600):
        assert security.verify_totp(RFC_SECRET, code, last_step=0, now=step * 30 + drift) is None


def test_a_code_that_was_used_cannot_be_used_again() -> None:
    step = 1_000_000
    code = security.totp_code(RFC_SECRET, step)
    assert security.verify_totp(RFC_SECRET, code, last_step=step, now=step * 30) is None
    assert security.verify_totp(RFC_SECRET, code, last_step=step + 1, now=step * 30) is None


@settings(max_examples=200)
@given(secret=st.binary(min_size=20, max_size=20), step=st.integers(min_value=1, max_value=2**40))
def test_any_code_verifies_at_its_own_time_and_is_six_digits(secret: bytes, step: int) -> None:
    code = security.totp_code(secret, step)
    assert len(code) == 6 and code.isdigit()
    assert security.verify_totp(secret, code, last_step=step - 1, now=step * 30 + 7) == step


@pytest.mark.parametrize(
    "password",
    ["short", "password1234", "aaaaaaaaaaaaaaaa", "trader.jane-2027!", "Jane Trader is here"],
)
def test_weak_passwords_are_refused(password: str) -> None:
    with pytest.raises(ApiError) as refused:
        security.check_password_policy(
            password, email="trader.jane@example.com", display_name="Jane Trader"
        )
    assert refused.value.status == 422


def test_a_strong_password_is_accepted_and_hashed_with_argon2id() -> None:
    security.check_password_policy("correct horse battery staple 42", email="j@example.com")
    passwords = security.Passwords(time_cost=1, memory_kib=64)
    stored = passwords.hash("correct horse battery staple 42")
    assert stored.startswith("$argon2id$") and "correct" not in stored
    assert passwords.verify(stored, "correct horse battery staple 42")
    assert not passwords.verify(stored, "correct horse battery staple 43")
    assert not passwords.verify(None, "anything"), "an unknown account never verifies"


@given(secret=st.binary(min_size=1, max_size=64))
def test_secrets_at_rest_open_only_for_their_owner(secret: bytes) -> None:
    box = security.SecretBox(b"k" * 32)
    owner, other = new_id("user"), new_id("user")
    sealed = box.seal(secret, owner=owner)
    assert secret not in sealed or len(secret) < 3
    assert box.open(sealed, owner=owner) == secret
    with pytest.raises(ValueError):
        box.open(sealed, owner=other)
    with pytest.raises(ValueError):
        security.SecretBox(b"x" * 32).open(sealed, owner=owner)


def test_opaque_tokens_store_only_a_hash_and_reject_anything_malformed() -> None:
    tenant, session = new_id("tenant"), new_id("session")
    token, stored = security.new_opaque_token("rt1", tenant, session)
    parsed = security.parse_opaque_token(token, "rt1")
    assert parsed is not None and parsed.secret_hash == stored and stored not in token
    assert (parsed.tenant_id, parsed.record_id) == (tenant, session)
    assert security.parse_opaque_token(token, "inv1") is None
    for bad in ["", "rt1", "rt1.a.b.c", token + ".x", token.replace(tenant, "nope"), "x" * 5000]:
        assert security.parse_opaque_token(bad, "rt1") is None


def test_recovery_codes_are_unique_and_forgiving_about_formatting() -> None:
    codes = security.new_recovery_codes()
    assert len(set(codes)) == 10
    assert security.recovery_code_hash(codes[0]) == security.recovery_code_hash(
        " " + codes[0].upper().replace("-", " ") + " "
    )

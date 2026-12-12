"""The Access check must fail closed: anything not provably valid is refused.

These tests sign real RS256 tokens with a throwaway key, so they exercise the
same code path as a real Cloudflare Access token, without any network calls.
"""
import base64
import json
import time

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

import cq_access as acc

TEAM, AUD, KID = "example-team", "aud-tag-123", "kid-1"
ISS = f"https://{TEAM}.cloudflareaccess.com"


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


@pytest.fixture(scope="module")
def key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def make_token(key, kid=KID, alg="RS256", **claims):
    now = int(time.time())
    body = {"aud": [AUD], "iss": ISS, "exp": now + 600, "iat": now, "email": "me@example.com"}
    body.update(claims)
    body = {k: v for k, v in body.items() if v is not None}
    h = b64(json.dumps({"alg": alg, "kid": kid}).encode())
    p = b64(json.dumps(body).encode())
    sig = key.sign(f"{h}.{p}".encode(), padding.PKCS1v15(), hashes.SHA256())
    return f"{h}.{p}.{b64(sig)}"


@pytest.fixture
def verifier(key):
    v = acc.AccessVerifier(TEAM, AUD, emails=["me@example.com"])
    pub = key.public_key().public_numbers()
    v.keys, v.fetched = {KID: (pub.n, pub.e)}, time.time()   # no network
    return v


def test_valid_token_is_accepted(verifier, key):
    assert verifier.verify(make_token(key))["email"] == "me@example.com"


@pytest.mark.parametrize("token", ["", "abc", "a.b", "a.b.c.d", "x" * 20000])
def test_malformed_token_is_refused(verifier, token):
    with pytest.raises(acc.AccessError):
        verifier.verify(token)


@pytest.mark.parametrize("change", [
    {"aud": ["someone-elses-app"]},
    {"iss": "https://attacker.cloudflareaccess.com"},
    {"exp": int(time.time()) - 3600},
    {"exp": None},                                   # no expiry at all
    {"nbf": int(time.time()) + 3600},
    {"email": "stranger@example.com"},
    {"email": None},
])
def test_wrong_claims_are_refused(verifier, key, change):
    with pytest.raises(acc.AccessError):
        verifier.verify(make_token(key, **change))


def test_alg_none_is_refused(verifier, key):
    good = make_token(key)
    h = b64(json.dumps({"alg": "none", "kid": KID}).encode())
    with pytest.raises(acc.AccessError):
        verifier.verify(h + good[good.index("."):])


def test_tampered_payload_is_refused(verifier, key):
    h, _, s = make_token(key).split(".")
    p = b64(json.dumps({"aud": [AUD], "iss": ISS, "exp": 9999999999, "email": "me@example.com"}).encode())
    with pytest.raises(acc.AccessError):
        verifier.verify(f"{h}.{p}.{s}")


def test_token_signed_by_another_key_is_refused(verifier):
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    with pytest.raises(acc.AccessError):
        verifier.verify(make_token(other))


def test_unknown_key_id_is_refused_when_keys_cannot_be_fetched(verifier, key, monkeypatch):
    monkeypatch.setattr(verifier, "certs_url", "http://127.0.0.1:9/unreachable")
    verifier.fetched = 0.0
    with pytest.raises(acc.AccessError):
        verifier.verify(make_token(key, kid="unknown"))


def test_small_rsa_keys_are_rejected(key):
    small = rsa.generate_private_key(public_exponent=65537, key_size=1024)
    pub = small.public_key().public_numbers()
    sig = small.sign(b"msg", padding.PKCS1v15(), hashes.SHA256())
    assert acc.rsa_pkcs1_sha256_verify(pub.n, pub.e, b"msg", sig) is False


@pytest.mark.parametrize("team,aud", [("", AUD), (TEAM, ""), (TEAM, "   ")])
def test_missing_config_refuses_to_start(team, aud):
    with pytest.raises(acc.AccessError):
        acc.AccessVerifier(team, aud)

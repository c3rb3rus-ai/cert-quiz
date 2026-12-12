"""
cq_access.py - verify Cloudflare Access login tokens inside cert-quiz (defense in depth).

When the quiz is published through Cloudflare Tunnel, Cloudflare Access puts a signed JWT
in the Cf-Access-Jwt-Assertion header of every request it lets through. Checking it here
means a mistake in the Cloudflare dashboard (policy deleted, app renamed, hostname added
to the tunnel without an Access app) fails closed instead of exposing the quiz.

Checks: RS256 signature against your team's published keys, audience (the Access app's
AUD tag), issuer (https://<team>.cloudflareaccess.com), expiry and not-before, and
optionally the email claim. Standard library only (RSA PKCS#1 v1.5 verify is a modular
exponentiation plus a fixed padding compare).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import threading
import time
import urllib.request

LEEWAY = 60                     # seconds of clock skew allowed
CERTS_TTL = 3600                # refresh signing keys hourly (and on unknown key id)
# DER prefix of DigestInfo for SHA-256 (RFC 8017, section 9.2)
SHA256_PREFIX = bytes.fromhex("3031300d060960864801650304020105000420")


class AccessError(Exception):
    pass


def _b64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _int(s: str) -> int:
    return int.from_bytes(_b64(s), "big")


def rsa_pkcs1_sha256_verify(n: int, e: int, msg: bytes, sig: bytes) -> bool:
    k = (n.bit_length() + 7) // 8
    if len(sig) != k or k < 256:          # require >= 2048-bit keys
        return False
    s = int.from_bytes(sig, "big")
    if s >= n:
        return False
    em = pow(s, e, n).to_bytes(k, "big")
    t = SHA256_PREFIX + hashlib.sha256(msg).digest()
    expected = b"\x00\x01" + b"\xff" * (k - len(t) - 3) + b"\x00" + t
    return hmac.compare_digest(em, expected)


class AccessVerifier:
    def __init__(self, team: str, aud: str, emails: list[str] | None = None):
        team = team.strip().lower()
        if team.endswith(".cloudflareaccess.com"):
            team = team[: -len(".cloudflareaccess.com")]
        if not team or not aud.strip():
            raise AccessError("Access team name and AUD tag are both required")
        self.issuer = f"https://{team}.cloudflareaccess.com"
        self.certs_url = os.environ.get("CERT_QUIZ_ACCESS_CERTS_URL") or self.issuer + "/cdn-cgi/access/certs"
        if not self.certs_url.lower().startswith(("http://", "https://")):
            raise AccessError("the Access certs URL must start with https://")
        self.aud = aud.strip()
        self.emails = {x.strip().lower() for x in (emails or []) if x.strip()}
        self.keys: dict[str, tuple[int, int]] = {}
        self.fetched = 0.0
        self.lock = threading.Lock()

    def _refresh(self, force: bool = False) -> None:
        with self.lock:
            if not force and self.keys and time.time() - self.fetched < CERTS_TTL:
                return
            if force and time.time() - self.fetched < 30:      # don't hammer on bad kids
                return
            with urllib.request.urlopen(self.certs_url, timeout=10) as r:  # noqa: S310 - scheme checked in __init__
                data = json.loads(r.read(1_000_000))
            keys = {}
            for k in data.get("keys", []):
                if k.get("kty") == "RSA" and k.get("kid") and k.get("n") and k.get("e"):
                    keys[k["kid"]] = (_int(k["n"]), _int(k["e"]))
            if not keys:
                raise AccessError("no RSA keys at the Access certs URL")
            self.keys, self.fetched = keys, time.time()

    def check(self) -> None:
        """Fetch the signing keys once at startup so a wrong team name fails immediately."""
        try:
            self._refresh(force=False)
        except (OSError, ValueError) as e:
            raise AccessError(f"can't load Access signing keys from {self.certs_url}: {e}")

    def verify(self, token: str) -> dict:
        if not token or token.count(".") != 2 or len(token) > 16384:
            raise AccessError("missing or malformed Access token")
        h64, p64, s64 = token.split(".")
        try:
            header, claims, sig = json.loads(_b64(h64)), json.loads(_b64(p64)), _b64(s64)
        except (ValueError, TypeError):
            raise AccessError("undecodable Access token")
        if header.get("alg") != "RS256":
            raise AccessError("unexpected token algorithm")
        kid = header.get("kid", "")
        try:
            self._refresh()
            if kid not in self.keys:
                self._refresh(force=True)
        except (OSError, ValueError) as e:
            raise AccessError(f"can't load Access signing keys: {e}")
        if kid not in self.keys:
            raise AccessError("token signed by an unknown key")
        n, e = self.keys[kid]
        if not rsa_pkcs1_sha256_verify(n, e, f"{h64}.{p64}".encode(), sig):
            raise AccessError("bad token signature")
        now = time.time()
        aud = claims.get("aud")
        auds = aud if isinstance(aud, list) else [aud]
        if self.aud not in auds:
            raise AccessError("token is for a different Access application")
        if claims.get("iss") != self.issuer:
            raise AccessError("token from a different Access team")
        if not isinstance(claims.get("exp"), (int, float)) or now > claims["exp"] + LEEWAY:
            raise AccessError("Access session expired; reload to log in again")
        if isinstance(claims.get("nbf"), (int, float)) and now + LEEWAY < claims["nbf"]:
            raise AccessError("token not valid yet")
        if self.emails and str(claims.get("email", "")).lower() not in self.emails:
            raise AccessError("this Access identity is not allowed")
        return claims

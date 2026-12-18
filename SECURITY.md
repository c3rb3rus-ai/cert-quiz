# Security

cert-quiz is a single-user study tool. It runs on one home desktop and is reachable from
anywhere at a public hostname, so it is built to fail closed: any request it cannot
prove is the owner's gets refused.

Last reviewed: 2026-12-14 (review notes at the end of this file).

## What needs protecting

| Asset | Why it matters |
|---|---|
| Model API keys (two local LLM servers) | Anyone holding them can run the GPU servers. |
| Cloudflare Tunnel token | Anyone holding it can attach their own server to the public hostname. |
| Web session token (`#t=` link) | Unlocks the quiz API. |
| Answer history and notes | Personal study record. Low sensitivity, but private. |
| The desktop itself | The lab terminal runs a real shell, so it must never become a shell on the host. |

## Architecture and trust boundaries

```mermaid
flowchart LR
    phone["Phone or laptop browser"] -->|HTTPS| access["Layer 1: Cloudflare Access<br/>email one-time PIN, 24 h session"]
    access -->|"signed JWT"| tunnel["Layer 2: Cloudflare Tunnel<br/>outbound-only, checks the JWT"]
    tunnel -->|"127.0.0.1 only"| app["Layer 3: cert-quiz app<br/>re-checks the JWT, then the session token"]
    app --> models["Local model servers<br/>(API keys stay server-side)"]
    app --> lab["Lab container<br/>no network, caps dropped"]
```

1. **Cloudflare Access.** One policy allows one email address, signed in with a one-time
   PIN. Sessions last 24 hours, and the session cookie is HttpOnly.
2. **Cloudflare Tunnel.** The desktop makes an outbound connection to Cloudflare, so no
   router port is open. The tunnel itself rejects requests without a valid Access JWT.
3. **The app** (`cq_access.py`, `cq_web.py`). It checks the JWT again on every request
   that arrives through Cloudflare: RS256 signature, audience (AUD tag), issuer, expiry,
   not-before and email. It then requires the session token. If Access settings are
   missing, the server refuses to start in public mode.

The layers overlap on purpose. A mistake in the Cloudflare dashboard, such as a deleted
policy or a hostname added without an Access app, still ends in a 403 at layer 3.

## Threat model (STRIDE)

| Threat | Example | Control |
|---|---|---|
| **S**poofing | Forged or replayed Access login | JWT signature against Cloudflare's published keys; audience, issuer and expiry checked; keys under 2048 bits refused; `alg` must be RS256 (`none` refused). |
| **S**poofing | DNS rebinding from a malicious web page | `Host` header must match the bound address or the public hostname (421 otherwise). |
| **T**ampering | Edited JWT payload | Signature covers the header and payload; any change fails verification. |
| **T**ampering | Cross-site request from another tab | API calls need the `X-Token` header, which a cross-site form can't set; a foreign `Origin` is refused. |
| **R**epudiation | "Who changed this?" | Single user. Cloudflare's Access audit log records every login. |
| **I**nformation disclosure | Token leaking through logs or Referer | Token sits in the URL fragment, which browsers never send. It is never written to service logs. `Referrer-Policy: no-referrer`. |
| **I**nformation disclosure | Model output injecting HTML | The page builds the DOM with `textContent` only. Strict CSP with no inline script and no framing. |
| **I**nformation disclosure | Secrets at rest | API keys and the tunnel token are systemd credentials sealed to the machine's TPM. Plaintext copies exist only in Bitwarden. |
| **D**enial of service | Huge or malformed request bodies | 64 KB body limit; negative or non-numeric `Content-Length` refused (see review notes). |
| **E**levation of privilege | Escaping the lab terminal | Rootless podman, `--network none`, all capabilities dropped except eight that `useradd` and `sudo` need inside the box, plus pid, memory and CPU limits. Nothing from the host is mounted. |
| **E**levation of privilege | Compromised `cloudflared` | Runs as a throwaway `DynamicUser` with `ProtectSystem=strict`, no capabilities and restricted syscalls. |

## Known limits (accepted)

- **Traffic between `cloudflared` and the app is plain HTTP on loopback.** It never
  leaves the machine.
- **The app's systemd service doesn't set `NoNewPrivileges`.** Rootless podman needs the
  setuid `newuidmap` helper. The tunnel service, which faces the internet, is fully
  hardened.
- **The student user inside the lab container has passwordless `sudo`.** Labs teach
  admin tasks. Root in a rootless container maps to the desktop user, not real root,
  and the container has no network.
- **One session token, rotated by hand (`--new-token`).** Acceptable for a single user
  behind Access.
- **A BIOS update or TPM reset makes sealed credentials unreadable.** The services
  then fail closed: they won't start, and nothing is exposed. This caused a 4-day outage
  in November 2026. The fix is to re-seal every credential after firmware updates.

## Checks on every push

CI (`.github/workflows/ci.yml`) runs pytest (109 tests, including the Access fail-closed
matrix and the request-gate tests), ruff with the bandit security rules, and a gitleaks
scan of the full git history. Actions are pinned by commit SHA, and the gitleaks download
is checksum-verified.

## Review notes, 2026-12-14

| Finding | Severity | Status |
|---|---|---|
| `Content-Length: -1` made the server wait forever for the body, tying up a thread per request. | Low (behind Access) | Fixed, test first (`tests/test_web.py`). |
| A non-numeric `Content-Length` crashed the request handler. | Low | Fixed, same test. |
| Model and Access-keys URLs accepted `file:` and other schemes. | Low (config is trusted) | Fixed 2026-12-12 (`tests/test_urls.py`). |
| A history record with a bad timestamp counted as fresh forever. | Integrity, not security | Fixed 2026-12-12. |

## Review notes, 2026-12-16 (v1.6 additions)

| Change | Risk considered | Control |
|---|---|---|
| Lab editor picker | The editor name comes from the browser and ends up on a container command line. | Fixed allowlist (`nvim`, `vim`, `vi`, `nano`), checked again against the lab's own list; anything else refused (`tests/test_editors.py`). |
| Type-the-command items | Free text from the user and from the Writer model. | Capped at 300 characters, never executed, only compared as strings, shown with `textContent` only. |
| Outside practice exam log | New file in the data folder. | Validated values, written mode 600 like the history file. |

## Review notes, 2026-12-16 (v1.7 additions)

| Change | Risk considered | Control |
|---|---|---|
| Lab image 3 adds python3, pytest, PyYAML, git, make and ruff | A tampered package entering the image at build time. | apt packages come from Ubuntu's signed archive; ruff is installed with `pip --require-hashes --no-deps --only-binary=:all:` against SHA-256 hashes checked on PyPI, same version as CI (`tests/test_python_pack.py` keeps them in step). The container still runs with no network and dropped capabilities. |
| Code blocks in items | Model-written text rendered in a new element. | Split on fences and inserted as text nodes only (`textContent`), never HTML; checked with an `<img onerror>` payload in a browser. |
| `related` field in packs | Malformed pack data. | Must map this pack's objectives to strings, or the pack is refused with PackError. |

## Review notes, 2026-12-17 (failure alerts)

| Change | Risk considered | Control |
|---|---|---|
| ntfy push when a service fails | A secret leaking into the alert, or alert spam. | The message carries only unit name, host and time, never logs. Unit names are checked against a safe character set and the URL must be http(s). One alert per unit per 30 minutes. |
| ntfy token stored as a plain file | Theft of the token. | Mode 600, write-only access to one topic, so the worst case is fake alerts. Kept out of the TPM on purpose so alerts still work when the TPM is reset (the November outage). |

## Review notes, 2026-12-18 (v1.8 installable app)

| Change | Risk considered | Control |
|---|---|---|
| Manifest and icons served like `app.js` | Leaking the token through install metadata. | No token anywhere in them; `start_url` is `/`. They are still behind Access and the host check. CSP gains only `manifest-src 'self'`. |
| Token paste screen | Pasting something hostile, or a wrong token being kept. | Accepts only `[A-Za-z0-9_-]{20,200}` (bare or after `#t=`), stored in this device's localStorage only, never sent anywhere but the `X-Token` header; a token the server refuses is cleared. Rendered with text nodes only. |

## Reporting a problem

Please don't open a public issue for a security problem. Use GitHub's private
vulnerability reporting instead: the Security tab of this repository, then
"Report a vulnerability".

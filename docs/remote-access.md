# Remote access (phone, anywhere) without exposing the quiz

Goal: open cert-quiz from a phone or any network, with nothing listening on the internet.

```
iPhone --HTTPS--> Cloudflare edge --[Access login]--> tunnel (outbound from server) --> 127.0.0.1:8765
                                                                                        |
                                          cert-quiz checks: Access JWT + app token + Host/Origin
```

## Layers (each one fails closed)

1. **No open ports.** `cloudflared` makes an outbound connection to Cloudflare. The router and
   firewall stay closed; cert-quiz still binds to `127.0.0.1` only.
2. **Cloudflare Access** in front of the hostname: one-time PIN to your email, allow policy for
   your address only, 24 h session.
3. **The app verifies the Access token itself** (`cq_access.py`): RS256 signature against your
   team's published keys, audience (the app's AUD tag), issuer, expiry, optional email allowlist.
   Any request that arrives with the public Host or with Cloudflare headers is refused without a
   valid token. A dashboard mistake (policy deleted, hostname routed without an Access app)
   therefore returns 403 instead of the quiz. `--public-host` without `--access-team` and
   `--access-aud` refuses to start.
4. **The app token** (the `#t=` link) is still required on every API call.
5. **Labs** stay in rootless, `--network none` containers; a hijacked session gets a throwaway box.
6. **Secrets at rest:** the model API keys and the tunnel token are systemd credentials encrypted
   with the machine's TPM and host key. Copying the files to another machine gets nothing usable.

What this does not hide: TLS ends at Cloudflare, so Cloudflare can see quiz traffic (questions,
answers, lab terminal). Don't type secrets into the lab terminal. Keep the Access session short.

## 1. Always-on server (systemd user service)

```bash
install -d -m 700 ~/.config/cert-quiz
install -m 600 contrib/web.env.example ~/.config/cert-quiz/web.env   # then edit the URLs
```

Encrypt each model key (typed, not echoed, never on the command line):

```bash
read -rs K && printf %s "$K" | systemd-creds encrypt --user --name=x3-key - ~/.config/cert-quiz/x3-key.cred && unset K
read -rs K && printf %s "$K" | systemd-creds encrypt --user --name=desktop-key - ~/.config/cert-quiz/desktop-key.cred && unset K
```

```bash
install -D -m 644 contrib/cert-quiz-web.service ~/.config/systemd/user/cert-quiz-web.service
systemctl --user daemon-reload && systemctl --user enable --now cert-quiz-web
sudo loginctl enable-linger "$USER"     # keep user services running when logged out
```

Edit `ExecStart` if the clone isn't at `~/Projects/cert-quiz`. Logs: `journalctl --user -u cert-quiz-web`.
As a service the token is never printed; it is in `~/.local/share/cert-quiz/web-token`.

## 2. Cloudflare Access application (before the tunnel)

Zero Trust dashboard:

1. Settings: note the **team name** (`<team>.cloudflareaccess.com`).
2. Integrations / Authentication: enable **One-time PIN**.
3. Access > Applications > Add > **Self-hosted**: hostname `quiz.<your-domain>`, session 24 h,
   policy **Allow**, include **Emails** = your address only. Save.
4. Open the application and copy its **Application Audience (AUD) tag**.

## 3. Tunnel

1. Networks > Tunnels > Create tunnel (Cloudflared). Copy the token from the install command
   shown, but do **not** run that command (it puts the token on a command line and in a unit file).
2. Add the route: hostname `quiz.<your-domain>` → service `http://127.0.0.1:8765`.
3. On the server, install `cloudflared` from Cloudflare's apt repository, then:

```bash
sudo install -d -m 700 /etc/cloudflared
read -rs T && printf %s "$T" | sudo systemd-creds encrypt --name=tunnel-token - /etc/cloudflared/cert-quiz-tunnel.cred && unset T
sudo install -m 644 contrib/cloudflared-cert-quiz.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now cloudflared-cert-quiz
```

## 4. Turn on verification in cert-quiz

Add to `~/.config/cert-quiz/web.env`:

```
CERT_QUIZ_PUBLIC_HOST=quiz.<your-domain>
CERT_QUIZ_ACCESS_TEAM=<team>
CERT_QUIZ_ACCESS_AUD=<aud tag>
CERT_QUIZ_ACCESS_EMAIL=<your address>
```

`systemctl --user restart cert-quiz-web`, then open `https://quiz.<your-domain>/#t=<token>`.

## Test it fails closed

- Private window, no login: Cloudflare shows the Access login page.
- `curl -s -o /dev/null -w '%{http_code}\n' -H 'Cf-Ray: x' http://127.0.0.1:8765/api/info` on the
  server prints `403` (Cloudflare header without a valid token).
- Temporarily disable the Access app's policy: the quiz returns 403, not the page.

Turn it all off: `sudo systemctl disable --now cloudflared-cert-quiz`.

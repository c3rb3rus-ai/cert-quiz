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
2. Integrations / Authentication: enable **One-time PIN** and use it as the only login method.
   The option named "Cloudflare" is a *Cloudflare account* login, not an email code: don't pick it.
3. Access > Applications > Add > **Self-hosted**: hostname `quiz.<your-domain>`, session 24 h,
   policy **Allow**, include **Emails** = your address only. Save.
4. Open the application and copy its **Application Audience (AUD) tag** (under Additional settings,
   not in the audit log). Recommended cookie settings there: HttpOnly on, SameSite Lax, binding cookie off.

## 3. Tunnel

1. Networking > Tunnels > Create tunnel (Cloudflared). Copy only the `eyJ...` token from the install
   command shown, but do **not** run that command (it puts the token on a command line and in a unit file).
   Save the token in your password manager.
2. On the server, install `cloudflared` from Cloudflare's apt repository (pkg.cloudflare.com; the key file
   is `cloudflare-main.gpg`), then run the block below. The dashboard keeps **Next** locked until this
   connector has connected once.
3. Add a **published application** route (not a private hostname): subdomain `quiz`, your domain,
   service type HTTP, URL `127.0.0.1:8765`. Turn on Access JWT validation for the route.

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

## After a BIOS or firmware update

A firmware update can reset the TPM. Every credential sealed with `systemd-creds` then fails to
decrypt (`status=243/CREDENTIALS`, "TPM integrity check failed ... Object is remote") and both
services stop. That fails closed, but silently. Re-seal each credential from your password manager:

```bash
cd ~/.config/cert-quiz && mv x3-key.cred x3-key.cred.bak && mv desktop-key.cred desktop-key.cred.bak
read -rs K && printf %s "$K" | systemd-creds encrypt --user --name=x3-key - x3-key.cred && unset K
read -rs K && printf %s "$K" | systemd-creds encrypt --user --name=desktop-key - desktop-key.cred && unset K
sudo mv /etc/cloudflared/cert-quiz-tunnel.cred /etc/cloudflared/cert-quiz-tunnel.cred.bak
read -rs T && printf %s "$T" | sudo systemd-creds encrypt --name=tunnel-token - /etc/cloudflared/cert-quiz-tunnel.cred && unset T
systemctl --user restart cert-quiz-web && sudo systemctl restart cloudflared-cert-quiz
```

## Failure alerts

Both services start an alert unit when they fail (`OnFailure=`). It sends one ntfy push with the
unit name, host and time (never log lines), at most once per unit every 30 minutes. After 5
failed starts in 10 minutes systemd stops retrying and the unit stays `failed`.

Needs an ntfy server and a token that can only publish to one topic (ntfy `wo` access). The
token is a plain file on purpose: TPM-sealed credentials are exactly what breaks after a BIOS
update, and the alert must still work then.

```bash
install -m 600 contrib/alert.env.example ~/.config/cert-quiz/alert.env   # then edit the 3 values
read -rs T && (umask 077; printf %s "$T" > ~/.config/cert-quiz/ntfy-token) && unset T
cp contrib/cert-quiz-alert@.service ~/.config/systemd/user/
sed "s/YOURUSER/$USER/g" contrib/cert-quiz-alert-system@.service | sudo tee /etc/systemd/system/cert-quiz-alert-system@.service >/dev/null
# Already-installed services get the alert through a drop-in (fresh installs from contrib/ have it built in):
mkdir -p ~/.config/systemd/user/cert-quiz-web.service.d
printf '[Unit]\nOnFailure=cert-quiz-alert@%%n.service\nStartLimitIntervalSec=600\nStartLimitBurst=5\n' > ~/.config/systemd/user/cert-quiz-web.service.d/alert.conf
sudo mkdir -p /etc/systemd/system/cloudflared-cert-quiz.service.d
printf '[Unit]\nOnFailure=cert-quiz-alert-system@%%n.service\nStartLimitIntervalSec=600\nStartLimitBurst=5\n' | sudo tee /etc/systemd/system/cloudflared-cert-quiz.service.d/alert.conf >/dev/null
systemctl --user daemon-reload && sudo systemctl daemon-reload
systemctl --user start cert-quiz-alert@test.service      # test push
```

## Home-screen app (iPhone)

In Safari, open the quiz (log in through Access as usual), then Share > Add to Home Screen.
The icon opens it full screen. iOS gives the home-screen app its own storage, separate from
Safari, so the first launch shows "Session token needed": paste the `#t=` link (or just the
token) from your password manager once. The Access login also happens once inside the app and
lasts as long as the Access session (24 h here).

## Each new browser

The browser stores the session token after you open the full `#t=` link once. A new browser or
profile, or one whose site data was cleared, shows "Missing session token": open the full link
from your password manager again and bookmark it.

Turn it all off: `sudo systemctl disable --now cloudflared-cert-quiz`.

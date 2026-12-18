# cert-quiz

A private certification-exam quiz partner that runs on **your own local LLMs**. Nothing leaves your network.

It ships with a CompTIA Security+ SY0-701 pack, a hands-on Linux Fundamentals pack, a hands-on Text Editors pack (Neovim, Vim, minimal vi, nano, VS Code) and a hands-on Secure Python Dev pack (formats and whitespace, pytest TDD, hashing, approval and token attacks). Other exams are just another JSON file in `packs/`.

## At a glance

| | |
|---|---|
| **What** | A study tool that writes, cross-checks and grades practice exam items with two local LLMs, tracks mastery per objective, and runs hands-on terminal labs in a sandbox. |
| **Why** | Commercial question banks run out and don't adapt. Local models make unlimited items without sending study data to a third party. |
| **Stack** | Python 3 standard library only (the app has zero runtime dependencies), vanilla JS front end, rootless podman for labs, systemd, Cloudflare Tunnel + Access. |
| **Status** | In daily use for Security+ SY0-701 prep. Reachable from a phone anywhere, behind three layers of access control. |
| **Evidence** | 109 tests, CI on every push (pytest, ruff with security rules, gitleaks over full history), [threat model](SECURITY.md), [glossary](GLOSSARY.md). |

```mermaid
flowchart LR
    user["Browser or terminal"] --> app["cert-quiz engine<br/>(cq_core.py)"]
    app -->|"1. write item"| writer["Writer model<br/>(local LLM)"]
    app -->|"2. answer it blind"| checker["Checker model<br/>(different family)"]
    checker -->|"disagree"| disputed["Disputed:<br/>excluded from scoring"]
    checker -->|"agree"| ask["Ask the user"]
    ask --> history["History<br/>mastery, readiness, review queue"]
    history --> app
    app --> lab["Sandbox lab<br/>(no network container)"]
```

### Design decisions

- **Two models from different families, not one.** One model grading its own questions repeats its own mistakes. A Checker from another family answers each item blind, and any disagreement marks the item Disputed instead of teaching a wrong fact.
- **Standard library only.** No third-party packages at runtime means no supply-chain updates to track on a machine that holds API keys. The JWT check implements RS256 verification directly (`cq_access.py`), with the fail-closed behaviour pinned down by tests.
- **Fail closed at every layer.** Remote access goes through Cloudflare Access, then a tunnel that checks the login token, then the app checking it again. A dashboard mistake ends in a 403, not an exposed app. Details in [SECURITY.md](SECURITY.md).
- **Secrets sealed to the TPM.** Model keys and the tunnel token are systemd credentials bound to the machine, so a copied file is useless elsewhere.
- **Readiness is held down by the weakest domain.** A high average can hide a failing domain. The exam is pass/fail overall, but weak domains are where points are lost.
- **Local option shuffling.** Models put the right answer in the same slot far too often, so options are reshuffled locally after generation.

## Development

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt ruff==0.16.9   # same ruff as CI
python3 -m pytest          # 109 tests, about 5 seconds
ruff check .
ln -sf ../../scripts/pre-commit .git/hooks/pre-commit   # run the same checks before each commit
```

## How it works

- **Terminal or browser.** Same engine, same history. `cert-quiz` runs in the terminal; `cert-quiz --web` opens a local browser version with drag-and-drop PBQs.
- **Two models, cross-checked.** One model writes a question for a specific exam topic. A second model answers the same question on its own. If it disagrees with the answer key, or calls the question flawed, the question is marked **DISPUTED** and left out of your score. Different model families rarely make the same mistake, so a disagreement is a signal to check the source.
- **Covers the whole syllabus.** Each question targets one topic from the pack (393 topics in the SY0-701 pack), unseen and recently-missed topics first.
- **Adapts to you.** Mastery per objective is recency-weighted (7-day half-life). Weak objectives come up 3–4x as often as mastered ones while keeping the exam's domain weighting. Difficulty is set per objective (easy < 50%, exam level 50–85%, hard > 85%).
- **Performance-based questions.** Multiple response (choose 2–3), ordering, matching (with unused distractors) and table classification, with partial credit. Pick the mix: `-n 20 --pbq 4`.
- **Understanding ratings.** After a correct answer you rate how well you understood it, 1–5:

  | Rating | Meaning | Counts as | Review |
  |---|---|---|---|
  | 1 | Guessed | 25% | back tomorrow, cycle resets |
  | 2 | Narrowed it down, unsure | 50% | back tomorrow, cycle resets |
  | 3 | Partly understand | 75% | in 3 days |
  | 4 | Understand it | 100% | moves forward a step |
  | 5 | Could explain it to someone | 100% | skips a step |

- **Spaced review.** Misses and low ratings come back after 1, 3 and 7 days and retire after the 7-day step.
- **Readiness score.** One number that moves after every quiz, review and exam: exam-weighted mastery per domain, with untested objectives counted as weak and the score held down by your weakest domain. "Ready" means 85%+ in every domain with 20+ graded items each, after a baseline exam. It also gives a time-to-ready range from your daily study minutes and your measured improvement rate (an assumed rate, labelled low confidence, until about a week of sessions exists) and checks it against your exam date.
- **Adaptive study guide.** Only what you haven't mastered, ranked by exam weight x weakness: weak topics, your misses (wrong or rated 1-3) with explanations the checker agreed with, where to read each objective, a hands-on lab task, and optional short notes written by one model and fact-checked by the other. Rebuilt from your history every time; mastered objectives drop off.
- **Hands-on terminal labs.** A real bash shell in a throwaway container (no network), in the browser or the terminal. Each lab sets up a scenario (a planted SUID backdoor, an auth log with a password-spraying attack, a tampered download...), you do the tasks, and check scripts grade the result. A finished lab counts toward readiness like a graded item (full credit without hints, 75% with). The Linux pack has 15 labs; the Secure Python Dev pack has 13 (write the failing test, fix the TabError, close a replay hole); the Editors pack has 8; the SY0-701 pack has 3.
- **Installable app.** Add it to your phone's home screen (Safari: Share > Add to Home Screen) or install it from Chrome/Edge: full screen, its own icon, same login. The first launch asks you to paste the session link once.
- **Spot-the-bug items.** Code in an item (inside ``` fences) is shown as a monospaced block with its indentation intact, so the Python pack can ask which line is the flaw.
- **Related exam objectives.** A pack can link its objectives to another exam's (the Python pack points each one at the Security+ objective it reinforces); the study guide shows the link.
- **Type-the-command items.** The Linux, Editors and Python packs also ask you to type the command itself (graded against accepted forms; spacing doesn't matter, case and quotes do).
- **Outside practice exams.** Log MeasureUp or other human-written practice exam scores (`--log-practice MeasureUp 82`, or the Study guide page) to see them next to readiness.
- **Timer.** `--timer 20` puts a countdown on any session and compares your pace with the real exam's.
- **Exam simulation.** Prepare a full exam in advance (`--prepare-exam`, resumable, regenerates items the checker disputes), then take it like the real thing: PBQs first, flag for review, jump between questions, one timer, no feedback until you submit, then a domain breakdown, a rough scaled-score estimate and a walkthrough of what you missed.
- **No answer-position bias.** Options are shuffled locally, because models put the right answer in the same slot far too often.
- **No waiting.** The next question is generated (and checked) while you answer the current one. After each answer you can ask the tutor follow-up questions.

## Requirements

- Python 3.10+ (standard library only)
- Two OpenAI-compatible chat endpoints, e.g. [llama.cpp](https://github.com/ggml-org/llama.cpp) `llama-server` (one is enough with `--verify none`, but you lose the cross-check)

## Setup

```bash
git clone <this repo> ~/Projects/cert-quiz
ln -s ~/Projects/cert-quiz/cert_quiz.py ~/.local/bin/cert-quiz
```

Providers are named; each name maps to environment variables:

| Variable | Meaning |
|---|---|
| `JSAI_<NAME>_URL` | Base URL, e.g. `http://<host>:8080` (with or without `/v1`) |
| `JSAI_<NAME>_API_KEY` | API key. Never pass keys as command-line arguments (`ps` and shell history expose them) |
| `JSAI_<NAME>_API_KEY_FILE` | Optional: read the key from a file instead |
| `JSAI_<NAME>_MODEL` | Optional model id/alias |
| `CERT_QUIZ_WRITER` / `CERT_QUIZ_CHECKER` | Provider names (default `x3` and `desktop`) |
| `CERT_QUIZ_PACK` | Default pack (default `sy0-701`) |

Load a key for the current shell without echoing it or saving it to history:

```bash
read -rs JSAI_X3_API_KEY && export JSAI_X3_API_KEY
```

## Usage

| Command | What it does |
|---|---|
| `cert-quiz --check` | Test both endpoints |
| `cert-quiz --web` | Browser version on `127.0.0.1:8765` (`--port`, `--no-open`) |
| `cert-quiz` | 10 adaptive questions |
| `cert-quiz -n 20 --pbq 4` | 20 items, 4 of them performance-based |
| `cert-quiz -n 25 --timer 25` | Timed session (minutes) |
| `cert-quiz -n 25` | 25 adaptive questions |
| `cert-quiz --mode exam -n 90` | Mock exam: pure exam weighting, no adaptation |
| `cert-quiz --mode weak -n 15` | Mostly your weakest objectives |
| `cert-quiz --domain 5` / `--objective 5.2` | Limit to a domain or drill one objective |
| `cert-quiz --difficulty hard` | Force a difficulty (default `auto`) |
| `cert-quiz --review 20` | Missed and low-understanding items due today (`--all` to review early) |
| `cert-quiz --prepare-exam` | Build a full exam bank (pack default, e.g. 90 items with 5 PBQs; `-n`/`--pbq` to change). Takes a while; Ctrl+C and rerun to resume |
| `cert-quiz --exam-sim` | Take the next prepared exam (`--timer 0` for untimed, `--exam FILE` to choose, `--list-exams`) |
| `cert-quiz --readiness` | Readiness score, per-domain bars, time-to-ready range, exam-date verdict |
| `cert-quiz --guide` | Study guide (top objectives); `--guide-out guide.md` writes the full guide as Markdown |
| `cert-quiz --notes 3` | Write checked notes for the top 3 guide objectives (uses both models) |
| `cert-quiz --daily-minutes 60 --exam-date 2026-12-08` | Save the estimate's inputs (`--exam-date none` clears) |
| `cert-quiz --stats` | Mastery per objective, next difficulty, weakest topics, review queue, coverage |
| `cert-quiz --list-packs` / `--pack NAME` | List or choose exam packs (the browser has a pack picker) |
| `cert-quiz --labs` | List the pack's terminal labs and whether you've done them |
| `cert-quiz --lab lx-perms` | Do one lab in the terminal: `shell`, `check`, `hint N`, `tasks`, `quit` |
| `cert-quiz --lab-build` | Build the lab container image once (needs podman or docker, internet once) |
| `cert-quiz --import-history FILE` | Merge another machine's `history.jsonl` for this pack (dedupes, keeps a .bak) |
| `cert-quiz --web --public-host quiz.example.com` | Also accept that hostname (only behind Cloudflare Tunnel + Access) |
| `... --access-team <team> --access-aud <tag> [--access-email you@x]` | Verify Cloudflare Access tokens (required with `--public-host`; env `CERT_QUIZ_ACCESS_*`) |
| `cert-quiz --web --new-token` | Rotate the saved browser token (old links stop working) |
| `cert-quiz --fast` | Turn off model "thinking" (faster, less careful) |

After each answer, `ask>` takes a follow-up question for the tutor; Enter (or "ok", "makes sense", "next") moves on.

During a quiz: type the letter(s) (`B`, or `C,A,D,B` for PBQs), `s` skips, `q` quits, then rate 1–5 after a correct answer. In an exam simulation, commands are words so they never clash with answers: `next`, `back`, `go 12`, `flag`, `clear`, `list`, `submit`; use `-` to leave part of a PBQ blank (`B,-,A`).

### Browser version security

`--web` binds to `127.0.0.1` only. The model URLs and API keys stay in the server process. The printed link carries a random token in the URL fragment (never sent in requests or Referer headers); every API call must carry it in a header. The token is saved in `~/.local/share/cert-quiz/web-token` (mode 600) so a bookmarked link keeps working; `--new-token` rotates it. The Host header is checked (blocks DNS rebinding) and Origin is checked on every call. The Content-Security-Policy allows only the app's own scripts (no inline script, no framing); inline styles are allowed because the terminal widget (xterm.js, vendored under `web/vendor/`, MIT) needs them. Model output is rendered as text, never as HTML.

**Other devices.** Don't use `--host 0.0.0.0`: it's plain HTTP to your whole network. Instead:

- **LAN:** an SSH tunnel from the other device: `ssh -N -L 8765:127.0.0.1:8765 <server>`, then open the same link on that device. Encrypted, key-authenticated, nothing new exposed.
- **Anywhere (phone):** Cloudflare Tunnel (outbound-only `cloudflared`, no open ports) plus a Cloudflare Access policy that admits only you. cert-quiz verifies the Access login token itself (signature, audience, issuer, expiry, optional email), so a request that comes through Cloudflare without a valid token gets 403 even if the dashboard policy is wrong, and `--public-host` refuses to start without `--access-team`/`--access-aud`. Always-on systemd service with TPM-encrypted keys, hardened tunnel unit and step-by-step setup: [docs/remote-access.md](docs/remote-access.md). The lab terminal has a key bar (Tab, Ctrl+C, arrows) for phone keyboards.

One server, one history: run the server on one machine and reach it from the others, instead of keeping separate histories. `--import-history` merges an old one.

### Lab sandbox

Labs run with rootless **podman** if installed (preferred: root inside the container maps to your own user), else docker (`CERT_QUIZ_LAB_RUNTIME` overrides). Each lab gets a fresh container from `labs/Containerfile` (Ubuntu 24.04 + common tools, user `student` with sudo inside the box) started with `--network none`, all capabilities dropped except the few that `useradd`, `chown` and `sudo` need, and pid/memory/CPU limits. Nothing from the host is mounted. The container is deleted when you end the lab, after 30 idle minutes, or when the server stops; leftovers from a crash are removed at the next start. Checks run as root inside the container and only read state.

History is stored per pack in `~/.local/share/cert-quiz/<pack>/history.jsonl` (mode 600); prepared exams in `.../<pack>/exams/`; settings, readiness snapshots and notes alongside (all mode 600).

## Exam packs

A pack is a JSON file in `packs/`:

```json
{
  "id": "sy0-701",
  "name": "CompTIA Security+ SY0-701",
  "short_name": "Security+",
  "style": "Guidance for the question writer about exam style and terminology.",
  "domains": {"1": {"name": "General Security Concepts", "weight": 12}},
  "objectives": {"1.1": "Compare and contrast various types of security controls."},
  "topics": {"1.1": ["technical controls", "preventive controls"]},
  "exam": {"minutes": 90, "questions": 90, "pbq": 5, "scale": [100, 900], "passing": 750},
  "resources": [{"name": "Your course", "pointer": "section {objective}"}],
  "labs": {"1.1": "A short hands-on task for this objective."},
  "terminal_labs": [{"id": "lx-perms", "objective": "1.1", "title": "...", "minutes": 15, "intro": "...",
                     "setup": "bash run as root before the lab", "post_setup": "optional, after ~ is chowned",
                     "tasks": [{"prompt": "...", "hint": "...", "check": "bash, exit 0 = pass", "explain": "..."}]}]
}
```

Objective ids are `<domain>.<n>`. Weights are the exam's domain percentages. Topics are optional; without them the objective text is used. `exam` is optional (the values above are the defaults) and drives the exam simulation and pace comparisons. `resources` and `labs` feed the study guide; they are optional and the guide works without them. `terminal_labs` are optional; check scripts can use `ans FILE` (the student's ~/answers/FILE with whitespace stripped) and `hist REGEX` (search the student's command history).

## Limits

- The readiness score and time estimate are heuristics built on model-written questions, not a prediction of your real score. The study guide's notes are model-written and checked by a second model, which catches some errors, not all.
- Questions are model-written: useful for recall and weak-spot finding, **not** calibrated to the real exam. PBQs here are structured text tasks; the real exam's simulations (terminals, network diagrams) are richer. The scaled score is a linear estimate, not CompTIA's formula. Use a human-written timed practice exam before booking.
- The cross-check catches some bad questions, not all. When a keyed answer contradicts official material, trust the official material.
- Labs teach in a container: no systemd, journalctl or real network inside. Topics that need those (logs, firewalls, SSH hardening) point to hands-on tasks on your own machines instead.
- API keys go over plain HTTP if your endpoint is plain HTTP. Put TLS in front of the server if the network isn't yours.

## Attribution

The SY0-701 pack's domain names, weights, objective titles and condensed topic terms follow CompTIA's published exam objectives. This project is not affiliated with or endorsed by CompTIA. CompTIA and Security+ are trademarks of CompTIA, Inc.

## License

Copyright (C) 2026 c3rb3rus-ai.

cert-quiz is free software under the GNU Affero General Public License, version 3 only
(SPDX: `AGPL-3.0-only`); see [LICENSE](LICENSE). If you run a modified version for other
people over a network, you must offer them its source code. For other licensing terms, contact
the copyright holder through https://github.com/c3rb3rus-ai.

Third-party material is not covered by this license: CompTIA's exam objective text in
`packs/sy0-701.json` (see Attribution) and the vendored xterm.js in `web/vendor/` (its own MIT
license).

#!/usr/bin/env python3
"""
cert_quiz.py - private certification-exam quiz partner on local LLMs.

One model writes multiple-choice questions from an exam pack (domains, weights, objectives,
topics); a second model answers each one independently and flags disagreements. The quiz
adapts to your recent results, schedules missed or guessed questions for spaced review,
and keeps per-pack history on your machine. Nothing leaves your network.

Talks to OpenAI-compatible endpoints (e.g. llama.cpp llama-server) configured by env vars:

    JSAI_<NAME>_URL           e.g. http://<host>:8080   (with or without /v1)
    JSAI_<NAME>_API_KEY       API key (never pass keys as CLI args)
    JSAI_<NAME>_API_KEY_FILE  optional: read the key from a file instead
    JSAI_<NAME>_MODEL         optional model id/alias

Standard library only. Python 3.10+.

Typical use:
    cert_quiz.py                        # 10 adaptive questions from the default pack
    cert_quiz.py --pack sy0-701 -n 25   # pick a pack explicitly
    cert_quiz.py --mode exam -n 90      # mock exam: pure exam weighting, no adaptation
    cert_quiz.py --objective 4.6 -n 5   # drill one objective
    cert_quiz.py --review 20            # missed/guessed questions due today (1, 3, 7 days)
    cert_quiz.py --stats                # mastery by domain/objective, weak topics, review queue
    cert_quiz.py --check                # test connectivity to both models
    cert_quiz.py --list-packs           # packs available in ./packs
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import random
import re
import sys
import textwrap
import threading
import urllib.error
import urllib.request
from collections import defaultdict
from pathlib import Path

VERSION = "1.1.0"
DEFAULT_PACK = "sy0-701"

# --------------------------------------------------------------------------
# Exam packs: JSON files in ./packs (see packs/sy0-701.json for the format).
# --------------------------------------------------------------------------
PACKS_DIR = Path(__file__).resolve().parent / "packs"
PACK: dict = {}
DOMAINS: dict = {}      # "1" -> (name, weight %)
OBJECTIVES: dict = {}   # "1.1" -> objective text
TOPICS: dict = {}       # "1.1" -> [topic, ...]


def load_pack(name: str) -> None:
    global PACK, DOMAINS, OBJECTIVES, TOPICS
    path = Path(name).expanduser()
    if not path.suffix:
        path = PACKS_DIR / f"{name}.json"
    try:
        p = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError) as e:
        sys.exit(f"Cannot load pack {name} ({e}). Try --list-packs.")
    DOMAINS = {k: (v["name"], v["weight"]) for k, v in p["domains"].items()}
    OBJECTIVES = p["objectives"]
    TOPICS = p.get("topics", {})
    for o in OBJECTIVES:
        if dom_of(o) not in DOMAINS:
            sys.exit(f"Pack error: objective {o} has no domain {dom_of(o)}")
        TOPICS.setdefault(o, [OBJECTIVES[o]])
    PACK = p


def dom_of(objective: str) -> str:
    return objective.split(".")[0]


def list_packs() -> None:
    for f in sorted(PACKS_DIR.glob("*.json")):
        try:
            p = json.loads(f.read_text())
            n = sum(len(v) for v in p.get("topics", {}).values())
            print(f"{f.stem:<12} {p.get('name', '?')}  ({len(p['objectives'])} objectives, {n} topics)")
        except (OSError, json.JSONDecodeError, KeyError):
            print(f"{f.stem:<12} (unreadable)")


LETTERS = "ABCD"
WRAP = 88


def data_dir() -> Path:
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    root = Path(base) / "cert-quiz"
    d = root / PACK["id"]
    d.mkdir(parents=True, exist_ok=True)
    for x in (root, d):
        try:
            os.chmod(x, 0o700)
        except OSError:
            pass
    return d


HISTORY = None  # set in main()


# --------------------------------------------------------------------------
# Model client
# --------------------------------------------------------------------------
class ProviderError(RuntimeError):
    pass


class Provider:
    def __init__(self, name: str, timeout: int = 300):
        self.name = name.lower()
        up = name.upper()
        url = os.environ.get(f"JSAI_{up}_URL", "").strip()
        if not url:
            raise ProviderError(
                f"JSAI_{up}_URL is not set. Example: export JSAI_{up}_URL=http://<host>:8080"
            )
        url = url.rstrip("/")
        if url.endswith("/v1"):
            url = url[:-3]
        self.endpoint = url + "/v1/chat/completions"
        self.models_endpoint = url + "/v1/models"
        self.key = os.environ.get(f"JSAI_{up}_API_KEY", "").strip()
        key_file = os.environ.get(f"JSAI_{up}_API_KEY_FILE", "").strip()
        if not self.key and key_file:
            self.key = Path(key_file).expanduser().read_text().strip()
        self.model = os.environ.get(f"JSAI_{up}_MODEL", "local").strip() or "local"
        self.timeout = timeout

    def _headers(self) -> dict:
        h = {"Content-Type": "application/json"}
        if self.key:
            h["Authorization"] = f"Bearer {self.key}"
        return h

    def check(self) -> str:
        req = urllib.request.Request(self.models_endpoint, headers=self._headers())
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                data = json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 401:
                raise ProviderError(f"{self.name}: 401 Unauthorized - wrong or missing API key")
            raise ProviderError(f"{self.name}: HTTP {e.code}")
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise ProviderError(f"{self.name}: cannot reach {self.models_endpoint} ({e})")
        ids = [m.get("id", "?") for m in data.get("data", [])]
        return ", ".join(ids) or "(no models listed)"

    def chat(self, messages: list, temperature: float = 0.7, max_tokens: int = 4096,
             think: bool = True) -> str:
        body = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            # Passed to the Jinja chat template. Qwen reads enable_thinking,
            # gpt-oss reads reasoning_effort; each ignores the other.
            "chat_template_kwargs": {
                "enable_thinking": think,
                "reasoning_effort": "medium" if think else "low",
            },
        }
        req = urllib.request.Request(
            self.endpoint, data=json.dumps(body).encode(), headers=self._headers(), method="POST"
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                data = json.load(r)
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="replace")[:300]
            if e.code == 401:
                raise ProviderError(f"{self.name}: 401 Unauthorized - check JSAI_{self.name.upper()}_API_KEY")
            raise ProviderError(f"{self.name}: HTTP {e.code}: {detail}")
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise ProviderError(f"{self.name}: request failed ({e})")
        try:
            content = data["choices"][0]["message"].get("content") or ""
        except (KeyError, IndexError):
            raise ProviderError(f"{self.name}: unexpected response shape")
        # Some templates leave reasoning inline.
        content = re.sub(r"<think>.*?</think>", "", content, flags=re.S).strip()
        return content


def extract_json(text: str) -> dict:
    """Pull the first JSON object out of a model reply (handles ```json fences and chatter)."""
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip(), flags=re.M)
    start = text.find("{")
    if start < 0:
        raise ValueError("no JSON object in reply")
    depth, in_str, esc = 0, False, False
    for i in range(start, len(text)):
        c = text[i]
        if in_str:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                in_str = False
        elif c == '"':
            in_str = True
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return json.loads(text[start:i + 1])
    raise ValueError("unterminated JSON object")


# --------------------------------------------------------------------------
# Question generation and independent verification
# --------------------------------------------------------------------------
def gen_system() -> str:
    return f"""You write practice questions for the {PACK['name']} exam.
Rules:
- One question, exactly 4 options, exactly ONE best answer.
- {PACK.get('style', 'The best answer must be clearly defensible from official exam material.')}
- Prefer short realistic scenarios (1-3 sentences) over pure definitions.
- Distractors must be real {PACK.get('short_name', 'exam')} terms that are plausible but wrong for THIS scenario.
- Never use "all of the above", "none of the above", or options that differ only trivially.
- For each option, explain in one or two sentences why it is right or wrong.
Reply with ONLY a JSON object, no prose, in this shape:
{{"objective": "<x.y>", "concept": "<the specific term or idea tested, 2-6 words>",
 "question": "<question text>",
 "options": [{{"text": "...", "why": "..."}}, {{"text": "...", "why": "..."}},
             {{"text": "...", "why": "..."}}, {{"text": "...", "why": "..."}}],
 "answer": <index 0-3 of the correct option>,
 "exam_tip": "<one-sentence memory hook or how to spot this on the exam>"}}"""


def verify_system() -> str:
    return f"""You are a strict {PACK['name']} subject-matter reviewer.
Answer the multiple-choice question yourself using the official exam definitions. Then judge
whether the question is fair: exactly one defensible best answer, no factual errors.
Reply with ONLY a JSON object:
{{"answer": "<A|B|C|D>", "confidence": "<high|medium|low>",
 "flawed": <true|false>, "issue": "<empty, or one sentence on what is wrong>"}}"""


def generate_question(gen: Provider, objective: str, topic: str, avoid: list[str],
                      difficulty: str, think: bool) -> dict:
    dom = DOMAINS[dom_of(objective)][0]
    avoid_txt = "; ".join(avoid[-15:]) if avoid else "none"
    user = (
        f"Domain {dom_of(objective)}: {dom}\n"
        f"Objective {objective}: {OBJECTIVES[objective]}\n"
        f"Topic to test: {topic}\n"
        f"Difficulty: {difficulty}\n"
        f"Recently asked concepts - use a different angle or scenario: {avoid_txt}\n"
        f"Write the question."
    )
    last_err = None
    for _ in range(3):
        raw = gen.chat([{"role": "system", "content": gen_system()}, {"role": "user", "content": user}],
                       temperature=0.8, think=think)
        try:
            q = extract_json(raw)
            opts = q["options"]
            ans = int(q["answer"])
            if len(opts) != 4 or not 0 <= ans <= 3:
                raise ValueError("need 4 options and answer 0-3")
            for o in opts:
                if not str(o.get("text", "")).strip():
                    raise ValueError("empty option")
            # Shuffle locally: models put the right answer in the same slot far too often.
            order = list(range(4))
            random.shuffle(order)
            q["options"] = [opts[i] for i in order]
            q["answer"] = order.index(ans)
            q["objective"] = objective
            q["topic"] = topic
            q.setdefault("concept", "")
            q.setdefault("exam_tip", "")
            q["generator"] = gen.name
            return q
        except (ValueError, KeyError, TypeError, json.JSONDecodeError) as e:
            last_err = e
    raise ProviderError(f"{gen.name} did not return a usable question after 3 tries ({last_err})")


def verify_question(ver: Provider, q: dict) -> dict:
    text = q["question"] + "\n" + "\n".join(
        f"{LETTERS[i]}. {o['text']}" for i, o in enumerate(q["options"]))
    for _ in range(2):
        try:
            raw = ver.chat([{"role": "system", "content": verify_system()},
                            {"role": "user", "content": text}],
                           temperature=0.1, max_tokens=2048, think=False)
            v = extract_json(raw)
            letter = str(v.get("answer", "")).strip().upper()[:1]
            return {
                "verifier": ver.name,
                "answer": LETTERS.index(letter) if letter in LETTERS else None,
                "confidence": v.get("confidence", "?"),
                "flawed": bool(v.get("flawed", False)),
                "issue": v.get("issue", "") or "",
            }
        except (ValueError, KeyError, TypeError, json.JSONDecodeError):
            continue
        except ProviderError as e:
            return {"verifier": ver.name, "error": str(e)}
    return {"verifier": ver.name, "error": "unparseable verifier reply"}


def disputed(q: dict) -> bool:
    v = q.get("verify")
    if not v or "error" in v:
        return False
    return v["flawed"] or v["answer"] != q["answer"]


# --------------------------------------------------------------------------
# History and objective selection
# --------------------------------------------------------------------------
def load_history() -> list[dict]:
    if not HISTORY.exists():
        return []
    out = []
    for line in HISTORY.read_text().splitlines():
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            pass
    return out


def append_history(rec: dict) -> None:
    new = not HISTORY.exists()
    with HISTORY.open("a") as f:
        f.write(json.dumps(rec) + "\n")
    if new:
        os.chmod(HISTORY, 0o600)


HALF_LIFE_DAYS = 7.0          # a result from a week ago counts half as much as one from today
REVIEW_STEPS = [1, 3, 7]      # days until the next review after 0, 1, 2 correct reviews in a row


def parse_ts(r: dict) -> dt.datetime:
    try:
        return dt.datetime.fromisoformat(r["ts"])
    except (KeyError, ValueError):
        return dt.datetime.now()


def decay(r: dict, now: dt.datetime) -> float:
    age = max((now - parse_ts(r)).total_seconds() / 86400, 0.0)
    return 0.5 ** (age / HALF_LIFE_DAYS)


def graded(hist: list[dict]):
    return (r for r in hist if r.get("result") in ("correct", "wrong"))


def objective_stats(hist: list[dict]) -> dict:
    """Raw counts: objective -> [correct, total]."""
    s = defaultdict(lambda: [0, 0])
    for r in graded(hist):
        s[r["objective"]][1] += 1
        if r["result"] == "correct":
            s[r["objective"]][0] += 1
    return s


def mastery(hist: list[dict], now: dt.datetime | None = None) -> dict:
    """Recency-weighted accuracy per objective -> (score 0-1, effective sample size).
    Laplace prior of 1 right + 1 wrong, so an untested objective sits at 0.5."""
    now = now or dt.datetime.now()
    acc = defaultdict(lambda: [0.0, 0.0])
    for r in graded(hist):
        w = decay(r, now)
        acc[r["objective"]][1] += w
        if r["result"] == "correct":
            acc[r["objective"]][0] += w * (0.5 if r.get("guessed") else 1.0)
    return {o: ((c + 1) / (t + 2), t) for o, (c, t) in acc.items()}


def topic_state(hist: list[dict], now: dt.datetime | None = None) -> dict:
    """(objective, topic) -> {"n": times asked, "miss": recency-weighted misses minus hits, >= 0}."""
    now = now or dt.datetime.now()
    st = defaultdict(lambda: {"n": 0, "miss": 0.0})
    for r in hist:
        if not r.get("topic"):
            continue
        k = (r["objective"], r["topic"])
        st[k]["n"] += 1
        if r.get("result") == "wrong":
            st[k]["miss"] += decay(r, now)
        elif r.get("result") == "correct" and r.get("guessed"):
            st[k]["miss"] += 0.5 * decay(r, now)
        elif r.get("result") == "correct":
            st[k]["miss"] -= 0.5 * decay(r, now)
    for v in st.values():
        v["miss"] = max(v["miss"], 0.0)
    return st


def auto_difficulty(m: dict, obj: str) -> str:
    score, n = m.get(obj, (0.5, 0.0))
    if n < 3:
        return "exam"
    if score >= 0.85:
        return "hard"
    if score < 0.5:
        return "easy"
    return "exam"


def pick_objectives(n: int, mode: str, domain: str | None, objective: str | None,
                    hist: list[dict]) -> list[str]:
    if objective:
        if objective not in OBJECTIVES:
            sys.exit(f"Unknown objective {objective}. Valid: {', '.join(OBJECTIVES)}")
        return [objective] * n
    pool = [o for o in OBJECTIVES if not domain or o.startswith(domain + ".")]
    if not pool:
        sys.exit(f"Unknown domain {domain}. Valid: 1-5")
    per_domain = defaultdict(int)
    for o in pool:
        per_domain[dom_of(o)] += 1
    m = mastery(hist)
    weights = []
    for o in pool:
        w = DOMAINS[dom_of(o)][1] / per_domain[dom_of(o)]  # exam weight spread across the domain's objectives
        err = 1 - m.get(o, (0.5, 0))[0]
        if mode == "adaptive":
            w *= 0.3 + 1.4 * err      # mastered objectives still show up, weak ones ~4x as often
        elif mode == "weak":
            w *= err ** 2 * 4
        weights.append(w)
    return random.choices(pool, weights=weights, k=n)


def pick_topic(obj: str, mode: str, tstate: dict) -> str:
    ts = TOPICS[obj]
    if mode == "exam":
        low = min(tstate[(obj, t)]["n"] for t in ts)
        return random.choice([t for t in ts if tstate[(obj, t)]["n"] == low])
    # Unseen topics and recently missed topics win; topics you keep getting right fade.
    w = [(0.5 + 1.5 * tstate[(obj, t)]["miss"]) / (1 + tstate[(obj, t)]["n"]) for t in ts]
    return random.choices(ts, weights=w, k=1)[0]


def review_queue(hist: list[dict], now: dt.datetime | None = None) -> list[tuple]:
    """Spaced repetition over missed questions. Returns [(due, question, streak)] still active."""
    now = now or dt.datetime.now()
    items = {}
    for r in hist:
        if r.get("result") not in ("correct", "wrong"):
            continue
        qt = r["question"]["question"]
        t = parse_ts(r)
        if r["result"] == "wrong" or r.get("guessed"):
            # A miss or a lucky guess (re)starts the cycle: back tomorrow.
            items[qt] = {"q": r["question"], "streak": 0, "due": t + dt.timedelta(days=REVIEW_STEPS[0])}
        elif qt in items and r.get("mode") == "review":
            it = items[qt]
            it["streak"] += 1
            if it["streak"] >= len(REVIEW_STEPS):
                del items[qt]  # retired: right on the 1-, 3- and 7-day reviews
            else:
                it["q"] = r["question"]
                it["due"] = t + dt.timedelta(days=REVIEW_STEPS[it["streak"]])
    return sorted(((v["due"], v["q"], v["streak"]) for v in items.values()), key=lambda x: x[0])


# --------------------------------------------------------------------------
# Terminal UI
# --------------------------------------------------------------------------
def wrap(text: str, indent: str = "") -> str:
    return textwrap.fill(str(text), WRAP, initial_indent=indent, subsequent_indent=indent)


def ask(prompt: str) -> str:
    try:
        return input(prompt).strip()
    except EOFError:
        return "q"


def show_question(num: int, total: int, q: dict) -> None:
    print("\n" + "=" * WRAP)
    dom = dom_of(q["objective"])
    lvl = f" | {q['difficulty']}" if q.get("difficulty") else ""
    print(f"Q{num}/{total}  [{q['objective']} | Domain {dom}: {DOMAINS[dom][0]}{lvl}]")
    print("-" * WRAP)
    print(wrap(q["question"]))
    print()
    for i, o in enumerate(q["options"]):
        print(textwrap.fill(f"{LETTERS[i]}. {o['text']}", WRAP, subsequent_indent="   "))


def reveal(q: dict, choice: int | None) -> None:
    ans = q["answer"]
    print()
    if choice is None:
        print(f"Skipped. Answer: {LETTERS[ans]}")
    elif choice == ans:
        print(f"CORRECT ({LETTERS[ans]})")
    else:
        print(f"WRONG. You picked {LETTERS[choice]}, answer is {LETTERS[ans]}.")
    for i, o in enumerate(q["options"]):
        mark = "*" if i == ans else " "
        print(wrap(f"{mark}{LETTERS[i]}: {o.get('why', '')}", "  "))
    if q.get("exam_tip"):
        print(wrap(f"Tip: {q['exam_tip']}"))
    if q.get("topic"):
        print(wrap(f"Objective topic: {q['topic']}"))
    v = q.get("verify")
    if v and "error" in v:
        print(f"[verifier {v['verifier']} unavailable: {v['error']}]")
    elif v and disputed(q):
        vl = LETTERS[v["answer"]] if v["answer"] is not None else "?"
        print("!" * WRAP)
        print(wrap(f"DISPUTED: {v['verifier']} picked {vl} ({v['confidence']} confidence)."
                   f"{' Issue: ' + v['issue'] if v['issue'] else ''}"))
        print(wrap("Check this one against the official objectives or your study source before "
                   "trusting either model. Disputed questions are excluded from your stats."))
        print("!" * WRAP)


def ask_guessed() -> bool:
    """After a correct answer: did you know it or get lucky? Guesses stay in the review queue."""
    a = ask("Knew it? Enter = yes, g = guessed/unsure: ").lower()
    return a.startswith("g")


def follow_up(gen: Provider, q: dict, think: bool) -> None:
    """Let the user argue with or question the model about this item."""
    convo = [
        {"role": "system", "content": f"You are a concise {PACK['name']} tutor. Answer in under "
         "150 words. If the user makes a good argument that the keyed answer is wrong, say so."},
        {"role": "user", "content": "Question: " + json.dumps(
            {k: q[k] for k in ("question", "options", "answer")})},
        {"role": "assistant", "content": "Understood. What would you like to know?"},
    ]
    while True:
        msg = ask("  ask> ")
        if not msg or msg.lower() in ("q", "n", "next", "done"):
            return
        convo.append({"role": "user", "content": msg})
        try:
            reply = gen.chat(convo, temperature=0.3, max_tokens=2048, think=think)
        except ProviderError as e:
            print(f"  [{e}]")
            return
        convo.append({"role": "assistant", "content": reply})
        print(wrap(reply, "  "))


def run_quiz(args, gen: Provider, ver: Provider | None) -> None:
    hist = load_history()
    objectives = pick_objectives(args.n, args.mode, args.domain, args.objective, hist)
    m = mastery(hist)
    due = [x for x in review_queue(hist) if x[0] <= dt.datetime.now()]
    avoid = defaultdict(list)
    for r in hist[-300:]:
        if r.get("concept"):
            avoid[r["objective"]].append(r["concept"])
    think = not args.fast
    tstate = topic_state(hist)
    lock = threading.Lock()

    def next_topic(obj: str) -> str:
        with lock:
            t = pick_topic(obj, args.mode, tstate)
            tstate[(obj, t)]["n"] += 1
            return t

    def level(obj: str) -> str:
        return auto_difficulty(m, obj) if args.difficulty == "auto" else args.difficulty

    def build(i: int, slot: dict) -> None:
        try:
            obj = objectives[i]
            q = generate_question(gen, obj, next_topic(obj), avoid[obj], level(obj), think)
            q["difficulty"] = level(obj)
            avoid[objectives[i]].append(q.get("concept", ""))
            if ver:
                q["verify"] = verify_question(ver, q)
            slot["q"] = q
        except ProviderError as e:
            slot["err"] = str(e)

    session = {"correct": 0, "wrong": 0, "skipped": 0, "disputed": 0}
    print(f"cert_quiz {VERSION} [{PACK['name']}]: {args.n} questions, mode={args.mode}, writer={gen.name}, "
          f"checker={ver.name if ver else 'none'}")
    if due:
        print(f"Note: {len(due)} missed question(s) are due for review. Run --review first next time.")
    print("Answer with A-D. s = skip, q = quit. After each answer, type a follow-up question "
          "or press Enter for the next one.")
    print("Generating the first question...")

    slot = {}
    worker = threading.Thread(target=build, args=(0, slot), daemon=True)
    worker.start()
    for i in range(args.n):
        worker.join()
        if "err" in slot:
            print(f"\nERROR: {slot['err']}")
            break
        q = slot["q"]
        # Prefetch the next question while the user reads this one.
        slot = {}
        if i + 1 < args.n:
            worker = threading.Thread(target=build, args=(i + 1, slot), daemon=True)
            worker.start()

        show_question(i + 1, args.n, q)
        while True:
            a = ask("\nYour answer: ").upper()
            if a in ("Q", "QUIT"):
                summary(session)
                return
            if a in ("S", "SKIP") or (len(a) == 1 and a in LETTERS):
                break
            print("Type A, B, C, D, s or q.")
        choice = None if a in ("S", "SKIP") else LETTERS.index(a)
        reveal(q, choice)

        is_disp = disputed(q)
        if choice is None:
            result = "skipped"
        elif is_disp:
            result = "disputed"
        else:
            result = "correct" if choice == q["answer"] else "wrong"
        guessed = result == "correct" and ask_guessed()
        if guessed:
            print("Marked as a guess: it goes into your review queue (back tomorrow).")
        session[result] += 1
        session["guessed"] = session.get("guessed", 0) + guessed
        append_history({
            "ts": dt.datetime.now().isoformat(timespec="seconds"),
            "guessed": guessed,
            "mode": args.mode, "objective": q["objective"], "topic": q.get("topic", ""),
            "concept": q.get("concept", ""), "difficulty": q.get("difficulty", ""),
            "result": result, "chosen": choice, "question": q,
        })
        follow_up(gen, q, think)
    summary(session)


def summary(s: dict) -> None:
    graded = s["correct"] + s["wrong"]
    pct = f"{100 * s['correct'] / graded:.0f}%" if graded else "n/a"
    print("\n" + "=" * WRAP)
    g = s.get("guessed", 0)
    gtxt = f" ({g} of them guessed, sent to review)" if g else ""
    print(f"Session: {s['correct']}/{graded} correct ({pct}){gtxt}, {s['skipped']} skipped, "
          f"{s['disputed']} disputed (not scored).")
    print(f"History: {HISTORY}   Run --stats for the breakdown.")


def run_review(args) -> None:
    hist = load_history()
    queue = review_queue(hist)
    now = dt.datetime.now()
    due = queue if args.all else [x for x in queue if x[0] <= now]
    if not due:
        nxt = f" Next one is due {queue[0][0]:%a %b %d %H:%M}." if queue else ""
        print(f"Nothing due. {len(queue)} missed question(s) in the queue.{nxt}"
              " Use --all to review early.")
        return
    todo = due[: args.review]
    print(f"{len(due)} due, reviewing {len(todo)}. Right (and not guessed) on the 1-, 3- and 7-day "
          "reviews retires a question; a miss or a guess resets it to tomorrow.")
    session = {"correct": 0, "wrong": 0, "skipped": 0, "disputed": 0}
    for i, (_, q, streak) in enumerate(todo):
        q = json.loads(json.dumps(q))
        order = list(range(4))
        random.shuffle(order)
        q["options"] = [q["options"][j] for j in order]
        q["answer"] = order.index(q["answer"])
        q.pop("verify", None)
        q.pop("difficulty", None)
        show_question(i + 1, len(todo), q)
        print(f"(review step {streak + 1} of {len(REVIEW_STEPS)})")
        a = ""
        while not (len(a) == 1 and a in LETTERS + "SQ"):
            a = ask("\nYour answer: ").upper()[:1]
        if a == "Q":
            break
        choice = None if a == "S" else LETTERS.index(a)
        reveal(q, choice)
        result = "skipped" if choice is None else ("correct" if choice == q["answer"] else "wrong")
        guessed = result == "correct" and ask_guessed()
        if guessed:
            print("Marked as a guess: this resets it to step 1, back tomorrow.")
        session[result] += 1
        session["guessed"] = session.get("guessed", 0) + guessed
        append_history({"ts": dt.datetime.now().isoformat(timespec="seconds"), "mode": "review",
                        "guessed": guessed,
                        "objective": q["objective"], "topic": q.get("topic", ""),
                        "concept": q.get("concept", ""), "result": result, "chosen": choice,
                        "question": q})
    summary(session)


def run_stats() -> None:
    hist = load_history()
    st = objective_stats(hist)
    if not st:
        print("No graded answers yet.")
        return
    disp = sum(1 for r in hist if r.get("result") == "disputed")
    m = mastery(hist)
    print("Acc = all-time accuracy. Recent = recency-weighted mastery (7-day half-life, a guessed")
    print("correct answer counts half) that drives")
    print("adaptive mode. Level = difficulty adaptive mode will use next.")
    print(f"{'Obj':<5}{'Right':>6}{'Total':>6}{'Acc':>6}{'Recent':>8}{'Level':>7}  Objective")
    weighted, wsum = 0.0, 0
    for d, (dname, dw) in DOMAINS.items():
        dc = dt_ = 0
        print(f"\nDomain {d}: {dname} ({dw}% of exam)")
        for o in (o for o in OBJECTIVES if o.startswith(d + ".")):
            c, t = st.get(o, (0, 0))
            dc += c
            dt_ += t
            acc = f"{100 * c / t:.0f}%" if t else "-"
            rs_, rn = m.get(o, (0.5, 0.0))
            recent = f"{100 * rs_:.0f}%" if t else "-"
            flag = "  <- weak" if rn >= 2 and rs_ < 0.75 else ("  <- untested" if t == 0 else "")
            print(f"{o:<5}{c:>6}{t:>6}{acc:>6}{recent:>8}{auto_difficulty(m, o):>7}  "
                  f"{OBJECTIVES[o][:46]}{flag}")
        if dt_:
            print(f"      domain accuracy {100 * dc / dt_:.0f}% over {dt_} questions")
            weighted += dw * dc / dt_
            wsum += dw
    if wsum:
        print(f"\nExam-weighted accuracy (tested domains only): {weighted / wsum * 100:.0f}%")
        print("Target: 85%+ across ALL five domains with 20+ questions each before you trust it.")
        print("These questions are model-written and not calibrated to the real exam or its PBQs.")
    covered = {(r["objective"], r.get("topic")) for r in hist
               if r.get("result") in ("correct", "wrong") and r.get("topic")}
    total_topics = sum(len(v) for v in TOPICS.values())
    print(f"Syllabus coverage: {len(covered)}/{total_topics} official sub-topics seen at least once")
    ts_ = topic_state(hist)
    weak_topics = sorted(((v["miss"], k) for k, v in ts_.items() if v["miss"] > 0.3), reverse=True)[:8]
    if weak_topics:
        print("\nWeakest sub-topics right now (adaptive mode targets these):")
        for miss, (o, t) in weak_topics:
            print(f"  {o}  {t}")
    queue = review_queue(hist)
    now = dt.datetime.now()
    print(f"Review queue: {sum(1 for x in queue if x[0] <= now)} due now, {len(queue)} total")
    print(f"Disputed questions excluded: {disp}")


def main() -> None:
    global HISTORY
    p = argparse.ArgumentParser(description="Certification-exam quiz partner on local LLMs.")
    p.add_argument("--pack", default=os.environ.get("CERT_QUIZ_PACK", DEFAULT_PACK),
                   help=f"exam pack name in ./packs or a path to a pack JSON (default {DEFAULT_PACK})")
    p.add_argument("--list-packs", action="store_true", help="list available exam packs")
    p.add_argument("-n", type=int, default=10, help="number of questions (default 10)")
    p.add_argument("--mode", choices=["adaptive", "exam", "weak"], default="adaptive",
                   help="adaptive (default) = exam weighting tilted toward your recent weak spots; "
                        "exam = pure exam weighting; weak = mostly your worst objectives")
    p.add_argument("--domain", help="limit to one domain, 1-5")
    p.add_argument("--objective", help="drill one objective, e.g. 4.6")
    p.add_argument("--difficulty", choices=["auto", "easy", "exam", "hard"], default="auto",
                   help="auto (default) = per objective from your recent accuracy")
    p.add_argument("--provider", default=os.environ.get("CERT_QUIZ_WRITER", "x3"),
                   help="provider NAME that writes questions (JSAI_<NAME>_URL; default x3, "
                        "or CERT_QUIZ_WRITER)")
    p.add_argument("--verify", default=os.environ.get("CERT_QUIZ_CHECKER", "desktop"),
                   help="provider NAME that independently answers each question (default desktop, "
                        "or CERT_QUIZ_CHECKER); 'none' to skip")
    p.add_argument("--fast", action="store_true", help="turn off model thinking (faster, sloppier)")
    p.add_argument("--timeout", type=int, default=300, help="per-request timeout seconds")
    p.add_argument("--review", type=int, metavar="N",
                   help="re-ask up to N missed questions that are due (spaced 1, 3, 7 days)")
    p.add_argument("--all", action="store_true", help="with --review: include ones not yet due")
    p.add_argument("--stats", action="store_true", help="show accuracy by domain and objective")
    p.add_argument("--check", action="store_true", help="test connectivity to the models")
    p.add_argument("--objectives", action="store_true", help="list the pack's objectives")
    args = p.parse_args()

    if args.list_packs:
        list_packs()
        return
    load_pack(args.pack)
    HISTORY = data_dir() / "history.jsonl"

    if args.objectives:
        for o, t in OBJECTIVES.items():
            print(f"{o}  {t}")
        return
    if args.stats:
        run_stats()
        return
    if args.review:
        run_review(args)
        return

    try:
        gen = Provider(args.provider, args.timeout)
        ver = None if args.verify.lower() == "none" else Provider(args.verify, args.timeout)
    except (ProviderError, OSError) as e:
        sys.exit(f"Config error: {e}")
    if ver and ver.endpoint == gen.endpoint:
        print("Warning: writer and checker are the same model; the check is close to worthless.")

    if args.check:
        ok = True
        for prov in filter(None, (gen, ver)):
            try:
                print(f"{prov.name}: OK - models: {prov.check()}")
            except ProviderError as e:
                ok = False
                print(f"FAIL {e}")
        sys.exit(0 if ok else 1)

    try:
        run_quiz(args, gen, ver)
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()

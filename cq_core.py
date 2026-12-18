"""
cq_core.py - engine shared by the terminal and browser front ends of cert-quiz.

Packs, model client, item generation/verification for multiple-choice and PBQ items,
scoring, history, adaptive selection, spaced review, quiz/review sessions and exam
simulation. Standard library only.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import random
import re
import threading
import time
import urllib.error
import urllib.request
from collections import defaultdict
from pathlib import Path

VERSION = "1.8.0"
DEFAULT_PACK = "sy0-701"
ROOT = Path(__file__).resolve().parent
PACKS_DIR = ROOT / "packs"

PACK: dict = {}
DOMAINS: dict = {}      # "1" -> (name, weight %)
OBJECTIVES: dict = {}   # "1.1" -> objective text
TOPICS: dict = {}       # "1.1" -> [topic, ...]
HISTORY: Path | None = None
LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"

# Editors a terminal lab may offer ("editors" in a lab). Name -> command run in the container.
# A fixed allowlist: the chosen name comes from the browser and ends up on a command line.
EDITORS = {"nvim": "nvim", "vim": "vim", "vi": "vim.tiny", "nano": "nano"}

EXAM_DEFAULTS = {"minutes": 90, "questions": 90, "pbq": 5, "scale": [100, 900], "passing": 750}


class PackError(RuntimeError):
    pass


def dom_of(objective: str) -> str:
    return objective.split(".")[0]


def load_pack(name: str) -> None:
    global PACK, DOMAINS, OBJECTIVES, TOPICS, HISTORY
    path = Path(name).expanduser()
    if not path.suffix:
        path = PACKS_DIR / f"{name}.json"
    try:
        p = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError) as e:
        raise PackError(f"Cannot load pack {name} ({e}). Try --list-packs.")
    # Build everything in locals first, so a broken pack leaves the loaded one untouched.
    try:
        domains = {k: (v["name"], v["weight"]) for k, v in p["domains"].items()}
        objectives = p["objectives"]
        topics = p.get("topics", {})
        for o in objectives:
            if dom_of(o) not in domains:
                raise PackError(f"Pack error: objective {o} has no domain {dom_of(o)}")
            topics.setdefault(o, [objectives[o]])
        for lab in p.get("terminal_labs", []):
            if lab.get("objective") not in objectives or not lab.get("tasks"):
                raise PackError(f"Pack error: terminal lab {lab.get('id')} has a bad objective or no tasks")
            bad = [e for e in lab.get("editors", []) if e not in EDITORS]
            if bad or not isinstance(lab.get("editors", []), list):
                raise PackError(f"Pack error: terminal lab {lab.get('id')} lists unknown editors {bad}; "
                                f"known: {', '.join(EDITORS)}")
        related = p.get("related", {})
        if not isinstance(related, dict) or any(o not in objectives or not isinstance(t, str)
                                                for o, t in related.items()):
            raise PackError("Pack error: 'related' must map this pack's objectives to text")
    except (KeyError, TypeError, AttributeError) as e:
        raise PackError(f"Pack error in {name}: missing or malformed field {e}")
    p["exam"] = {**EXAM_DEFAULTS, **p.get("exam", {})}
    DOMAINS, OBJECTIVES, TOPICS = domains, objectives, topics
    PACK = p
    HISTORY = data_dir() / "history.jsonl"


def list_packs() -> list[dict]:
    out = []
    for f in sorted(PACKS_DIR.glob("*.json")):
        try:
            p = json.loads(f.read_text())
            out.append({"id": f.stem, "name": p.get("name", "?"), "objectives": len(p["objectives"]),
                        "topics": sum(len(v) for v in p.get("topics", {}).values())})
        except (OSError, json.JSONDecodeError, KeyError):
            out.append({"id": f.stem, "name": "(unreadable)", "objectives": 0, "topics": 0})
    return out


def data_dir() -> Path:
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    root = Path(base) / "cert-quiz"
    d = root / PACK["id"]
    (d / "exams").mkdir(parents=True, exist_ok=True)
    for x in (root, d, d / "exams"):
        try:
            os.chmod(x, 0o700)
        except OSError:
            pass
    return d


def now_iso() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")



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
        if not url.lower().startswith(("http://", "https://")):
            raise ProviderError(f"JSAI_{up}_URL must start with http:// or https:// (got {url!r})")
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
        req = urllib.request.Request(self.models_endpoint, headers=self._headers())  # noqa: S310 - scheme checked in __init__
        try:
            with urllib.request.urlopen(req, timeout=15) as r:  # noqa: S310 - scheme checked in __init__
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
        req = urllib.request.Request(  # noqa: S310 - scheme checked in __init__
            self.endpoint, data=json.dumps(body).encode(), headers=self._headers(), method="POST"
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:  # noqa: S310 - scheme checked in __init__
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


# --------------------------------------------------------------------------
# Items. Types: mcq (one answer), multi (choose k), order (sequence),
# match (left item -> right option), table (row -> column), command (typed command; packs
# opt in with "item_types": ["command"]).
# Canonical response: int for mcq, str for command, list[int] for the rest.
# --------------------------------------------------------------------------
PBQ_TYPES = ["multi", "order", "match", "table"]
PBQ_WEIGHTS = [0.3, 0.25, 0.25, 0.2]
TYPE_NAMES = {"mcq": "Multiple choice", "multi": "Multiple response", "order": "Ordering",
              "match": "Matching", "table": "Table", "command": "Type the command"}
COMMAND_MAX = 300           # characters in a typed command answer
COMMAND_SHARE = 0.3         # share of non-PBQ items that are command items, in packs that opt in


def norm_command(text: str) -> str:
    """Whitespace-insensitive, case-sensitive form of a typed command ('$ ' prompt dropped)."""
    s = " ".join(str(text).split())
    return s[2:] if s.startswith("$ ") else s


def qtype(q: dict) -> str:
    return q.get("type", "mcq")


def answer_letters(q: dict, ans) -> str:
    if qtype(q) == "command":
        return str(ans)
    if qtype(q) == "mcq":
        return LETTERS[ans] if isinstance(ans, int) else "?"
    return ",".join(LETTERS[i] if i >= 0 else "-" for i in ans)


def instructions(q: dict) -> str:
    t = qtype(q)
    if t == "command":
        return "Type the command, exactly as you would run it"
    if t == "mcq":
        return "Answer with one letter, e.g. B"
    if t == "multi":
        return f"Choose {len(q['answer'])}. Answer with letters, e.g. A,C"
    if t == "order":
        return f"Put all {len(q['items'])} in the correct order, first to last, e.g. C,A,D,B"
    if t == "match":
        return (f"For items 1-{len(q['left'])} in order, give the letter of the matching option, "
                f"e.g. C,A,B (options may be unused)")
    return f"For rows 1-{len(q['rows'])} in order, give the column letter, e.g. A,B,A"


def render_text(q: dict) -> str:
    """Plain-text rendering used by the terminal and by the checker model."""
    t = qtype(q)
    out = [q["question"], ""]
    if t in ("mcq", "multi"):
        out += [f"{LETTERS[i]}. {o['text']}" for i, o in enumerate(q["options"])]
    elif t == "order":
        out += [f"{LETTERS[i]}. {x}" for i, x in enumerate(q["items"])]
    elif t == "match":
        out += [f"{i + 1}. {x}" for i, x in enumerate(q["left"])]
        out += ["", "Options:"] + [f"{LETTERS[i]}. {x}" for i, x in enumerate(q["right"])]
    elif t == "table":
        out += ["Columns: " + "   ".join(f"{LETTERS[i]} = {c}" for i, c in enumerate(q["columns"])), ""]
        out += [f"{i + 1}. {r}" for i, r in enumerate(q["rows"])]
    return "\n".join(out)


def parse_response(q: dict, text, partial: bool = False) -> object:
    """Text like 'A,C' or 'CAB' (or a list from the browser) -> canonical response. ValueError if invalid.
    partial=True (exam simulation): a PBQ may be left partly done and still earn partial credit;
    unfilled match/table slots are None from the browser and stored as -1."""
    t = qtype(q)
    if t == "command":
        if not isinstance(text, str):
            raise ValueError("a typed command")
        s = norm_command(text)
        if not s or len(s) > COMMAND_MAX:
            raise ValueError(f"a command of 1-{COMMAND_MAX} characters")
        return s
    if isinstance(text, list):
        if partial and t in ("match", "table"):
            if all(x is None for x in text):
                raise ValueError("at least one part")
            text = [-1 if x is None else x for x in text]
        idx = [int(x) for x in text]
    elif isinstance(text, int):
        idx = [text]
    else:
        toks = re.findall(r"[A-Za-z?-]" if partial else r"[A-Za-z]", str(text).upper())
        idx = [-1 if c in "?-" else LETTERS.index(c) for c in toks]
        if partial and t in ("match", "table") and all(i < 0 for i in idx):
            raise ValueError("at least one part")
    if t == "mcq":
        if len(idx) != 1 or not 0 <= idx[0] < len(q["options"]):
            raise ValueError("one letter")
        return idx[0]
    if t == "multi":
        k = len(q["answer"])
        if (not 1 <= len(set(idx)) <= k if partial else len(set(idx)) != k) or any(not 0 <= i < len(q["options"]) for i in idx):
            raise ValueError(f"exactly {k} different letters")
        return sorted(set(idx))
    if t == "order":
        n = len(q["items"])
        if sorted(idx) != list(range(n)):
            raise ValueError(f"each of the {n} letters exactly once")
        return idx
    lo = -1 if partial else 0
    if t == "match":
        if len(idx) != len(q["left"]) or any(not lo <= i < len(q["right"]) for i in idx):
            raise ValueError(f"{len(q['left'])} letters")
        return idx
    if len(idx) != len(q["rows"]) or any(not lo <= i < len(q["columns"]) for i in idx):
        raise ValueError(f"{len(q['rows'])} letters")
    return idx


def score_item(q: dict, resp) -> float:
    if resp is None:
        return 0.0
    t, ans = qtype(q), q["answer"]
    if t == "command":
        ok = {norm_command(a) for a in [ans, *q.get("accept", [])]}
        return 1.0 if norm_command(resp) in ok else 0.0
    if t == "mcq":
        return 1.0 if resp == ans else 0.0
    if t == "multi":
        sel, key = set(resp), set(ans)
        return max(0.0, (len(sel & key) - len(sel - key)) / len(key))
    return sum(1 for a, b in zip(resp, ans) if a == b) / len(ans)


def public_view(q: dict) -> dict:
    """What the browser may see before answering: no key, no explanations."""
    keep = {"type", "objective", "question", "options", "items", "left", "right", "rows",
            "columns", "difficulty"}
    v = {k: (val if k != "options" else [{"text": o["text"]} for o in val])
         for k, val in q.items() if k in keep}
    v["type"] = qtype(q)
    v["domain"] = DOMAINS[dom_of(q["objective"])][0]
    v["instructions"] = instructions(q)
    if qtype(q) == "multi":
        v["choose"] = len(q["answer"])
    return v


def reshuffle(q: dict) -> dict:
    """Fresh copy with options/items/right side shuffled (keeps the key consistent)."""
    q = json.loads(json.dumps(q))
    t = qtype(q)
    if t in ("mcq", "multi"):
        order = list(range(len(q["options"])))
        random.shuffle(order)
        q["options"] = [q["options"][j] for j in order]
        if t == "mcq":
            q["answer"] = order.index(q["answer"])
        else:
            q["answer"] = sorted(order.index(a) for a in q["answer"])
    elif t == "order":
        correct = [q["items"][i] for i in q["answer"]]
        random.shuffle(q["items"])
        q["answer"] = [q["items"].index(x) for x in correct]
    elif t == "match":
        correct = [q["right"][i] for i in q["answer"]]
        random.shuffle(q["right"])
        q["answer"] = [q["right"].index(x) for x in correct]
    q.pop("verify", None)
    return q


# --------------------------------------------------------------------------
# Generation and verification
# --------------------------------------------------------------------------
SHAPES = {
    "mcq": """{"concept": "<term tested, 2-6 words>", "question": "<question>",
 "options": [{"text": "...", "why": "..."}, {"text": "...", "why": "..."},
             {"text": "...", "why": "..."}, {"text": "...", "why": "..."}],
 "answer": <index 0-3 of the single correct option>,
 "exam_tip": "<one-sentence memory hook>"}
Exactly 4 options, exactly ONE correct.""",
    "multi": """{"concept": "...", "question": "<scenario ending with 'Choose two.' or 'Choose three.'>",
 "options": [{"text": "...", "correct": true, "why": "..."}, ... 5 or 6 options ...],
 "exam_tip": "..."}
5 or 6 options; exactly 2 or 3 have "correct": true, and the question must say how many to choose.""",
    "order": """{"concept": "...", "question": "<instruction, e.g. 'Place the incident response phases in order.'>",
 "steps": ["<first>", "<second>", ... 4 to 6 steps in the CORRECT order ...],
 "explanation": "<why this order>", "exam_tip": "..."}
Only use sequences with one defensible order (processes, phases, order of volatility, etc.).""",
    "match": """{"concept": "...", "question": "<instruction, e.g. 'Match each indicator to the most likely attack.'>",
 "pairs": [{"left": "<item>", "right": "<its match>", "why": "..."}, ... 4 or 5 pairs ...],
 "distractors": ["<plausible unused option>", ... 0 to 2 ...],
 "exam_tip": "..."}
Each left item has exactly one correct right option; right options are all different.""",
    "command": """{"concept": "...", "question": "<a task, e.g. 'Which command shows every listening TCP port with its process?'>",
 "answer": "<the single most standard command that does it>",
 "accept": ["<other equally correct forms, e.g. reordered or long options>", ... 0 to 5 ...],
 "explanation": "<what each part does>", "exam_tip": "..."}
The answer must be one command line that really works as written on a current Linux system (or an exact
editor command like :wq). Put every common correct variant in "accept"; a correct answer missing from
the list will be marked wrong.""",
    "table": """{"concept": "...", "question": "<scenario + instruction, e.g. a firewall policy and 'Mark each rule Allow or Deny.'>",
 "columns": ["<choice 1>", "<choice 2>", ... 2 to 4 short column labels ...],
 "rows": [{"text": "<row, e.g. a rule, log line or control>", "answer": "<one of the column labels>", "why": "..."}, ... 4 to 6 rows ...],
 "exam_tip": "..."}
Every row has exactly one correct column given the scenario.""",
}


def gen_system(kind: str) -> str:
    what = ("multiple-choice question" if kind == "mcq" else "type-the-command item" if kind == "command" else f"performance-based ({TYPE_NAMES[kind].lower()}) item")
    return f"""You write practice items for the {PACK['name']} exam. Write one {what}.
Rules:
- {PACK.get('style', 'Everything must be clearly defensible from official exam material.')}
- Prefer short realistic scenarios over pure definitions.
- Distractors must be real {PACK.get('short_name', 'exam')} terms that are plausible but wrong here.
- Never use "all of the above" or "none of the above".
- Explanations: one or two sentences each.
Reply with ONLY a JSON object, no prose, in this shape:
{SHAPES[kind]}"""


def verify_system() -> str:
    return f"""You are a strict {PACK['name']} subject-matter reviewer.
Answer the item yourself using the official exam definitions, in the answer format given.
Then judge whether it is fair: exactly one defensible answer, no factual errors.
Reply with ONLY a JSON object:
{{"answer": "<in the format instructed: letters such as B, A,C or C,A,D,B, or the exact command for a type-the-command item>", "confidence": "<high|medium|low>",
 "flawed": <true|false>, "issue": "<empty, or one sentence on what is wrong>"}}"""


def _build_item(kind: str, raw: dict) -> dict:
    q = {"type": kind, "concept": raw.get("concept", ""), "question": str(raw["question"]).strip(),
         "exam_tip": raw.get("exam_tip", "")}
    if not q["question"]:
        raise ValueError("empty question")
    if kind == "command":
        ans = norm_command(raw["answer"])
        acc = raw.get("accept", [])
        if not isinstance(acc, list):
            raise TypeError("accept must be a list")
        if not ans or len(ans) > COMMAND_MAX:
            raise ValueError(f"command answer must be 1-{COMMAND_MAX} characters")
        q["answer"] = ans
        q["accept"] = [a for a in (norm_command(x) for x in acc[:6]) if a and len(a) <= COMMAND_MAX and a != ans]
        q["explanation"] = raw.get("explanation", "")
    elif kind == "mcq":
        opts, ans = raw["options"], int(raw["answer"])
        if len(opts) != 4 or not 0 <= ans <= 3 or any(not str(o.get("text", "")).strip() for o in opts):
            raise ValueError("need 4 options and answer 0-3")
        q["options"] = [{"text": o["text"], "why": o.get("why", "")} for o in opts]
        q["answer"] = ans
    elif kind == "multi":
        opts = raw["options"]
        key = [i for i, o in enumerate(opts) if o.get("correct") is True]
        if not 5 <= len(opts) <= 6 or not 2 <= len(key) <= 3:
            raise ValueError("multi needs 5-6 options, 2-3 correct")
        q["options"] = [{"text": o["text"], "why": o.get("why", "")} for o in opts]
        q["answer"] = key
    elif kind == "order":
        steps = [str(s) for s in raw["steps"]]
        if not 4 <= len(steps) <= 6 or len(set(steps)) != len(steps):
            raise ValueError("order needs 4-6 distinct steps")
        q["items"], q["answer"] = steps, list(range(len(steps)))
        q["explanation"] = raw.get("explanation", "")
    elif kind == "match":
        pairs = raw["pairs"]
        rights = [str(p["right"]) for p in pairs] + [str(d) for d in raw.get("distractors", [])][:2]
        if not 3 <= len(pairs) <= 6 or len(set(rights)) != len(rights):
            raise ValueError("match needs 3-6 pairs with distinct options")
        q["left"] = [str(p["left"]) for p in pairs]
        q["right"] = rights
        q["answer"] = list(range(len(pairs)))
        q["why"] = [p.get("why", "") for p in pairs]
    elif kind == "table":
        cols = [str(c) for c in raw["columns"]]
        rows = raw["rows"]
        if not 2 <= len(cols) <= 4 or not 3 <= len(rows) <= 7:
            raise ValueError("table needs 2-4 columns, 3-7 rows")
        q["columns"], q["rows"] = cols, [str(r["text"]) for r in rows]
        low = [c.lower() for c in cols]
        q["answer"] = [low.index(str(r["answer"]).strip().lower()) for r in rows]
        q["why"] = [r.get("why", "") for r in rows]
    return reshuffle(q)


def generate_item(gen, objective: str, topic: str, kind: str, avoid: list[str], difficulty: str,
                  think: bool) -> dict:
    dom = DOMAINS[dom_of(objective)][0]
    avoid_txt = "; ".join(avoid[-15:]) if avoid else "none"
    user = (f"Domain {dom_of(objective)}: {dom}\nObjective {objective}: {OBJECTIVES[objective]}\n"
            f"Topic to test: {topic}\nDifficulty: {difficulty}\n"
            f"Recently asked concepts - use a different angle or scenario: {avoid_txt}\nWrite the item.")
    last_err = None
    for _ in range(3):
        raw = gen.chat([{"role": "system", "content": gen_system(kind)}, {"role": "user", "content": user}],
                       temperature=0.8, think=think)
        try:
            q = _build_item(kind, extract_json(raw))
            q.update({"objective": objective, "topic": topic, "difficulty": difficulty,
                      "generator": gen.name})
            return q
        except (ValueError, KeyError, TypeError, IndexError, json.JSONDecodeError) as e:
            last_err = e
    raise ProviderError(f"{gen.name} did not return a usable {kind} item after 3 tries ({last_err})")


def verify_item(ver, q: dict) -> dict:
    text = render_text(q) + "\n\nAnswer format: " + instructions(q)
    for _ in range(2):
        try:
            raw = ver.chat([{"role": "system", "content": verify_system()},
                            {"role": "user", "content": text}], temperature=0.1, max_tokens=2048,
                           think=False)
            v = extract_json(raw)
            try:
                resp = parse_response(q, str(v.get("answer", "")))
            except ValueError:
                resp = None
            return {"verifier": ver.name, "answer": resp, "confidence": v.get("confidence", "?"),
                    "flawed": bool(v.get("flawed", False)), "issue": v.get("issue", "") or ""}
        except (ValueError, KeyError, TypeError, json.JSONDecodeError):
            continue
        except ProviderError as e:
            return {"verifier": ver.name, "error": str(e)}
    return {"verifier": ver.name, "error": "unparseable verifier reply"}


def disputed(q: dict) -> bool:
    v = q.get("verify")
    if not v or "error" in v:
        return False
    return v["flawed"] or v["answer"] is None or score_item(q, v["answer"]) < 1.0


def tutor(gen, q: dict, convo: list, message: str, think: bool) -> str:
    if not convo:
        convo += [
            {"role": "system", "content": f"You are a concise {PACK['name']} tutor. Answer in under "
             "150 words. If the user makes a good argument that the keyed answer is wrong, say so."},
            {"role": "user", "content": "Item:\n" + render_text(q) + "\nKeyed answer: "
             + answer_letters(q, q["answer"])},
            {"role": "assistant", "content": "Understood. What would you like to know?"},
        ]
    convo.append({"role": "user", "content": message})
    reply = gen.chat(convo, temperature=0.3, max_tokens=2048, think=think)
    convo.append({"role": "assistant", "content": reply})
    return reply


def explanation(q: dict) -> list[str]:
    """Human-readable answer key + reasons, for the reveal."""
    t = qtype(q)
    out = []
    if t in ("mcq", "multi"):
        key = [q["answer"]] if t == "mcq" else q["answer"]
        for i, o in enumerate(q["options"]):
            out.append(f"{'*' if i in key else ' '}{LETTERS[i]}: {o.get('why', '')}")
    elif t == "command":
        out.append("Answer: " + q["answer"])
        if q.get("accept"):
            out.append("Also accepted: " + " | ".join(q["accept"]))
        if q.get("explanation"):
            out.append(q["explanation"])
    elif t == "order":
        out.append("Correct order: " + " -> ".join(q["items"][i] for i in q["answer"]))
        if q.get("explanation"):
            out.append(q["explanation"])
    elif t == "match":
        for i, l in enumerate(q["left"]):
            out.append(f"{i + 1}. {l} -> {LETTERS[q['answer'][i]]}. {q['right'][q['answer'][i]]}"
                       + (f"  ({q['why'][i]})" if q.get("why") and q["why"][i] else ""))
    elif t == "table":
        for i, r in enumerate(q["rows"]):
            out.append(f"{i + 1}. {r} -> {q['columns'][q['answer'][i]]}"
                       + (f"  ({q['why'][i]})" if q.get("why") and q["why"][i] else ""))
    if q.get("exam_tip"):
        out.append(f"Tip: {q['exam_tip']}")
    if q.get("topic"):
        out.append(f"Objective {q['objective']} topic: {q['topic']}")
    return out


def dispute_text(q: dict) -> str | None:
    v = q.get("verify")
    if v and "error" in v:
        return f"Checker {v['verifier']} unavailable: {v['error']}"
    if v and disputed(q):
        their = answer_letters(q, v["answer"]) if v["answer"] is not None else "?"
        return (f"DISPUTED: {v['verifier']} answered {their} ({v['confidence']} confidence)."
                + (f" Issue: {v['issue']}" if v["issue"] else "")
                + " Check this against official material. Not scored.")
    return None


# --------------------------------------------------------------------------
# History, ratings, adaptation, review
# --------------------------------------------------------------------------
HALF_LIFE_DAYS = 7.0
REVIEW_STEPS = [1, 3, 7]
RATING_CREDIT = {1: 0.25, 2: 0.5, 3: 0.75, 4: 1.0, 5: 1.0}
RATING_LABELS = {1: "Guessed", 2: "Narrowed it down, unsure", 3: "Partly understand",
                 4: "Understand it", 5: "Could explain it to someone"}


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


def rating_of(r: dict) -> int | None:
    if r.get("rating"):
        return int(r["rating"])
    if r.get("guessed"):
        return 1
    return None


def credit_of(r: dict) -> float:
    """0-1 credit for a graded record: partial PBQ score x understanding rating."""
    if r.get("result") == "correct":
        rt = rating_of(r)
        return RATING_CREDIT.get(rt, 1.0) if rt else 1.0
    return float(r.get("score", 0.0) or 0.0) * 0.5   # partial PBQ credit, discounted


UNKNOWN_TIME = dt.datetime(1970, 1, 1)   # missing/garbled timestamps count as very old, never as fresh


def parse_ts(r: dict) -> dt.datetime:
    try:
        return dt.datetime.fromisoformat(r["ts"])
    except (KeyError, TypeError, ValueError):
        return UNKNOWN_TIME


def decay(r: dict, now: dt.datetime) -> float:
    age = max((now - parse_ts(r)).total_seconds() / 86400, 0.0)
    return 0.5 ** (age / HALF_LIFE_DAYS)


def graded(hist: list[dict]):
    return (r for r in hist if r.get("result") in ("correct", "wrong"))


def mastery(hist: list[dict], now: dt.datetime | None = None) -> dict:
    """Recency-weighted credit per objective -> (score 0-1, effective sample size)."""
    now = now or dt.datetime.now()
    acc = defaultdict(lambda: [0.0, 0.0])
    for r in graded(hist):
        w = decay(r, now)
        acc[r["objective"]][1] += w
        acc[r["objective"]][0] += w * credit_of(r)
    return {o: ((c + 1) / (t + 2), t) for o, (c, t) in acc.items()}


def topic_state(hist: list[dict], now: dt.datetime | None = None) -> dict:
    now = now or dt.datetime.now()
    st = defaultdict(lambda: {"n": 0, "miss": 0.0})
    for r in hist:
        if not r.get("topic"):
            continue
        k = (r["objective"], r["topic"])
        st[k]["n"] += 1
        if r.get("result") in ("correct", "wrong"):
            c = credit_of(r)
            st[k]["miss"] += (1 - c) * decay(r, now) if c < 1 else -0.5 * decay(r, now)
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
            raise PackError(f"Unknown objective {objective}. Valid: {', '.join(OBJECTIVES)}")
        return [objective] * n
    pool = [o for o in OBJECTIVES if not domain or dom_of(o) == str(domain)]
    if not pool:
        raise PackError(f"Unknown domain {domain}. Valid: {', '.join(DOMAINS)}")
    per_domain = defaultdict(int)
    for o in pool:
        per_domain[dom_of(o)] += 1
    m = mastery(hist)
    weights = []
    for o in pool:
        w = DOMAINS[dom_of(o)][1] / per_domain[dom_of(o)]
        err = 1 - m.get(o, (0.5, 0))[0]
        if mode == "adaptive":
            w *= 0.3 + 1.4 * err
        elif mode == "weak":
            w *= err ** 2 * 4
        weights.append(w)
    return random.choices(pool, weights=weights, k=n)


def pick_topic(obj: str, mode: str, tstate: dict) -> str:
    ts = TOPICS[obj]
    if mode == "exam":
        low = min(tstate[(obj, t)]["n"] for t in ts)
        return random.choice([t for t in ts if tstate[(obj, t)]["n"] == low])
    w = [(0.5 + 1.5 * tstate[(obj, t)]["miss"]) / (1 + tstate[(obj, t)]["n"]) for t in ts]
    return random.choices(ts, weights=w, k=1)[0]


def plan_types(n: int, pbq: int, pbq_first: bool) -> list[str]:
    pbq = max(0, min(pbq, n))
    plain = ["command" if "command" in PACK.get("item_types", []) and random.random() < COMMAND_SHARE else "mcq"
             for _ in range(n - pbq)]
    kinds = random.choices(PBQ_TYPES, weights=PBQ_WEIGHTS, k=pbq) + plain
    if not pbq_first:
        random.shuffle(kinds)
    return kinds


def item_key(q: dict) -> str:
    return qtype(q) + "|" + q["question"]


def review_queue(hist: list[dict], now: dt.datetime | None = None) -> list[tuple]:
    """Spaced review. Returns [(due, item, streak)] still active, soonest first.
    Wrong or rating 1-2: back tomorrow, cycle restarts. Rating 3: 3 days / same step.
    Rating 4: next step. Rating 5: skip a step. Retired after the 7-day step."""
    items = {}
    for r in hist:
        if r.get("result") not in ("correct", "wrong") or "question" not in r:
            continue
        q = r["question"]
        k = item_key(q)
        t = parse_ts(r)
        rt = rating_of(r) or 4
        in_queue = k in items
        if r["result"] == "wrong" or rt <= 2:
            items[k] = {"q": q, "streak": 0, "due": t + dt.timedelta(days=REVIEW_STEPS[0])}
        elif rt == 3:
            s = items[k]["streak"] if in_queue else 0
            items[k] = {"q": q, "streak": s, "due": t + dt.timedelta(days=max(3, REVIEW_STEPS[s]))}
        elif in_queue and r.get("mode") == "review":
            it = items[k]
            it["streak"] += 2 if rt == 5 else 1
            if it["streak"] >= len(REVIEW_STEPS):
                del items[k]
            else:
                it["q"], it["due"] = q, t + dt.timedelta(days=REVIEW_STEPS[it["streak"]])
    return sorted(((v["due"], v["q"], v["streak"]) for v in items.values()), key=lambda x: x[0])


# --------------------------------------------------------------------------
# Sessions (used by both front ends)
# --------------------------------------------------------------------------
class QuizSession:
    """Generates items in the background (one ahead), grades answers, records history."""

    def __init__(self, gen, ver, n: int, mode: str = "adaptive", pbq: int = 0, domain=None,
                 objective=None, difficulty: str = "auto", think: bool = True, minutes: float = 0):
        hist = load_history()
        self.gen, self.ver, self.n, self.mode, self.think = gen, ver, n, mode, think
        self.objectives = pick_objectives(n, mode, domain, objective, hist)
        self.kinds = plan_types(n, pbq, pbq_first=False)
        self.m = mastery(hist)
        self.tstate = topic_state(hist)
        self.avoid = defaultdict(list)
        for r in hist[-300:]:
            if r.get("concept"):
                self.avoid[r["objective"]].append(r["concept"])
        self.difficulty = difficulty
        self.lock = threading.Lock()
        self.slots: dict[int, dict] = {}
        self.threads: dict[int, threading.Thread] = {}
        self.index = -1
        self.current: dict | None = None
        self.shown_at = 0.0
        self.last: dict | None = None      # last graded record awaiting rating
        self.convo: list = []
        self.stats = {"correct": 0, "wrong": 0, "skipped": 0, "disputed": 0, "secs": 0.0,
                      "answered": 0, "ratings": []}
        self.started = time.time()
        self.deadline = self.started + minutes * 60 if minutes else None
        self.due_reviews = sum(1 for x in review_queue(hist) if x[0] <= dt.datetime.now())
        self._spawn(0)

    def remaining(self) -> float | None:
        return None if self.deadline is None else max(0.0, self.deadline - time.time())

    def expired(self) -> bool:
        return self.deadline is not None and time.time() >= self.deadline

    def _level(self, obj: str) -> str:
        return auto_difficulty(self.m, obj) if self.difficulty == "auto" else self.difficulty

    def _build(self, i: int) -> None:
        slot = self.slots[i]
        try:
            obj = self.objectives[i]
            with self.lock:
                topic = pick_topic(obj, self.mode, self.tstate)
                self.tstate[(obj, topic)]["n"] += 1
            q = generate_item(self.gen, obj, topic, self.kinds[i], self.avoid[obj], self._level(obj),
                              self.think)
            with self.lock:
                self.avoid[obj].append(q.get("concept", ""))
            if self.ver:
                q["verify"] = verify_item(self.ver, q)
            slot["q"] = q
        except ProviderError as e:
            slot["err"] = str(e)

    def _spawn(self, i: int) -> None:
        if i >= self.n or i in self.slots:
            return
        self.slots[i] = {}
        th = threading.Thread(target=self._build, args=(i,), daemon=True)
        self.threads[i] = th
        th.start()

    def next_item(self) -> dict | None:
        """Block until the next item is ready. None when the session is over."""
        if self.index + 1 >= self.n or self.expired():
            return None
        self.index += 1
        self.threads[self.index].join()
        slot = self.slots[self.index]
        if "err" in slot:
            raise ProviderError(slot["err"])
        self._spawn(self.index + 1)
        self.current, self.convo, self.last = slot["q"], [], None
        self.shown_at = time.time()
        return self.current

    def answer(self, response) -> dict:
        """response: canonical response or None (skip). Returns the grading result."""
        q = self.current
        secs = round(time.time() - self.shown_at, 1)
        late = self.expired()
        sc = 0.0 if response is None or late else score_item(q, response)
        if response is None or late:
            result = "skipped"
        elif disputed(q):
            result = "disputed"
        else:
            result = "correct" if sc >= 1.0 else "wrong"
        rec = {"ts": now_iso(), "mode": self.mode, "type": qtype(q), "objective": q["objective"],
               "topic": q.get("topic", ""), "concept": q.get("concept", ""),
               "difficulty": q.get("difficulty", ""), "result": result, "score": round(sc, 3),
               "response": response, "secs": secs, "question": q}
        self.stats[result] += 1
        if result != "skipped":
            self.stats["secs"] += secs
            self.stats["answered"] += 1
        if result == "correct":
            self.last = rec           # recorded after the rating arrives
        else:
            append_history(rec)
        return {"result": result, "score": sc, "late": late, "needs_rating": result == "correct",
                "your_answer": answer_letters(q, response) if response is not None else None,
                "correct_answer": answer_letters(q, q["answer"]), "explanation": explanation(q),
                "dispute": dispute_text(q), "secs": secs}

    def rate(self, rating: int) -> None:
        if not self.last:
            return
        rating = int(rating)
        if rating not in RATING_CREDIT:
            raise ValueError("rating 1-5")
        self.last["rating"] = rating
        self.stats["ratings"].append(rating)
        append_history(self.last)
        self.last = None

    def flush(self) -> None:
        """Record a correct answer that never got a rating (quit mid-way) as unrated."""
        if self.last:
            append_history(self.last)
            self.last = None

    def ask_tutor(self, message: str) -> str:
        return tutor(self.gen, self.current, self.convo, message, self.think)

    def summary(self) -> dict:
        return summarize(self.stats, self.n - self.index - 1 if self.expired() else 0)


class ReviewSession(QuizSession):
    """Same interface, items come from the spaced-review queue; no model needed."""

    def __init__(self, n: int, include_all: bool = False, gen=None, think: bool = True):
        hist = load_history()
        queue = review_queue(hist)
        due = queue if include_all else [x for x in queue if x[0] <= dt.datetime.now()]
        self.queue_total, self.due_total = len(queue), len(due)
        self.next_due = queue[0][0] if queue else None
        self.todo = due[:n]
        self.gen, self.ver, self.think, self.mode = gen, None, think, "review"
        self.n, self.index, self.current, self.last, self.convo = len(self.todo), -1, None, None, []
        self.deadline = None
        self.stats = {"correct": 0, "wrong": 0, "skipped": 0, "disputed": 0, "secs": 0.0,
                      "answered": 0, "ratings": []}
        self.started = time.time()

    def next_item(self) -> dict | None:
        if self.index + 1 >= self.n:
            return None
        self.index += 1
        _, q, streak = self.todo[self.index]
        self.current = reshuffle(q)
        self.current["review_step"] = streak + 1
        self.convo, self.last, self.shown_at = [], None, time.time()
        return self.current


def summarize(stats: dict, unanswered: int = 0) -> dict:
    graded_n = stats["correct"] + stats["wrong"]
    r = stats["ratings"]
    return {"correct": stats["correct"], "graded": graded_n,
            "pct": round(100 * stats["correct"] / graded_n) if graded_n else None,
            "skipped": stats["skipped"], "disputed": stats["disputed"], "unanswered": unanswered,
            "avg_secs": round(stats["secs"] / stats["answered"], 1) if stats["answered"] else None,
            "exam_pace_secs": round(PACK["exam"]["minutes"] * 60 / PACK["exam"]["questions"]),
            "low_understanding": sum(1 for x in r if x <= 3), "avg_rating":
            round(sum(r) / len(r), 1) if r else None}


# --------------------------------------------------------------------------
# Exam simulation: prepare a full exam in advance, take it later.
# --------------------------------------------------------------------------
def exams_dir() -> Path:
    return data_dir() / "exams"


def list_exams() -> list[dict]:
    out = []
    for f in sorted(exams_dir().glob("exam-*.json")):
        try:
            e = json.loads(f.read_text())
            out.append({"file": f.name, "created": e["created"], "items": len(e["items"]),
                        "target": e["target"], "complete": e["complete"], "taken": e.get("taken")})
        except (OSError, json.JSONDecodeError, KeyError):
            pass
    return out


def _save_exam(path: Path, e: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(e))
    os.chmod(tmp, 0o600)
    tmp.replace(path)


def prepare_exam(gen, ver, n: int | None = None, pbq: int | None = None, think: bool = True,
                 progress=print) -> Path:
    """Generate (and cross-check) a full exam. Resumes the newest incomplete one."""
    n = n or PACK["exam"]["questions"]
    pbq = PACK["exam"]["pbq"] if pbq is None else pbq
    incomplete = [x for x in list_exams() if not x["complete"]]
    if incomplete:
        path = exams_dir() / incomplete[-1]["file"]
        e = json.loads(path.read_text())
        progress(f"Resuming {path.name}: {len(e['items'])}/{e['target']} done")
    else:
        path = exams_dir() / f"exam-{dt.datetime.now():%Y%m%d-%H%M}.json"
        hist = load_history()
        objs = pick_objectives(n, "exam", None, None, hist)
        e = {"created": now_iso(), "pack": PACK["id"], "target": n, "complete": False,
             "plan": [{"objective": o, "type": k} for o, k in zip(objs, plan_types(n, pbq, True))],
             "items": []}
        _save_exam(path, e)
    tstate = topic_state(load_history())
    avoid = defaultdict(list)
    while len(e["items"]) < e["target"]:
        i = len(e["items"])
        spec = e["plan"][i]
        obj, kind = spec["objective"], spec["type"]
        q = None
        for attempt in range(3):
            topic = pick_topic(obj, "exam", tstate)
            tstate[(obj, topic)]["n"] += 1
            try:
                cand = generate_item(gen, obj, topic, kind, avoid[obj], "exam", think)
            except ProviderError as err:
                progress(f"  item {i + 1}: {err}")
                continue
            if ver:
                cand["verify"] = verify_item(ver, cand)
                if disputed(cand) and attempt < 2:
                    progress(f"  item {i + 1}: checker disagreed, regenerating")
                    continue
            q = cand
            break
        if q is None:
            raise ProviderError(f"could not produce item {i + 1}; rerun --prepare-exam to resume")
        avoid[obj].append(q.get("concept", ""))
        e["items"].append(q)
        _save_exam(path, e)
        progress(f"  {i + 1}/{e['target']} {TYPE_NAMES[kind]:<17} {obj}"
                 + ("  (disputed, kept)" if disputed(q) else ""))
    e["complete"] = True
    _save_exam(path, e)
    return path


class ExamSession:
    def __init__(self, file: str | None = None, minutes: float | None = None):
        ready = [x for x in list_exams() if x["complete"] and not x.get("taken")]
        if file is None:
            if not ready:
                raise PackError("No prepared exam available. Run --prepare-exam first "
                                "(it takes a while; overnight is fine).")
            file = ready[0]["file"]
        self.path = exams_dir() / file
        self.exam = json.loads(self.path.read_text())
        self.items = self.exam["items"]
        self.answers: dict[int, object] = {}
        self.flags: set[int] = set()
        self.minutes = minutes if minutes is not None else PACK["exam"]["minutes"]
        self.started = time.time()
        self.deadline = self.started + self.minutes * 60 if self.minutes else None
        self.report: dict | None = None

    def remaining(self) -> float | None:
        return None if self.deadline is None else max(0.0, self.deadline - time.time())

    def expired(self) -> bool:
        return self.deadline is not None and time.time() >= self.deadline

    def set_answer(self, i: int, response) -> None:
        if self.report or self.expired():
            raise ValueError("exam is over")
        if response is None:
            self.answers.pop(i, None)
        else:
            self.answers[i] = response

    def toggle_flag(self, i: int) -> bool:
        if i in self.flags:
            self.flags.discard(i)
            return False
        self.flags.add(i)
        return True

    def state(self) -> list[dict]:
        return [{"n": i + 1, "type": qtype(q), "answered": i in self.answers, "flagged": i in self.flags}
                for i, q in enumerate(self.items)]

    def submit(self) -> dict:
        if self.report:
            return self.report
        ex = PACK["exam"]
        per_dom = defaultdict(lambda: [0.0, 0])
        total = 0.0
        results = []
        per_item_secs = round((time.time() - self.started) / max(1, len(self.items)), 1)
        for i, q in enumerate(self.items):
            resp = self.answers.get(i)
            sc = score_item(q, resp) if resp is not None else 0.0
            d = dom_of(q["objective"])
            per_dom[d][0] += sc
            per_dom[d][1] += 1
            total += sc
            result = "skipped" if resp is None else ("correct" if sc >= 1 else "wrong")
            if disputed(q) and resp is not None:
                result = "disputed"
            append_history({"ts": now_iso(), "mode": "examsim", "type": qtype(q),
                            "objective": q["objective"], "topic": q.get("topic", ""),
                            "concept": q.get("concept", ""), "difficulty": "exam",
                            "result": "wrong" if result == "skipped" else result,
                            "score": round(sc, 3), "response": resp, "secs": per_item_secs, "question": q})
            results.append({"n": i + 1, "type": qtype(q), "objective": q["objective"],
                            "score": round(sc, 2), "your_answer": answer_letters(q, resp) if resp is not None else None,
                            "correct_answer": answer_letters(q, q["answer"]), "flagged": i in self.flags,
                            "question": render_text(q), "explanation": explanation(q),
                            "dispute": dispute_text(q)})
        pct = total / len(self.items) if self.items else 0.0
        lo, hi = ex["scale"]
        scaled = round(lo + (hi - lo) * pct)
        self.report = {
            "pct": round(100 * pct, 1), "scaled_estimate": scaled, "passing": ex["passing"],
            "pass_estimate": scaled >= ex["passing"],
            "minutes_used": round((time.time() - self.started) / 60, 1),
            "answered": len(self.answers), "total": len(self.items),
            "domains": [{"domain": d, "name": DOMAINS[d][0], "pct": round(100 * s / c, 1), "items": c}
                        for d, (s, c) in sorted(per_dom.items())],
            "results": results,
            "note": "Rough linear estimate. CompTIA's real scaling is not public; treat it as a trend line."}
        self.exam["taken"] = now_iso()
        self.exam["result"] = {k: self.report[k] for k in ("pct", "scaled_estimate", "answered", "minutes_used")}
        _save_exam(self.path, self.exam)
        return self.report


# --------------------------------------------------------------------------
# Stats (data only; front ends format it)
# --------------------------------------------------------------------------
def stats_data() -> dict:
    hist = load_history()
    m = mastery(hist)
    raw = defaultdict(lambda: [0, 0])
    ratings = defaultdict(list)
    for r in graded(hist):
        raw[r["objective"]][1] += 1
        if r["result"] == "correct":
            raw[r["objective"]][0] += 1
            if rating_of(r):
                ratings[r["objective"]].append(rating_of(r))
    domains = []
    weighted, wsum = 0.0, 0
    for d, (dname, dw) in DOMAINS.items():
        objs = []
        dc = dt_ = 0
        for o in (o for o in OBJECTIVES if dom_of(o) == d):
            c, t = raw.get(o, (0, 0))
            dc, dt_ = dc + c, dt_ + t
            rs, rn = m.get(o, (0.5, 0.0))
            rl = ratings.get(o, [])
            objs.append({"objective": o, "text": OBJECTIVES[o], "right": c, "total": t,
                         "acc": round(100 * c / t) if t else None,
                         "recent": round(100 * rs) if t else None,
                         "avg_rating": round(sum(rl) / len(rl), 1) if rl else None,
                         "level": auto_difficulty(m, o),
                         "flag": "untested" if t == 0 else ("weak" if rn >= 2 and rs < 0.75 else
                                 ("shaky" if rl and sum(rl) / len(rl) < 3.5 else ""))})
        domains.append({"domain": d, "name": dname, "weight": dw, "objectives": objs,
                        "acc": round(100 * dc / dt_) if dt_ else None, "total": dt_})
        if dt_:
            weighted += dw * dc / dt_
            wsum += dw
    ts_ = topic_state(hist)
    weak_topics = [{"objective": o, "topic": t} for miss, (o, t) in
                   sorted(((v["miss"], k) for k, v in ts_.items() if v["miss"] > 0.3), reverse=True)[:8]]
    queue = review_queue(hist)
    now = dt.datetime.now()
    covered = {(r["objective"], r.get("topic")) for r in graded(hist) if r.get("topic")}
    exams = [x for x in list_exams() if x.get("taken")]
    return {"pack": PACK["name"], "domains": domains,
            "weighted": round(100 * weighted / wsum) if wsum else None,
            "weak_topics": weak_topics, "due": sum(1 for x in queue if x[0] <= now), "queue": len(queue),
            "coverage": [len(covered), sum(len(v) for v in TOPICS.values())],
            "disputed": sum(1 for r in hist if r.get("result") == "disputed"),
            "exams": [{"file": x["file"], "taken": x["taken"]} for x in exams]}


# --------------------------------------------------------------------------
# Settings (per pack): daily study minutes, exam date
# --------------------------------------------------------------------------
DEFAULT_SETTINGS = {"daily_minutes": 60, "exam_date": None}


def _write_private(path: Path, text: str) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text)
    os.chmod(tmp, 0o600)
    tmp.replace(path)


def load_settings() -> dict:
    try:
        s = json.loads((data_dir() / "settings.json").read_text())
    except (OSError, json.JSONDecodeError):
        s = {}
    return {**DEFAULT_SETTINGS, **{k: v for k, v in s.items() if k in DEFAULT_SETTINGS}}


def save_settings(**kw) -> dict:
    s = load_settings()
    if "daily_minutes" in kw and kw["daily_minutes"] is not None:
        m = int(kw["daily_minutes"])
        if not 5 <= m <= 600:
            raise ValueError("daily minutes must be 5-600")
        s["daily_minutes"] = m
    if "exam_date" in kw:
        d = kw["exam_date"]
        if d in (None, "", "none"):
            s["exam_date"] = None
        else:
            s["exam_date"] = dt.date.fromisoformat(str(d)).isoformat()
    _write_private(data_dir() / "settings.json", json.dumps(s))
    return s


# --------------------------------------------------------------------------
# Readiness: a score that moves with every session, and an honest time-to-ready range
# --------------------------------------------------------------------------
READY_TARGET = 0.85        # per domain, matches the "85% in every domain" rule
READY_MIN_ITEMS = 20       # graded items per domain before a domain can count as ready
UNTESTED_VALUE = 0.4       # objectives never tested count as weak, not as average
PRIOR_RATE = (1.5, 4.0)    # assumed readiness points per study hour until there is data


def practice_minutes(hist: list[dict]) -> float:
    return sum(float(r.get("secs") or 0) for r in hist) / 60


def readiness(hist: list[dict] | None = None) -> dict:
    hist = load_history() if hist is None else hist
    m = mastery(hist)
    raw = defaultdict(int)
    for r in graded(hist):
        raw[dom_of(r["objective"])] += 1
    doms, tot, wsum = [], 0.0, 0.0
    for d, (name, w) in DOMAINS.items():
        objs = [o for o in OBJECTIVES if dom_of(o) == d]
        vals, untested = [], 0
        for o in objs:
            rs, rn = m.get(o, (0.5, 0.0))
            if rn < 0.5:
                untested += 1
                vals.append(UNTESTED_VALUE)
            else:
                vals.append(rs)
        score = sum(vals) / len(vals)
        n = raw.get(d, 0)
        doms.append({"domain": d, "name": name, "weight": w, "score": round(100 * score, 1),
                     "items": n, "untested_objectives": untested,
                     "ready": score >= READY_TARGET and n >= READY_MIN_ITEMS,
                     "confidence": "low" if n < 10 else ("medium" if n < READY_MIN_ITEMS else "high")})
        tot += w * score
        wsum += w
    overall = tot / wsum if wsum else 0.0
    weakest = min(doms, key=lambda x: x["score"]) if doms else None
    capped = False
    if weakest and weakest["score"] < 70 and overall * 100 > weakest["score"] + 10:
        overall, capped = (weakest["score"] + 10) / 100, True
    lo, hi = PACK["exam"]["scale"]
    baseline = any(r.get("mode") == "examsim" for r in hist)
    return {"score": round(100 * overall, 1), "target": 100 * READY_TARGET, "domains": doms,
            "weakest": weakest["domain"] if weakest else None, "capped": capped,
            "scaled_estimate": round(lo + (hi - lo) * overall), "passing": PACK["exam"]["passing"],
            "baseline_taken": baseline, "graded": sum(raw.values()),
            "practice_minutes": round(practice_minutes(hist)),
            "ready": baseline and all(x["ready"] for x in doms)}


def _snap_path() -> Path:
    return data_dir() / "readiness.jsonl"


def load_snapshots() -> list[dict]:
    p = _snap_path()
    if not p.exists():
        return []
    out = []
    for line in p.read_text().splitlines():
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            pass
    return out


def snapshot_readiness() -> tuple[float | None, dict]:
    """Record the current readiness (call after each session). Returns (previous score, report)."""
    snaps = load_snapshots()
    prev = snaps[-1]["score"] if snaps else None
    rep = readiness_report()
    cur = {"ts": now_iso(), "score": rep["score"], "minutes": rep["practice_minutes"]}
    if not snaps or snaps[-1]["score"] != cur["score"] or snaps[-1]["minutes"] != cur["minutes"]:
        p = _snap_path()
        new = not p.exists()
        with p.open("a") as f:
            f.write(json.dumps(cur) + "\n")
        if new:
            os.chmod(p, 0o600)
    return prev, rep


def estimate(r: dict, snaps: list[dict], settings: dict) -> dict:
    gap = max(0.0, r["target"] - r["score"])
    lagging = [d for d in r["domains"] if not d["ready"]]
    daily = settings["daily_minutes"]
    out = {"gap": round(gap, 1), "daily_minutes": daily, "days_low": None, "days_high": None}
    if r["ready"]:
        out.update(basis="done", confidence="high",
                   note="Every domain is at 85%+ with 20+ items. Confirm with a human-written timed practice exam.")
        return out
    if gap == 0:
        gap = 3.0   # overall is high but some domain lags or lacks items
    now = dt.datetime.now()
    recent = [s for s in snaps if (now - parse_ts(s)).days <= 21]
    rate = None
    if len(recent) >= 4:
        span_days = (parse_ts(recent[-1]) - parse_ts(recent[0])).total_seconds() / 86400
        span_min = recent[-1]["minutes"] - recent[0]["minutes"]
        if span_days >= 3 and span_min >= 60:
            xs = [s["minutes"] for s in recent]
            ys = [s["score"] for s in recent]
            mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
            den = sum((x - mx) ** 2 for x in xs)
            slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / den * 60 if den else 0.0
            if slope <= 0.3:
                out.update(basis="measured", confidence="medium",
                           note=f"No measurable improvement over the last {len(recent)} sessions. More of "
                                "the same won't fix it: work the study guide's misses and labs, then review.")
                return out
            rate = (slope * 0.65, slope * 1.4)
            out.update(basis="measured", confidence="high" if span_days >= 7 else "medium",
                       rate=round(slope, 2))
    if rate is None:
        rate = PRIOR_RATE
        out.update(basis="assumed", confidence="low",
                   note="Assumes 1.5-4 readiness points per study hour until about a week of sessions "
                        "gives a measured rate.")
    hours_lo, hours_hi = gap / rate[1], gap / rate[0]
    out["days_low"] = max(1, -(-int(hours_lo * 60) // daily))
    out["days_high"] = max(out["days_low"], -(-int(hours_hi * 60) // daily))
    if lagging:
        out["lagging"] = [d["domain"] for d in lagging]
    return out


# --------------------------------------------------------------------------
# Outside practice exams (MeasureUp and similar), logged by hand. Shown next to
# readiness as a second opinion; they don't change the readiness math.
# --------------------------------------------------------------------------
def _practice_path() -> Path:
    return data_dir() / "practice-exams.jsonl"


def log_practice_exam(source: str, percent, questions: int | None = None, date: str | None = None) -> dict:
    source = str(source).strip()
    if not 1 <= len(source) <= 40:
        raise ValueError("source must be 1-40 characters, e.g. MeasureUp")
    pct = float(percent)
    if not 0 <= pct <= 100:
        raise ValueError("score must be a percentage from 0 to 100")
    if questions is not None and not 1 <= int(questions) <= 500:
        raise ValueError("questions must be 1-500")
    day = dt.date.fromisoformat(date).isoformat() if date else dt.date.today().isoformat()
    rec = {"ts": now_iso(), "date": day, "source": source, "percent": round(pct, 1),
           "questions": int(questions) if questions is not None else None}
    p = _practice_path()
    old = p.read_text() if p.exists() else ""
    _write_private(p, old + json.dumps(rec) + "\n")
    return rec


def load_practice_exams() -> list[dict]:
    p = _practice_path()
    out = []
    if p.exists():
        for line in p.read_text().splitlines():
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return out


def readiness_report() -> dict:
    hist = load_history()
    r = readiness(hist)
    settings = load_settings()
    r["estimate"] = estimate(r, load_snapshots(), settings)
    r["settings"] = settings
    r["practice_exams"] = load_practice_exams()[-10:]
    if settings["exam_date"]:
        left = (dt.date.fromisoformat(settings["exam_date"]) - dt.date.today()).days
        r["exam_days_left"] = left
        e = r["estimate"]
        if r["ready"]:
            r["exam_verdict"] = "ready"
        elif e["days_high"] is not None and e["days_high"] <= left:
            r["exam_verdict"] = "on track"
        elif e["days_low"] is not None and e["days_low"] <= left:
            r["exam_verdict"] = "tight"
        else:
            r["exam_verdict"] = "unlikely by this date; plan to move it"
    if not r["baseline_taken"]:
        r["next_step"] = "Take a full baseline exam first (--prepare-exam, then --exam-sim)."
    elif not r["ready"]:
        w = next(d for d in r["domains"] if d["domain"] == r["weakest"])
        r["next_step"] = f"Work the study guide for domain {w['domain']} ({w['name']}), then quiz it."
    else:
        r["next_step"] = "Take a human-written timed practice exam to confirm."
    return r


# --------------------------------------------------------------------------
# Adaptive study guide: only what you don't know yet, rebuilt from your results
# --------------------------------------------------------------------------
GUIDE_LOOKBACK_DAYS = 45


def _notes_path() -> Path:
    return data_dir() / "notes.json"


def load_notes() -> dict:
    try:
        return json.loads(_notes_path().read_text())
    except (OSError, json.JSONDecodeError):
        return {}


def misses_by_objective(hist: list[dict]) -> dict:
    """Latest state of each item answered wrong or with low understanding (1-3), unless fixed since."""
    cutoff = dt.datetime.now() - dt.timedelta(days=GUIDE_LOOKBACK_DAYS)
    latest = {}
    for r in hist:
        if r.get("result") not in ("correct", "wrong") or "question" not in r or parse_ts(r) < cutoff:
            continue
        latest[item_key(r["question"])] = r
    out = defaultdict(list)
    for r in latest.values():
        rt = rating_of(r)
        if r["result"] == "correct" and (rt is None or rt >= 4):
            continue
        q = r["question"]
        resp = r.get("response")
        try:
            item = {
                "date": r["ts"][:10], "type": qtype(q), "topic": r.get("topic", ""),
                "concept": r.get("concept", ""), "question": render_text(q),
                "your_answer": answer_letters(q, resp) if resp is not None else None,
                "correct_answer": answer_letters(q, q["answer"]),
                "status": "wrong" if r["result"] == "wrong" else f"right but rated {rt}/5",
                "explanation": explanation(q)}
        except (KeyError, TypeError, IndexError, ValueError):
            continue          # skip a malformed (e.g. hand-edited or imported) history line
        out[r.get("objective", "")].append(item)
    for v in out.values():
        v.sort(key=lambda x: x["date"], reverse=True)
    return out


def study_guide(hist: list[dict] | None = None) -> dict:
    hist = load_history() if hist is None else hist
    m = mastery(hist)
    ts = topic_state(hist)
    misses = misses_by_objective(hist)
    notes = load_notes()
    per_dom = defaultdict(int)
    for o in OBJECTIVES:
        per_dom[dom_of(o)] += 1
    raw = defaultdict(int)
    for r in graded(hist):
        raw[r["objective"]] += 1
    items, mastered = [], []
    labs_done = lab_list(hist)
    for o, text in OBJECTIVES.items():
        rs, rn = m.get(o, (0.5, 0.0))
        tested = rn >= 0.5
        weakness = (1 - rs) if tested else 0.6
        if tested and raw[o] >= 3 and rs >= READY_TARGET and not misses.get(o):
            mastered.append({"objective": o, "text": text, "recent": round(100 * rs)})
            continue
        topics = TOPICS.get(o, [])
        weak_topics = [t for t in sorted(topics, key=lambda t: -ts[(o, t)]["miss"]) if ts[(o, t)]["miss"] > 0.3]
        unseen = [t for t in topics if ts[(o, t)]["n"] == 0]
        status = "untested" if not tested else ("weak" if rs < 0.7 else "almost")
        items.append({
            "objective": o, "text": text, "domain": dom_of(o), "domain_name": DOMAINS[dom_of(o)][0],
            "status": status, "recent": round(100 * rs) if tested else None, "answered": raw[o],
            "priority": round(100 * DOMAINS[dom_of(o)][1] / per_dom[dom_of(o)] * weakness, 1),
            "weak_topics": weak_topics[:6], "unseen_topics": len(unseen), "total_topics": len(topics),
            "misses": misses.get(o, [])[:8],
            "read": [f"{x['name']}: {x['pointer'].format(objective=o)}" for x in PACK.get("resources", [])],
            "related": PACK.get("related", {}).get(o),
            "lab": PACK.get("labs", {}).get(o), "notes": notes.get(o),
            "terminal_labs": [x for x in labs_done if x["objective"] == o]})
    items.sort(key=lambda x: -x["priority"])
    return {"pack": PACK["name"], "generated": now_iso(), "objectives": items, "mastered": mastered}


def write_notes(gen, ver, objective: str, think: bool = True) -> dict:
    """Short model-written notes for one weak objective, cross-checked by the checker model."""
    if objective not in OBJECTIVES:
        raise PackError(f"Unknown objective {objective}")
    hist = load_history()
    ts = topic_state(hist)
    topics = TOPICS.get(objective, [])
    weak = [t for t in sorted(topics, key=lambda t: -ts[(objective, t)]["miss"]) if ts[(objective, t)]["miss"] > 0.3][:5]
    focus = weak or topics[:6]
    missed = [x["concept"] or x["topic"] for x in misses_by_objective(hist).get(objective, [])][:8]
    system = (f"You write short, accurate study notes for the {PACK['name']} exam. Use official exam "
              "terminology. No fluff. Reply with ONLY a JSON object: {\"summary\": \"2-3 sentences\", "
              "\"key_points\": [\"...\"], \"confusions\": [\"X vs Y: the difference\"], "
              "\"exam_tip\": \"one sentence\"}. At most 6 key points and 4 confusions, each under 30 words.")
    user = (f"Objective {objective}: {OBJECTIVES[objective]}\nFocus topics (the learner is weak here): "
            f"{'; '.join(focus)}\nConcepts the learner recently missed: {'; '.join(missed) or 'none yet'}\n"
            "Write the notes.")
    last = None
    for _ in range(3):
        try:
            n = extract_json(gen.chat([{"role": "system", "content": system},
                                       {"role": "user", "content": user}], temperature=0.4, think=think))
            note = {"summary": str(n["summary"]), "key_points": [str(x) for x in n.get("key_points", [])][:6],
                    "confusions": [str(x) for x in n.get("confusions", [])][:4],
                    "exam_tip": str(n.get("exam_tip", ""))}
            break
        except (ValueError, KeyError, TypeError, json.JSONDecodeError) as e:
            last = e
    else:
        raise ProviderError(f"{gen.name} did not return usable notes ({last})")
    check = {"checker": None, "accurate": None, "issues": []}
    if ver:
        body = json.dumps(note, indent=1)
        try:
            v = extract_json(ver.chat([
                {"role": "system", "content": f"You fact-check {PACK['name']} study notes. Reply with ONLY "
                 "JSON: {\"accurate\": true|false, \"issues\": [\"specific error and the correction\"]}. "
                 "Flag only real factual errors or misleading statements, not style."},
                {"role": "user", "content": f"Objective {objective}: {OBJECTIVES[objective]}\nNotes:\n{body}"}],
                temperature=0.1, max_tokens=2048, think=False))
            check = {"checker": ver.name, "accurate": bool(v.get("accurate")),
                     "issues": [str(x) for x in v.get("issues", [])][:6]}
        except (ValueError, KeyError, TypeError, json.JSONDecodeError):
            check = {"checker": ver.name, "accurate": None, "issues": ["checker reply unreadable"]}
        except ProviderError as e:
            check = {"checker": ver.name, "accurate": None, "issues": [str(e)]}
    rec = {**note, "topics": focus, "writer": gen.name, "check": check, "ts": now_iso()}
    allnotes = load_notes()
    allnotes[objective] = rec
    _write_private(_notes_path(), json.dumps(allnotes))
    return rec


def guide_markdown(g: dict, r: dict | None = None) -> str:
    """The study guide as Markdown (for --guide-out)."""
    L = [f"# Study guide: {g['pack']}", "", f"Generated {g['generated'][:16].replace('T', ' ')} from your quiz "
         "history. Only what you haven't mastered; highest exam impact first.", ""]
    if r:
        e = r["estimate"]
        L += [f"**Readiness {r['score']}%** (target {r['target']:.0f}% in every domain; "
              f"rough scaled estimate {r['scaled_estimate']}, pass {r['passing']}).", ""]
        if e.get("days_low"):
            L += [f"Estimated {e['days_low']}-{e['days_high']} days at {e['daily_minutes']} min/day "
                  f"({e['basis']}, {e['confidence']} confidence).", ""]
        L += [f"Next step: {r['next_step']}", ""]
    for o in g["objectives"]:
        L += [f"## {o['objective']} {o['text']}", "",
              f"Status: {o['status']}" + (f", recent {o['recent']}%" if o["recent"] is not None else "")
              + f", {o['answered']} answered, {o['unseen_topics']}/{o['total_topics']} topics not seen yet.", ""]
        if o["weak_topics"]:
            L += ["Weak topics: " + "; ".join(o["weak_topics"]), ""]
        if o.get("related"):
            L += ["Related exam objective: " + o["related"], ""]
        if o["read"]:
            L += ["Read: " + " | ".join(o["read"]), ""]
        if o["lab"]:
            L += ["Host lab (your own machine): " + o["lab"], ""]
        n = o.get("notes")
        if n:
            ok = n["check"]["accurate"]
            L += [f"Notes (model-written by {n['writer']}; checker: "
                  + ("agrees" if ok else "FLAGGED: " + "; ".join(n["check"]["issues"]) if ok is False else "not checked")
                  + ")", "", n["summary"], ""] + [f"- {x}" for x in n["key_points"]] + [""]
            if n["confusions"]:
                L += ["Don't confuse:"] + [f"- {x}" for x in n["confusions"]] + [""]
        for x in o["misses"]:
            L += [f"**Missed ({x['status']}, {x['date']}):**", "", "```", x["question"], "```",
                  f"You: {x['your_answer'] or 'none'}  Key: {x['correct_answer']}", ""]
            L += [f"    {line}" for line in x["explanation"]] + [""]
    if g["mastered"]:
        L += ["## Mastered (skipped)", ""] + [f"- {m['objective']} {m['text']} ({m['recent']}%)" for m in g["mastered"]]
    return "\n".join(L) + "\n"


# --------------------------------------------------------------------------
# Terminal labs (hands-on, auto-checked; the sandbox lives in cq_lab.py)
# --------------------------------------------------------------------------
def terminal_labs() -> list[dict]:
    return PACK.get("terminal_labs", [])


def find_lab(lab_id: str) -> dict:
    for lab in terminal_labs():
        if lab["id"] == lab_id:
            return lab
    raise PackError(f"No terminal lab '{lab_id}' in {PACK['name']}. Try --labs.")


def lab_list(hist: list[dict] | None = None) -> list[dict]:
    hist = load_history() if hist is None else hist
    done = defaultdict(list)
    for r in hist:
        if r.get("mode") == "lab" and r.get("result") == "correct":
            done[r.get("lab")].append(r["ts"][:10])
    return [{"id": x["id"], "title": x["title"], "objective": x["objective"], "minutes": x.get("minutes"),
             "editors": x.get("editors", []),
             "tasks": len(x["tasks"]), "done": len(done[x["id"]]), "last": max(done[x["id"]], default=None)}
            for x in terminal_labs()]


def record_lab(lab: dict, hints: int, secs: float) -> dict:
    """A finished lab counts as one graded item: full credit without hints, 0.75 with."""
    rec = {"ts": now_iso(), "mode": "lab", "lab": lab["id"], "objective": lab["objective"],
           "result": "correct", "rating": 4 if hints == 0 else 3, "hints": hints, "secs": round(secs)}
    append_history(rec)
    return rec


# --------------------------------------------------------------------------
# History merge (e.g. bring a laptop's history to the desktop)
# --------------------------------------------------------------------------
def import_history(src: Path) -> dict:
    """Merge another machine's history.jsonl into this pack's history. Exact duplicates are
    dropped, order is by timestamp, and the old file is kept as a .bak copy."""
    incoming = []
    for line in Path(src).expanduser().read_text().splitlines():
        try:
            r = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(r, dict) and r.get("ts") and r.get("objective") in OBJECTIVES:
            incoming.append(r)
    mine = load_history()
    seen = {json.dumps(r, sort_keys=True) for r in mine}
    new = [r for r in incoming if json.dumps(r, sort_keys=True) not in seen]
    if not new:
        return {"read": len(incoming), "added": 0, "backup": None}
    backup = None
    if HISTORY.exists():
        backup = HISTORY.with_name(f"history.jsonl.bak-{dt.datetime.now():%Y%m%d-%H%M%S}")
        _write_private(backup, HISTORY.read_text())
    merged = sorted(mine + new, key=lambda r: parse_ts(r))
    _write_private(HISTORY, "".join(json.dumps(r) + "\n" for r in merged))
    return {"read": len(incoming), "added": len(new), "backup": str(backup) if backup else None}

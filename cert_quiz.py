#!/usr/bin/env python3
"""
cert_quiz.py - private certification-exam quiz partner on local LLMs (terminal + browser).

One model writes items (multiple choice and performance-based) from an exam pack; a second
model answers each one independently and flags disagreements. The quiz adapts to your recent
results and 1-5 understanding ratings, schedules weak items for spaced review, can run a timed
exam simulation, and keeps per-pack history on your machine. Nothing leaves your network.

Endpoints are OpenAI-compatible (e.g. llama.cpp llama-server), configured by env vars:

    JSAI_<NAME>_URL           e.g. http://<host>:8080   (with or without /v1)
    JSAI_<NAME>_API_KEY       API key (never pass keys as CLI args)
    JSAI_<NAME>_API_KEY_FILE  optional: read the key from a file instead
    JSAI_<NAME>_MODEL         optional model id/alias

Standard library only. Python 3.10+.

Typical use:
    cert_quiz.py                        # 10 adaptive questions in the terminal
    cert_quiz.py --web                  # same engine in your browser (127.0.0.1 only)
    cert_quiz.py -n 20 --pbq 3          # 3 performance-based items + 17 multiple choice
    cert_quiz.py --timer 20             # 20-minute countdown on the session
    cert_quiz.py --review 20            # spaced review of weak items due today
    cert_quiz.py --prepare-exam         # build a full exam in advance (slow; run overnight)
    cert_quiz.py --exam-sim             # take it: timed, flag/review, score report at the end
    cert_quiz.py --stats                # mastery, ratings, weak topics, review queue
    cert_quiz.py --readiness            # readiness score + time-to-ready range
    cert_quiz.py --guide                # adaptive study guide: only what you don't know yet
    cert_quiz.py --labs                 # hands-on terminal labs in this pack
    cert_quiz.py --lab lx-perms         # do one in a throwaway container (needs podman)
    cert_quiz.py --pack linux-fundamentals   # switch exam pack
"""
from __future__ import annotations

import argparse
import os
import sys
import textwrap
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cq_core as core  # noqa: E402

WRAP = 88


def wrap(text: str, indent: str = "") -> str:
    return "\n".join(textwrap.fill(line, WRAP, initial_indent=indent, subsequent_indent=indent + "   ")
                     if line else "" for line in str(text).split("\n"))


def ask(prompt: str) -> str:
    try:
        return input(prompt).strip()
    except EOFError:
        return "q"


def clock(secs: float | None) -> str:
    if secs is None:
        return ""
    m, s = divmod(int(secs), 60)
    return f"  [time left {m}:{s:02d}]"


def show_item(num: int, total: int, q: dict, remaining: float | None = None, extra: str = "") -> None:
    print("\n" + "=" * WRAP)
    dom = core.dom_of(q["objective"])
    lvl = f" | {q['difficulty']}" if q.get("difficulty") else ""
    kind = core.TYPE_NAMES[core.qtype(q)]
    print(f"Q{num}/{total}  {kind}  [{q['objective']} | Domain {dom}: {core.DOMAINS[dom][0]}{lvl}]"
          f"{extra}{clock(remaining)}")
    print("-" * WRAP)
    print(wrap(core.render_text(q)))
    print(f"\n({core.instructions(q)})")


def get_answer(q: dict, extra_cmds: str = "s = skip, q = quit"):
    """Returns canonical response, None for skip, or 'QUIT'."""
    while True:
        a = ask("\nYour answer: ")
        low = a.lower()
        if low in ("q", "quit"):
            return "QUIT"
        if low in ("s", "skip"):
            return None
        try:
            return core.parse_response(q, a)
        except ValueError as e:
            print(f"Need {e}. {core.instructions(q)}. {extra_cmds}.")


def ask_rating() -> int:
    print("How well do you understand this one?  "
          + "  ".join(f"{k}={v}" for k, v in core.RATING_LABELS.items()))
    while True:
        a = ask("Rating 1-5: ")
        if a in ("1", "2", "3", "4", "5"):
            return int(a)
        print("Type a number 1-5.")


def show_result(res: dict) -> None:
    print()
    if res["late"]:
        print("Time was up before you answered: not scored.")
    elif res["result"] == "skipped":
        print(f"Skipped. Answer: {res['correct_answer']}")
    elif res["score"] >= 1:
        print(f"CORRECT ({res['correct_answer']})")
    elif res["score"] > 0:
        print(f"PARTIAL {res['score'] * 100:.0f}%. You: {res['your_answer']}  Key: {res['correct_answer']}")
    else:
        print(f"WRONG. You: {res['your_answer']}  Key: {res['correct_answer']}")
    for line in res["explanation"]:
        print(wrap(line, "  "))
    if res["dispute"]:
        print("!" * WRAP)
        print(wrap(res["dispute"]))
        print("!" * WRAP)


def print_summary(s: dict) -> None:
    print("\n" + "=" * WRAP)
    pct = f"{s['pct']}%" if s["pct"] is not None else "n/a"
    print(f"Session: {s['correct']}/{s['graded']} fully correct ({pct}), {s['skipped']} skipped, "
          f"{s['disputed']} disputed (not scored).")
    if s["unanswered"]:
        print(f"Time ran out with {s['unanswered']} question(s) not reached.")
    if s["avg_secs"] is not None:
        verdict = "on pace" if s["avg_secs"] <= s["exam_pace_secs"] else "slower than exam pace"
        print(f"Pace: {s['avg_secs']}s per item vs about {s['exam_pace_secs']}s on the real exam ({verdict}).")
    if s["avg_rating"] is not None:
        print(f"Understanding: average {s['avg_rating']}/5; {s['low_understanding']} correct answer(s) "
              "rated 3 or lower are queued for review.")
    print(f"History: {core.HISTORY}   Run --stats for the breakdown.")


DONE_WORDS = {"", "q", "n", "no", "next", "done", "skip", "ok", "okay", "k", "thanks", "thank you", "ty",
              "got it", "makes sense", "that makes sense", "understood", "cool", "next question", "continue",
              "nope", "nothing", "all good", "good"}


def is_done(msg: str) -> bool:
    """True when the reply means 'move on' rather than a real follow-up question."""
    m = msg.strip().lower().rstrip(".!")
    return m in DONE_WORDS or (len(m.split()) <= 3 and "?" not in m and
                               any(m.startswith(w) for w in ("ok", "got it", "makes sense", "thanks", "cool")))


def run_session(sess: core.QuizSession, title: str) -> None:
    print(title)
    if getattr(sess, "due_reviews", 0):
        print(f"Note: {sess.due_reviews} item(s) are due for review. Run --review first next time.")
    print("After a correct answer you rate your understanding 1-5. After the explanation, type a "
          "follow-up question or press Enter to continue.")
    while True:
        if sess.n and sess.index < 0 and sess.gen:
            print("Generating the first item...")
        try:
            q = sess.next_item()
        except core.ProviderError as e:
            print(f"\nERROR: {e}")
            break
        if q is None:
            break
        extra = f"  (review step {q['review_step']} of {len(core.REVIEW_STEPS)})" if q.get("review_step") else ""
        show_item(sess.index + 1, sess.n, q, sess.remaining(), extra)
        resp = get_answer(q)
        if resp == "QUIT":
            break
        res = sess.answer(resp)
        show_result(res)
        if res["needs_rating"]:
            sess.rate(ask_rating())
        if sess.gen:
            first = True
            while True:
                if first:
                    print("  Ask the tutor a follow-up, or press Enter for the next item.")
                    first = False
                msg = ask("  ask (Enter = next)> ")
                if is_done(msg):
                    break
                try:
                    print(wrap(sess.ask_tutor(msg), "  "))
                except core.ProviderError as e:
                    print(f"  [{e}]")
                    break
        if sess.expired():
            print("\nTime is up.")
            break
    sess.flush()
    print_summary(sess.summary())
    readiness_line()


def run_exam(es: core.ExamSession) -> None:
    n = len(es.items)
    print(f"Exam simulation: {n} items, {es.minutes:g} minutes. PBQs come first. No feedback until you submit.")
    print("Type answer letters, or a command: Enter or 'next' | 'back' | 'go 12' | 'flag' | 'clear' |"
          " 'list' | 'submit'. (Commands are words so they never clash with answer letters.)")
    print("PBQs earn partial credit like the real exam: use - for a part you want to leave blank, e.g. B,-,A.")
    i = 0
    while True:
        if es.expired():
            print("\nTime is up. Submitting.")
            break
        q = es.items[i]
        mark = []
        if i in es.answers:
            mark.append(f"your answer {core.answer_letters(q, es.answers[i])}")
        if i in es.flags:
            mark.append("FLAGGED")
        show_item(i + 1, n, q, es.remaining(), ("  (" + ", ".join(mark) + ")") if mark else "")
        a = ask("\n> ").strip()
        low = a.lower()
        if low == "submit":
            left = n - len(es.answers)
            if ask(f"Submit with {left} unanswered and {len(es.flags)} flagged? type yes: ").lower() == "yes":
                break
            continue
        if low in ("next", ""):
            i = min(i + 1, n - 1)
        elif low in ("back", "prev"):
            i = max(i - 1, 0)
        elif low.startswith("go"):
            try:
                i = min(max(int(low[2:].strip()) - 1, 0), n - 1)
            except ValueError:
                print("Use: go 12")
        elif low == "flag":
            print("Flagged." if es.toggle_flag(i) else "Flag removed.")
        elif low == "clear":
            es.set_answer(i, None)
        elif low == "list":
            rows = es.state()
            for k in range(0, n, 10):
                print("  " + "  ".join(f"{r['n']:>3}{'*' if r['answered'] else '.'}{'F' if r['flagged'] else ' '}"
                                        for r in rows[k:k + 10]))
            print("  * answered  . unanswered  F flagged" + clock(es.remaining()))
        else:
            try:
                es.set_answer(i, core.parse_response(q, a, partial=True))
                i = min(i + 1, n - 1)
            except ValueError as e:
                print(f"Need {e}, or a command.")
    rep = es.submit()
    print("\n" + "=" * WRAP)
    print(f"Score {rep['pct']}%  ->  estimated {rep['scaled_estimate']} on the {rep['passing']} pass mark: "
          f"{'PASS' if rep['pass_estimate'] else 'FAIL'} (estimate)")
    print(wrap(rep["note"]))
    print(f"Answered {rep['answered']}/{rep['total']} in {rep['minutes_used']} min")
    for d in rep["domains"]:
        print(f"  Domain {d['domain']}: {d['name']:<45} {d['pct']:>5}%  ({d['items']} items)")
    readiness_line()
    if ask("\nWalk through the items you missed or flagged? (y/n) ").lower().startswith("y"):
        for r in rep["results"]:
            if r["score"] >= 1 and not r["flagged"]:
                continue
            print("\n" + "-" * WRAP)
            print(f"Item {r['n']} [{r['objective']}] score {r['score'] * 100:.0f}%  You: {r['your_answer']}  "
                  f"Key: {r['correct_answer']}{'  FLAGGED' if r['flagged'] else ''}")
            print(wrap(r["question"]))
            for line in r["explanation"]:
                print(wrap(line, "  "))
            if r["dispute"]:
                print(wrap(r["dispute"]))
            if ask("Enter = next, q = stop: ").lower() == "q":
                break
    print("Missed and unanswered items are now in your review queue.")


def print_stats() -> None:
    s = core.stats_data()
    if not any(d["total"] for d in s["domains"]):
        print("No graded answers yet.")
        return
    print("Acc = all-time fully correct. Recent = recency-weighted mastery (7-day half-life, adjusted")
    print("by your 1-5 ratings and partial PBQ credit). Rate = average understanding when correct.")
    print(f"{'Obj':<5}{'Right':>6}{'Total':>6}{'Acc':>6}{'Recent':>8}{'Rate':>6}{'Level':>7}  Objective")
    for d in s["domains"]:
        print(f"\nDomain {d['domain']}: {d['name']} ({d['weight']}% of exam)")
        for o in d["objectives"]:
            fmt = lambda v, suf="%": f"{v}{suf}" if v is not None else "-"  # noqa: E731
            flag = f"  <- {o['flag']}" if o["flag"] else ""
            print(f"{o['objective']:<5}{o['right']:>6}{o['total']:>6}{fmt(o['acc']):>6}{fmt(o['recent']):>8}"
                  f"{fmt(o['avg_rating'], ''):>6}{o['level']:>7}  {o['text'][:40]}{flag}")
        if d["total"]:
            print(f"      domain accuracy {d['acc']}% over {d['total']} items")
    if s["weighted"] is not None:
        print(f"\nExam-weighted accuracy (tested domains only): {s['weighted']}%")
        print("Target: 85%+ in ALL domains with 20+ items each, plus a human-written timed practice exam.")
    if s["weak_topics"]:
        print("\nWeakest topics right now (adaptive mode targets these):")
        for t in s["weak_topics"]:
            print(f"  {t['objective']}  {t['topic']}")
    print(f"\nReview queue: {s['due']} due now, {s['queue']} total")
    print(f"Syllabus coverage: {s['coverage'][0]}/{s['coverage'][1]} topics seen")
    print(f"Disputed items excluded: {s['disputed']}")
    if s["exams"]:
        print("Exam simulations taken: " + ", ".join(x["taken"][:16] for x in s["exams"]))


def bar(pct: float, width: int = 20) -> str:
    n = max(0, min(width, round(width * pct / 100)))
    return "#" * n + "." * (width - n)


def print_readiness(r: dict) -> None:
    e = r["estimate"]
    print(f"Readiness: {r['score']}%  (target {r['target']:.0f}% in every domain)   "
          f"rough scaled estimate {r['scaled_estimate']} (pass {r['passing']})")
    if r["capped"]:
        print("  Capped by your weakest domain: one weak domain can sink the real exam.")
    print()
    for d in r["domains"]:
        mark = "READY" if d["ready"] else ("<- weakest" if d["domain"] == r["weakest"] else "")
        print(f"  {d['domain']}. {d['name'][:44]:<44} {bar(d['score'])} {d['score']:5.1f}%  "
              f"{d['items']:>3} items ({d['confidence']})  {mark}")
    print()
    if e.get("days_low"):
        print(f"Estimated time to ready: {e['days_low']}-{e['days_high']} days at {e['daily_minutes']} min/day "
              f"({e['basis']} rate, {e['confidence']} confidence).")
    if e.get("note"):
        print(wrap(e["note"]))
    if "exam_days_left" in r:
        print(f"Exam {r['settings']['exam_date']} is {r['exam_days_left']} day(s) away: {r['exam_verdict']}.")
    print(f"Practice so far: {r['graded']} graded items, about {r['practice_minutes']} minutes.")
    for x in r.get("practice_exams", [])[-5:]:
        print(f"Outside practice exam: {x['date']} {x['source']} {x['percent']}%"
              + (f" ({x['questions']} questions)" if x.get("questions") else ""))
    print(f"Next: {r['next_step']}")
    print("Change inputs: --daily-minutes N, --exam-date YYYY-MM-DD.")


def readiness_line() -> None:
    """One line after every session so the score visibly moves."""
    try:
        prev, r = core.snapshot_readiness()
    except OSError:
        return
    delta = "" if prev is None else f" ({r['score'] - prev:+.1f})"
    e = r["estimate"]
    est = f", est. {e['days_low']}-{e['days_high']} days ({e['confidence']} confidence)" if e.get("days_low") else ""
    print(f"Readiness {r['score']}%{delta}{est}. --readiness for detail, --guide for what to study.")


def print_guide(g: dict, top: int = 6) -> None:
    objs = g["objectives"]
    print(f"Study guide: {g['pack']}. {len(objs)} objective(s) to work on, {len(g['mastered'])} mastered and "
          "skipped. Highest exam impact first.")
    for o in objs[:top]:
        print("\n" + "=" * WRAP)
        rec = f"recent {o['recent']}%" if o["recent"] is not None else "not tested yet"
        print(f"{o['objective']} {o['text']}\n  {o['status'].upper()}: {rec}, {o['answered']} answered, "
              f"{o['unseen_topics']}/{o['total_topics']} topics not seen")
        if o["weak_topics"]:
            print(wrap("Weak topics: " + "; ".join(o["weak_topics"]), "  "))
        if o.get("related"):
            print(wrap("Related exam objective: " + o["related"], "  "))
        for x in o["read"]:
            print(wrap("Read: " + x, "  "))
        for tl in o.get("terminal_labs", []):
            print(wrap(f"Sandbox lab: cert-quiz --lab {tl['id']}  ({tl['title']}"
                       + (f", done x{tl['done']})" if tl["done"] else ")"), "  "))
        if o["lab"]:
            print(wrap("Host lab (your own machine): " + o["lab"], "  "))
        n = o.get("notes")
        if n:
            ok = n["check"]["accurate"]
            tag = "checker agrees" if ok else ("CHECKER FLAGGED: " + "; ".join(n["check"]["issues"]) if ok is False
                                               else "not checked")
            print(f"  Notes ({n['writer']}, {tag}):")
            print(wrap(n["summary"], "    "))
            for x in n["key_points"]:
                print(wrap("- " + x, "    "))
            for x in n["confusions"]:
                print(wrap("vs: " + x, "    "))
        for x in o["misses"][:3]:
            print(f"  Missed ({x['status']}, {x['date']}): you {x['your_answer'] or 'none'}, key {x['correct_answer']}")
            print(wrap(x["question"].split("\n")[0], "    "))
            for line in x["explanation"]:
                if line.startswith("*") or line.lstrip().startswith(("Tip", "1.", "2.", "3.", "4.", "5.", "6.")):
                    print(wrap(line.strip(), "    "))
        if len(o["misses"]) > 3:
            print(f"  (+{len(o['misses']) - 3} more misses in --guide-out)")
    if len(objs) > top:
        print(f"\n{len(objs) - top} more objective(s): cert-quiz --guide-out guide.md writes the full guide.")
    if not any(o.get("notes") for o in objs[:top]):
        print("\nAdd checked notes for the top objectives: cert-quiz --notes 3 (uses both models).")



def providers(args, need_checker=True):
    try:
        gen = core.Provider(args.provider, args.timeout)
        ver = None if (args.verify.lower() == "none" or not need_checker) else core.Provider(args.verify, args.timeout)
    except (core.ProviderError, OSError) as e:
        sys.exit(f"Config error: {e}")
    if ver and ver.endpoint == gen.endpoint:
        print("Warning: writer and checker are the same model; the cross-check is close to worthless.")
    return gen, ver


def main() -> None:
    p = argparse.ArgumentParser(description="Certification-exam quiz partner on local LLMs.")
    p.add_argument("--pack", default=os.environ.get("CERT_QUIZ_PACK", core.DEFAULT_PACK),
                   help=f"exam pack in ./packs or a path to a pack JSON (default {core.DEFAULT_PACK})")
    p.add_argument("--list-packs", action="store_true")
    p.add_argument("-n", type=int, default=10, help="number of items (default 10)")
    p.add_argument("--pbq", type=int, default=0, help="how many of the items are performance-based")
    p.add_argument("--mode", choices=["adaptive", "exam", "weak"], default="adaptive")
    p.add_argument("--domain")
    p.add_argument("--objective")
    p.add_argument("--difficulty", choices=["auto", "easy", "exam", "hard"], default="auto")
    p.add_argument("--timer", type=float, metavar="MIN", help="countdown in minutes for the session")
    p.add_argument("--provider", default=os.environ.get("CERT_QUIZ_WRITER", "x3"),
                   help="provider NAME that writes items (default x3 or CERT_QUIZ_WRITER)")
    p.add_argument("--verify", default=os.environ.get("CERT_QUIZ_CHECKER", "desktop"),
                   help="provider NAME that cross-checks (default desktop or CERT_QUIZ_CHECKER); 'none' to skip")
    p.add_argument("--fast", action="store_true", help="turn off model thinking (faster, sloppier)")
    p.add_argument("--timeout", type=int, default=300)
    p.add_argument("--review", type=int, metavar="N", help="spaced review of up to N due items")
    p.add_argument("--all", action="store_true", help="with --review: include items not yet due")
    p.add_argument("--prepare-exam", action="store_true", help="build a full exam in advance")
    p.add_argument("--exam-sim", action="store_true", help="take a prepared exam")
    p.add_argument("--exam", metavar="FILE", help="which prepared exam (default: oldest untaken)")
    p.add_argument("--list-exams", action="store_true")
    p.add_argument("--web", action="store_true", help="open the browser version")
    p.add_argument("--host", default="127.0.0.1", help="web: bind address (default 127.0.0.1)")
    p.add_argument("--port", type=int, default=8765, help="web: port (default 8765)")
    p.add_argument("--no-open", action="store_true", help="web: don't open a browser")
    env_hosts = [h for h in os.environ.get("CERT_QUIZ_PUBLIC_HOST", "").split(",") if h.strip()]
    p.add_argument("--public-host", action="append", metavar="HOST", default=env_hosts or None,
                   help="web: also accept this hostname (only behind Cloudflare Tunnel + Access)")
    p.add_argument("--access-team", default=os.environ.get("CERT_QUIZ_ACCESS_TEAM"),
                   help="web: Cloudflare Zero Trust team name; Access logins are verified")
    p.add_argument("--access-aud", default=os.environ.get("CERT_QUIZ_ACCESS_AUD"),
                   help="web: the Access application's AUD tag")
    env_emails = [e for e in os.environ.get("CERT_QUIZ_ACCESS_EMAIL", "").split(",") if e.strip()]
    p.add_argument("--access-email", action="append", default=env_emails or None,
                   help="web: only accept these Access identities (optional extra check)")
    p.add_argument("--new-token", action="store_true", help="web: rotate the saved access token")
    p.add_argument("--labs", action="store_true", help="list the pack's hands-on terminal labs")
    p.add_argument("--lab", metavar="ID", help="do one terminal lab in a throwaway container")
    p.add_argument("--editor", choices=sorted(core.EDITORS), help="editor for --lab, if the lab offers a choice "
                   "(sets $EDITOR in the lab shell)")
    p.add_argument("--lab-build", action="store_true", help="build the lab container image (once)")
    p.add_argument("--import-history", metavar="FILE",
                   help="merge another machine's history.jsonl for this pack into this one")
    p.add_argument("--stats", action="store_true")
    p.add_argument("--readiness", action="store_true", help="readiness score and time-to-ready estimate")
    p.add_argument("--log-practice", nargs=2, metavar=("SOURCE", "PERCENT"),
                   help="log an outside practice exam score, e.g. --log-practice MeasureUp 82")
    p.add_argument("--questions", type=int, help="with --log-practice: how many questions it had")
    p.add_argument("--guide", action="store_true", help="adaptive study guide from your results")
    p.add_argument("--guide-out", metavar="FILE", help="write the full study guide as Markdown")
    p.add_argument("--notes", type=int, metavar="N", help="write checked notes for the top N guide objectives")
    p.add_argument("--daily-minutes", type=int, metavar="N", help="save your daily study minutes (default 60)")
    p.add_argument("--exam-date", metavar="YYYY-MM-DD", help="save your exam date ('none' to clear)")
    p.add_argument("--check", action="store_true", help="test connectivity to the models")
    p.add_argument("--objectives", action="store_true", help="list the pack's objectives")
    p.add_argument("--version", action="version", version=core.VERSION)
    args = p.parse_args()

    if args.list_packs:
        for x in core.list_packs():
            print(f"{x['id']:<12} {x['name']}  ({x['objectives']} objectives, {x['topics']} topics)")
        return
    try:
        core.load_pack(args.pack)
    except core.PackError as e:
        sys.exit(str(e))

    if args.objectives:
        for o, t in core.OBJECTIVES.items():
            print(f"{o}  {t}")
        return
    if args.daily_minutes is not None or args.exam_date is not None:
        try:
            st = core.save_settings(daily_minutes=args.daily_minutes,
                                    **({"exam_date": args.exam_date} if args.exam_date is not None else {}))
        except ValueError as e:
            sys.exit(f"Setting not saved: {e}")
        print(f"Saved: {st['daily_minutes']} min/day, exam date {st['exam_date'] or 'not set'}.")
        if not (args.readiness or args.guide or args.guide_out):
            return
    if args.stats:
        print_stats()
        return
    if args.log_practice:
        try:
            rec = core.log_practice_exam(args.log_practice[0], args.log_practice[1], questions=args.questions)
        except (ValueError, TypeError) as e:
            sys.exit(f"Not logged: {e}")
        print(f"Logged {rec['source']} {rec['percent']}% on {rec['date']}.")
        return
    if args.readiness:
        print_readiness(core.readiness_report())
        return
    if args.guide or args.guide_out:
        g = core.study_guide()
        if args.guide_out:
            out = Path(args.guide_out).expanduser()
            out.write_text(core.guide_markdown(g, core.readiness_report()))
            os.chmod(out, 0o600)
            print(f"Wrote {out}")
        else:
            print_guide(g)
        return
    if args.lab_build:
        import cq_lab
        try:
            cq_lab.build_image()
        except cq_lab.LabError as e:
            sys.exit(str(e))
        return
    if args.import_history:
        try:
            r = core.import_history(Path(args.import_history))
        except OSError as e:
            sys.exit(f"Could not read {args.import_history}: {e}")
        print(f"Read {r['read']} record(s), added {r['added']} new." +
              (f" Old history backed up to {r['backup']}" if r["backup"] else ""))
        return
    if args.labs:
        print_labs()
        return
    if args.lab:
        run_lab(args.lab, args.editor)
        return
    if args.list_exams:
        for x in core.list_exams():
            state = "taken " + x["taken"][:16] if x.get("taken") else ("ready" if x["complete"] else "incomplete")
            print(f"{x['file']}  {x['items']}/{x['target']} items  {state}")
        return
    if args.web:
        import cq_web
        gen = ver = err = None
        try:   # review and exam-sim work without models, so start anyway and say what's missing
            gen = core.Provider(args.provider, args.timeout)
            if args.verify.lower() != "none":
                ver = core.Provider(args.verify, args.timeout)
        except core.ProviderError as e:
            err = str(e)
        try:
            cq_web.serve(args, gen, ver, err)
        except OSError as e:
            sys.exit(f"Could not start the web server on {args.host}:{args.port}: {e}")
        return
    if args.review:
        gen = None
        try:
            gen = core.Provider(args.provider, args.timeout)
        except core.ProviderError:
            pass  # review works without a model; the tutor needs one
        sess = core.ReviewSession(args.review, args.all, gen, not args.fast)
        if not sess.n:
            nxt = f" Next one is due {sess.next_due:%a %b %d %H:%M}." if sess.next_due else ""
            print(f"Nothing due. {sess.queue_total} item(s) in the queue.{nxt} Use --all to review early.")
            return
        run_session(sess, f"Review: {sess.due_total} due, doing {sess.n}. Ratings 4-5 move an item "
                          "forward; a miss or 1-2 sends it back to tomorrow.")
        return
    if args.exam_sim:
        try:
            es = core.ExamSession(args.exam, args.timer)
        except (core.PackError, OSError) as e:
            sys.exit(str(e))
        try:
            run_exam(es)
        except KeyboardInterrupt:
            print("\nStopped without submitting. The exam stays available.")
        return

    gen, ver = providers(args)
    if args.check:
        ok = True
        for prov in filter(None, (gen, ver)):
            try:
                print(f"{prov.name}: OK - models: {prov.check()}")
            except core.ProviderError as e:
                ok = False
                print(f"FAIL {e}")
        sys.exit(0 if ok else 1)
    if args.notes:
        g = core.study_guide()
        for o in g["objectives"][:args.notes]:
            print(f"Writing notes for {o['objective']} {o['text']}...")
            try:
                n = core.write_notes(gen, ver, o["objective"], not args.fast)
            except core.ProviderError as e:
                print(f"  {e}")
                continue
            ok = n["check"]["accurate"]
            print("  checker agrees" if ok else ("  CHECKER FLAGGED: " + "; ".join(n["check"]["issues"])
                                                 if ok is False else "  not checked"))
        print("Done. They show in --guide and the browser's Study guide tab.")
        return
    if args.prepare_exam:
        n = args.n if args.n != 10 else None
        pbq = args.pbq if args.pbq else None
        print(f"Preparing an exam for {core.PACK['name']}. This takes a while; Ctrl+C is safe "
              "(rerun to resume).")
        try:
            path = core.prepare_exam(gen, ver, n, pbq, not args.fast)
        except core.ProviderError as e:
            sys.exit(f"Stopped: {e}")
        except KeyboardInterrupt:
            sys.exit("\nPaused. Rerun --prepare-exam to resume.")
        print(f"Ready: {path.name}. Take it with --exam-sim.")
        return
    try:
        sess = core.QuizSession(gen, ver, args.n, args.mode, args.pbq, args.domain, args.objective,
                                args.difficulty, not args.fast, args.timer or 0)
    except core.PackError as e:
        sys.exit(str(e))
    title = (f"cert_quiz {core.VERSION} [{core.PACK['name']}]: {args.n} items ({args.pbq} PBQ), "
             f"mode={args.mode}, writer={gen.name}, checker={ver.name if ver else 'none'}"
             + (f", timer {args.timer:g} min" if args.timer else ""))
    try:
        run_session(sess, title)
    except KeyboardInterrupt:
        sess.flush()
        print("\nStopped.")


def print_labs() -> None:
    import cq_lab
    labs = core.lab_list()
    if not labs:
        print(f"No terminal labs in {core.PACK['name']} yet.")
        return
    st = cq_lab.status()
    print(f"Terminal labs for {core.PACK['name']}  (sandbox: {st['runtime'] or 'NONE: sudo apt install podman'}, "
          f"image {'ready' if st['image'] else 'not built: cert-quiz --lab-build'})")
    for x in labs:
        done = f"done x{x['done']} (last {x['last']})" if x["done"] else "not done"
        print(f"  {x['id']:<12} {x['objective']:<5} {x['title']:<40} ~{x.get('minutes') or '?'} min  {done}")
    print("Start one with: cert-quiz --lab <id>")


def run_lab(lab_id: str, editor: str | None = None) -> None:
    import subprocess
    import time

    import cq_lab
    try:
        lab = core.find_lab(lab_id)
    except core.PackError as e:
        sys.exit(str(e))
    print(f"Starting lab {lab['id']}: {lab['title']} (objective {lab['objective']})...")
    try:
        s = cq_lab.LabSession(lab, pty_shell=False, editor=editor)
    except cq_lab.LabError as e:
        sys.exit(str(e))

    def tasks():
        print("\n" + wrap(lab.get("intro", "")))
        if s.editor:
            others = [e for e in lab["editors"] if e != s.editor]
            print(f"Editor: {s.editor} (open files with $EDITOR filename)"
                  + (f". Others: --editor {' / '.join(others)}" if others else ""))
        for i, t in enumerate(lab["tasks"], 1):
            mark = "[x]" if i - 1 in s.passed else "[ ]"
            print(wrap(f"{mark} {i}. {t['prompt']}", "  "))
        print("\nCommands: shell (open the lab terminal; type exit to come back), check, hint N, tasks, quit")

    try:
        tasks()
        print("Opening the shell now.")
        subprocess.call(s.shell_argv())
        while True:
            cmd = ask("\nlab> ").lower()
            if cmd in ("shell", "s", ""):
                subprocess.call(s.shell_argv())
            elif cmd in ("check", "c"):
                for i, r in enumerate(s.check(), 1):
                    print(f"  {'PASS' if r['ok'] else 'not yet'}  task {i}" + (f": {r['explain']}" if r["ok"] else ""))
                if len(s.passed) == len(lab["tasks"]):
                    if not s.recorded:
                        core.record_lab(lab, len(s.hints_used), time.time() - s.started)
                        s.recorded = True
                        print("\nLab complete" + (" (hints used: counts as 'partly understand')." if s.hints_used else "."))
                        readiness_line()
                    print("Type quit to remove the container, or shell to keep exploring.")
            elif cmd.startswith(("hint", "h ")):
                try:
                    i = int(cmd.split()[1]) - 1
                    print(wrap("  Hint: " + s.hint(i)))
                except (IndexError, ValueError):
                    print("  Usage: hint 2")
            elif cmd in ("tasks", "t"):
                tasks()
            elif cmd in ("quit", "q", "exit"):
                break
            else:
                print("  shell, check, hint N, tasks or quit")
    except KeyboardInterrupt:
        pass
    finally:
        s.stop()
        print("Lab container removed.")


if __name__ == "__main__":
    main()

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
            while True:
                msg = ask("  ask> ")
                if not msg or msg.lower() in ("q", "n", "next", "done"):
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
    p.add_argument("--stats", action="store_true")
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
    if args.stats:
        print_stats()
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


if __name__ == "__main__":
    main()

"""
cq_web.py - browser front end for cert-quiz. Same engine, same history as the terminal.

Security model (single user, local machine):
- Binds 127.0.0.1 by default. Model URLs and API keys never reach the browser.
- A random per-run token is put in the URL fragment (#t=...), which browsers never send
  to servers or in Referer headers. Every API call must carry it in X-Token.
- Host header must match the bound address (blocks DNS-rebinding attacks).
- Strict CSP: only this server's own script and stylesheet, no inline code, no framing.
- The page builds the DOM with textContent only, so model output can't inject HTML.
Standard library only.
"""
from __future__ import annotations

import hmac
import json
import secrets
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import cq_core as core

WEB_DIR = Path(__file__).resolve().parent / "web"
STATIC = {"/": ("index.html", "text/html; charset=utf-8"),
          "/app.js": ("app.js", "text/javascript; charset=utf-8"),
          "/style.css": ("style.css", "text/css; charset=utf-8")}
MAX_BODY = 64 * 1024
HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; "
                               "img-src 'self' data:; connect-src 'self'; base-uri 'none'; "
                               "form-action 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
}


class ApiError(Exception):
    def __init__(self, msg: str, code: int = 400):
        super().__init__(msg)
        self.code = code


class App:
    """All state for one browser user. One quiz/review and one exam at a time."""

    def __init__(self, gen, ver, think: bool, gen_error: str | None):
        self.gen, self.ver, self.think, self.gen_error = gen, ver, think, gen_error
        self.lock = threading.RLock()
        self.quiz: core.QuizSession | None = None
        self.exam: core.ExamSession | None = None
        self.prep: dict = {"running": False, "log": [], "done": None, "error": None}

    # ---------------- info / stats
    def info(self, _):
        ex = core.PACK["exam"]
        due = sum(1 for x in core.review_queue(core.load_history())
                  if x[0] <= core.dt.datetime.now())
        return {"version": core.VERSION, "pack": core.PACK["name"], "exam": ex,
                "domains": [{"domain": d, "name": n} for d, (n, _) in core.DOMAINS.items()],
                "objectives": [{"objective": o, "text": t} for o, t in core.OBJECTIVES.items()],
                "writer": self.gen.name if self.gen else None,
                "checker": self.ver.name if self.ver else None, "model_error": self.gen_error,
                "due": due, "exams": core.list_exams(), "ratings": core.RATING_LABELS,
                "type_names": core.TYPE_NAMES,
                "quiz_active": bool(self.quiz), "exam_active": bool(self.exam and not self.exam.report)}

    def stats(self, _):
        return core.stats_data()

    # ---------------- quiz and review
    def _need_model(self):
        if not self.gen:
            raise ApiError(f"Writer model not configured: {self.gen_error}", 503)

    def quiz_start(self, b):
        with self.lock:
            if self.quiz:
                self.quiz.flush()
            mode = b.get("mode", "adaptive")
            if mode == "review":
                s = core.ReviewSession(_int(b, "n", 20, 1, 200), bool(b.get("all")), self.gen, self.think)
                if not s.n:
                    nxt = f" Next one is due {s.next_due:%a %b %d %H:%M}." if s.next_due else ""
                    raise ApiError(f"Nothing due. {s.queue_total} item(s) in the queue.{nxt}")
            else:
                self._need_model()
                if mode not in ("adaptive", "exam", "weak"):
                    raise ApiError("bad mode")
                n = _int(b, "n", 10, 1, 200)
                diff = b.get("difficulty", "auto")
                if diff not in ("auto", "easy", "exam", "hard"):
                    raise ApiError("bad difficulty")
                try:
                    s = core.QuizSession(self.gen, self.ver, n, mode, _int(b, "pbq", 0, 0, n),
                                         b.get("domain") or None, b.get("objective") or None, diff,
                                         self.think, _num(b, "minutes", 0, 0, 600))
                except core.PackError as e:
                    raise ApiError(str(e))
            self.quiz = s
            return {"n": s.n, "mode": s.mode, "minutes": _num(b, "minutes", 0, 0, 600)}

    def _q(self):
        if not self.quiz:
            raise ApiError("No quiz running.", 409)
        return self.quiz

    def quiz_next(self, _):
        with self.lock:
            s = self._q()
            if s.last:
                raise ApiError("Rate the last answer first.", 409)
            try:
                q = s.next_item()
            except core.ProviderError as e:
                raise ApiError(f"Model error: {e}", 502)
            if q is None:
                summ = s.summary()
                self.quiz = None
                return {"done": True, "summary": summ, "expired": s.expired(), "readiness": _snap()}
            v = core.public_view(q)
            v["type_name"] = core.TYPE_NAMES[v["type"]]
            if q.get("review_step"):
                v["review_step"] = q["review_step"]
            return {"done": False, "index": s.index + 1, "n": s.n, "item": v,
                    "remaining": s.remaining()}

    def quiz_answer(self, b):
        with self.lock:
            s = self._q()
            if not s.current:
                raise ApiError("No current item.", 409)
            resp = b.get("response")
            if resp is not None:
                try:
                    resp = core.parse_response(s.current, resp)
                except (ValueError, TypeError) as e:
                    raise ApiError(f"Answer needs {e}.")
            r = s.answer(resp)
            r["remaining"] = s.remaining()
            return r

    def quiz_rate(self, b):
        with self.lock:
            try:
                self._q().rate(b.get("rating"))
            except (ValueError, TypeError):
                raise ApiError("Rating must be 1-5.")
            return {"ok": True}

    def quiz_tutor(self, b):
        s = self._q()
        if not s.gen:
            raise ApiError("Tutor needs the writer model.", 503)
        msg = str(b.get("message", "")).strip()[:2000]
        if not msg:
            raise ApiError("Empty question.")
        try:
            return {"reply": s.ask_tutor(msg)}
        except core.ProviderError as e:
            raise ApiError(f"Model error: {e}", 502)

    def quiz_end(self, _):
        with self.lock:
            if not self.quiz:
                return {"summary": None}
            self.quiz.flush()
            summ = self.quiz.summary()
            self.quiz = None
            return {"summary": summ, "readiness": _snap()}

    # ---------------- exam simulation
    def exam_prepare(self, b):
        self._need_model()
        with self.lock:
            if self.prep["running"]:
                return self.prep_status(None)
            self.prep = {"running": True, "log": [], "done": None, "error": None}
        n = _int(b, "n", core.PACK["exam"]["questions"], 5, 200)
        pbq = _int(b, "pbq", core.PACK["exam"]["pbq"], 0, n)

        def work():
            def progress(line):
                self.prep["log"] = (self.prep["log"] + [line])[-200:]
            try:
                self.prep["done"] = core.prepare_exam(self.gen, self.ver, n, pbq, self.think, progress).name
            except core.ProviderError as e:
                self.prep["error"] = str(e)
            except Exception as e:  # keep the server alive; report it
                self.prep["error"] = f"{type(e).__name__}: {e}"
            finally:
                self.prep["running"] = False
        threading.Thread(target=work, daemon=True).start()
        return self.prep_status(None)

    def prep_status(self, _):
        p = self.prep
        return {"running": p["running"], "log": p["log"][-40:], "done": p["done"], "error": p["error"]}

    def exam_start(self, b):
        with self.lock:
            if self.exam and not self.exam.report:
                raise ApiError("An exam is already in progress; resume it.", 409)
            f = b.get("file") or None
            if f and (not isinstance(f, str) or "/" in f or "\\" in f or not f.startswith("exam-")):
                raise ApiError("bad exam file")
            mins = b.get("minutes")
            try:
                self.exam = core.ExamSession(f, None if mins in (None, "") else _num(b, "minutes", 0, 0, 600))
            except (core.PackError, OSError) as e:
                raise ApiError(str(e))
            return self.exam_state(None)

    def _e(self):
        if not self.exam:
            raise ApiError("No exam running.", 409)
        return self.exam

    def exam_state(self, _):
        e = self._e()
        items = []
        for q in e.items:
            v = core.public_view(q)
            v["type_name"] = core.TYPE_NAMES[v["type"]]
            v.pop("difficulty", None)
            items.append(v)
        return {"file": e.path.name, "items": items, "state": e.state(),
                "answers": {str(i): r for i, r in e.answers.items()},
                "remaining": e.remaining(), "minutes": e.minutes, "submitted": bool(e.report),
                "report": e.report}

    def exam_answer(self, b):
        with self.lock:
            e = self._e()
            i = _int(b, "i", -1, 0, len(e.items) - 1)
            resp = b.get("response")
            try:
                if resp is not None:
                    resp = core.parse_response(e.items[i], resp, partial=True)
                e.set_answer(i, resp)
            except (ValueError, TypeError) as err:
                raise ApiError(f"Answer needs {err}." if "over" not in str(err) else "Time is up.")
            return {"ok": True, "remaining": e.remaining()}

    def exam_flag(self, b):
        with self.lock:
            e = self._e()
            return {"flagged": e.toggle_flag(_int(b, "i", -1, 0, len(e.items) - 1))}

    def exam_submit(self, _):
        with self.lock:
            e = self._e()
            fresh = e.report is None
            rep = dict(e.submit())
            if fresh:
                rep["readiness"] = _snap()
            return rep

    # ---------------- readiness and study guide
    def readiness(self, _):
        return core.readiness_report()

    def guide(self, _):
        return core.study_guide()

    def guide_notes(self, b):
        self._need_model()
        o = str(b.get("objective", ""))
        if o not in core.OBJECTIVES:
            raise ApiError("unknown objective")
        try:
            return core.write_notes(self.gen, self.ver, o, self.think)
        except core.ProviderError as e:
            raise ApiError(f"Model error: {e}", 502)

    def settings(self, b):
        try:
            kw = {}
            if "daily_minutes" in b:
                kw["daily_minutes"] = b["daily_minutes"]
            if "exam_date" in b:
                kw["exam_date"] = b["exam_date"]
            core.save_settings(**kw)
        except (ValueError, TypeError) as e:
            raise ApiError(str(e))
        return core.readiness_report()

    def exam_close(self, _):
        with self.lock:
            if self.exam and not self.exam.report:
                raise ApiError("Submit the exam first.", 409)
            self.exam = None
            return {"ok": True}


def _snap():
    """Record readiness after a session; return the score and how it moved."""
    try:
        prev, r = core.snapshot_readiness()
    except OSError:
        return None
    e = r["estimate"]
    return {"score": r["score"], "prev": prev, "days_low": e.get("days_low"),
            "days_high": e.get("days_high"), "confidence": e.get("confidence")}


def _int(b, key, default, lo, hi) -> int:
    try:
        v = int(b.get(key, default))
    except (TypeError, ValueError):
        raise ApiError(f"{key} must be a number")
    if not lo <= v <= hi:
        raise ApiError(f"{key} must be {lo}-{hi}")
    return v


def _num(b, key, default, lo, hi) -> float:
    try:
        v = float(b.get(key, default) or 0)
    except (TypeError, ValueError):
        raise ApiError(f"{key} must be a number")
    if not lo <= v <= hi:
        raise ApiError(f"{key} must be {lo}-{hi}")
    return v


ROUTES = {
    ("GET", "/api/info"): "info", ("GET", "/api/stats"): "stats",
    ("POST", "/api/quiz/start"): "quiz_start", ("POST", "/api/quiz/next"): "quiz_next",
    ("POST", "/api/quiz/answer"): "quiz_answer", ("POST", "/api/quiz/rate"): "quiz_rate",
    ("POST", "/api/quiz/tutor"): "quiz_tutor", ("POST", "/api/quiz/end"): "quiz_end",
    ("POST", "/api/exam/prepare"): "exam_prepare", ("GET", "/api/exam/prepare"): "prep_status",
    ("POST", "/api/exam/start"): "exam_start", ("GET", "/api/exam/state"): "exam_state",
    ("POST", "/api/exam/answer"): "exam_answer", ("POST", "/api/exam/flag"): "exam_flag",
    ("POST", "/api/exam/submit"): "exam_submit", ("POST", "/api/exam/close"): "exam_close",
    ("GET", "/api/readiness"): "readiness", ("GET", "/api/guide"): "guide",
    ("POST", "/api/guide/notes"): "guide_notes", ("POST", "/api/settings"): "settings",
}


def make_handler(app: App, token: str, allowed_hosts: set[str]):
    class Handler(BaseHTTPRequestHandler):
        server_version = "cert-quiz"
        sys_version = ""

        def log_message(self, fmt, *a):  # quiet; never log tokens
            pass

        def _send(self, code: int, body: bytes, ctype: str):
            self.send_response(code)
            for k, v in HEADERS.items():
                self.send_header(k, v)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code: int, obj):
            self._send(code, json.dumps(obj, default=str).encode(), "application/json")

        def _host_ok(self) -> bool:
            return (self.headers.get("Host") or "").lower() in allowed_hosts

        def _handle(self, method: str):
            if not self._host_ok():
                return self._send(421, b"bad host", "text/plain")
            path = self.path.split("?", 1)[0]
            if method == "GET" and path in STATIC:
                name, ctype = STATIC[path]
                return self._send(200, (WEB_DIR / name).read_bytes(), ctype)
            route = ROUTES.get((method, path))
            if not route:
                return self._json(404, {"error": "not found"})
            if not hmac.compare_digest(self.headers.get("X-Token", ""), token):
                return self._json(403, {"error": "Bad or missing token. Open the exact URL the "
                                                 "terminal printed."})
            origin = self.headers.get("Origin")
            if origin and origin.split("://", 1)[-1].lower() not in allowed_hosts:
                return self._json(403, {"error": "cross-origin request refused"})
            body = {}
            if method == "POST":
                n = int(self.headers.get("Content-Length") or 0)
                if n > MAX_BODY:
                    return self._json(413, {"error": "request too large"})
                if "application/json" not in (self.headers.get("Content-Type") or ""):
                    return self._json(415, {"error": "JSON only"})
                try:
                    body = json.loads(self.rfile.read(n) or b"{}")
                    if not isinstance(body, dict):
                        raise ValueError
                except ValueError:
                    return self._json(400, {"error": "bad JSON"})
            try:
                self._json(200, getattr(app, route)(body))
            except ApiError as e:
                self._json(e.code, {"error": str(e)})
            except Exception as e:  # never leak a traceback to the page
                self._json(500, {"error": f"server error: {type(e).__name__}"})

        def do_GET(self):
            self._handle("GET")

        def do_POST(self):
            self._handle("POST")

    return Handler


def serve(args, gen, ver, gen_error: str | None = None) -> None:
    token = secrets.token_urlsafe(24)
    host, port = args.host, args.port
    loopback = host in ("127.0.0.1", "localhost", "::1")
    if not loopback:
        print(f"WARNING: binding {host} exposes the quiz to your network (token still required, "
              "traffic is plain HTTP). Prefer 127.0.0.1.")
    allowed = {f"{host}:{port}".lower()}
    if loopback:
        allowed |= {f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"}
    app = App(gen, ver, not args.fast, gen_error)
    httpd = ThreadingHTTPServer((host, port), make_handler(app, token, allowed))
    shown = "127.0.0.1" if loopback else host
    url = f"http://{shown}:{port}/#t={token}"
    print(f"cert-quiz {core.VERSION} [{core.PACK['name']}] browser version")
    print(f"Writer: {gen.name if gen else 'NONE (' + str(gen_error) + ')'}   "
          f"Checker: {ver.name if ver else 'none'}")
    print(f"Open: {url}")
    print("The token in that link is your session key; don't share it. Ctrl+C stops the server.")
    if not args.no_open:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if app.quiz:
            app.quiz.flush()
        httpd.server_close()
        print("\nStopped." + ("  An unsubmitted exam stays available." if app.exam and not app.exam.report else ""))

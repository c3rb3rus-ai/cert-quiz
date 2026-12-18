"""
cq_web.py - browser front end for cert-quiz. Same engine, same history as the terminal.

Security model (single user):
- Binds 127.0.0.1 by default. Model URLs and API keys never reach the browser.
  Other devices reach it through an SSH tunnel (LAN) or Cloudflare Tunnel + Access
  (anywhere, --public-host); the server itself is never exposed directly.
- Anything that arrives through Cloudflare (public hostname or Cloudflare headers) must
  carry a valid Cloudflare Access JWT, verified here (cq_access.py). --public-host without
  --access-team/--access-aud refuses to start, so a dashboard mistake fails closed.
- A random token is put in the URL fragment (#t=...), which browsers never send to
  servers or in Referer headers. Every API call must carry it in X-Token. The token is
  kept in a 600 file so a bookmarked link keeps working; --new-token rotates it.
- Host header must match the bound address or a --public-host (blocks DNS rebinding).
- Strict CSP: only this server's own scripts, no inline script, no framing. Inline
  styles are allowed because the lab terminal (xterm.js) needs them.
- The page builds the DOM with textContent only, so model output can't inject HTML.
- Terminal labs run in a throwaway container with no network (see cq_lab.py).
Standard library only.
"""
from __future__ import annotations

import hmac
import json
import os
import secrets
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import cq_access
import cq_core as core
import cq_lab

WEB_DIR = Path(__file__).resolve().parent / "web"
STATIC = {"/": ("index.html", "text/html; charset=utf-8"),
          "/app.js": ("app.js", "text/javascript; charset=utf-8"),
          "/style.css": ("style.css", "text/css; charset=utf-8"),
          "/vendor/xterm.js": ("vendor/xterm.js", "text/javascript; charset=utf-8"),
          "/vendor/addon-fit.js": ("vendor/addon-fit.js", "text/javascript; charset=utf-8"),
          "/vendor/xterm.css": ("vendor/xterm.css", "text/css; charset=utf-8"),
          # Installable web app (PWA): manifest and icons. No token in any of these; start_url is "/".
          "/manifest.webmanifest": ("manifest.webmanifest", "application/manifest+json"),
          "/icon-192.png": ("icon-192.png", "image/png"),
          "/icon-512.png": ("icon-512.png", "image/png"),
          "/icon-maskable-512.png": ("icon-maskable-512.png", "image/png"),
          "/apple-touch-icon.png": ("apple-touch-icon.png", "image/png")}
MAX_BODY = 64 * 1024
HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                               "img-src 'self' data:; connect-src 'self'; manifest-src 'self'; base-uri 'none'; "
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
        self.lab: cq_lab.LabSession | None = None
        threading.Thread(target=self._reaper, daemon=True).start()

    def _reaper(self):
        """Stop an idle lab container so nothing is left running for hours."""
        while True:
            time.sleep(60)
            with self.lock:
                if self.lab and self.lab.idle():
                    self.lab.stop()
                    self.lab = None

    def shutdown(self):
        if self.quiz:
            self.quiz.flush()
        if self.lab:
            self.lab.stop()
            self.lab = None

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
                "type_names": core.TYPE_NAMES, "pack_id": core.PACK["id"],
                "packs": [{"id": p["id"], "name": p["name"]} for p in core.list_packs()],
                "lab_count": len(core.terminal_labs()), "lab_active": self._lab_view(),
                "quiz_active": bool(self.quiz), "exam_active": bool(self.exam and not self.exam.report)}

    def switch_pack(self, b):
        with self.lock:
            pid = str(b.get("pack", ""))
            if pid not in {p["id"] for p in core.list_packs()}:
                raise ApiError("unknown pack")
            if (self.exam and not self.exam.report) or self.prep["running"]:
                raise ApiError("Finish or submit the exam (and any exam build) first.", 409)
            if self.quiz:
                self.quiz.flush()
                self.quiz = None
            if self.lab:
                self.lab.stop()
                self.lab = None
            self.exam = None
            try:
                core.load_pack(pid)
            except core.PackError as e:
                raise ApiError(str(e))
            return self.info(None)

    # ---------------- terminal labs
    def _lab_view(self):
        return self.lab.public() if self.lab else None

    def labs(self, _):
        return {"labs": core.lab_list(), "sandbox": cq_lab.status(), "active": self._lab_view()}

    def _l(self):
        if not self.lab:
            raise ApiError("No lab running.", 409)
        return self.lab

    def lab_start(self, b):
        with self.lock:
            try:
                lab = core.find_lab(str(b.get("id", "")))
            except core.PackError as e:
                raise ApiError(str(e), 404)
            if self.lab:
                if self.lab.lab["id"] == lab["id"] and self.lab.alive and b.get("editor") in (None, self.lab.editor):
                    return self._lab_view()
                self.lab.stop()
                self.lab = None
            try:
                self.lab = cq_lab.LabSession(lab, editor=b.get("editor"))
            except (cq_lab.LabError, OSError) as e:
                raise ApiError(str(e), 503)
            return self._lab_view()

    def lab_out(self, b):
        lab = self._l()
        return lab.read(_int(b, "since", 0, 0, 1 << 62), wait=15.0)

    def lab_in(self, b):
        data = b.get("data")
        if not isinstance(data, str) or len(data) > 8192:
            raise ApiError("bad input")
        try:
            self._l().write(data)
        except (cq_lab.LabError, OSError) as e:
            raise ApiError(str(e), 409)
        return {"ok": True}

    def lab_resize(self, b):
        self._l().resize(_int(b, "cols", 80, 20, 400), _int(b, "rows", 24, 5, 200))
        return {"ok": True}

    def lab_restart(self, _):
        with self.lock:
            self._l().restart_shell()
            return {"ok": True}

    def lab_hint(self, b):
        lab = self._l()
        i = _int(b, "task", -1, 0, len(lab.lab["tasks"]) - 1)
        return {"hint": lab.hint(i)}

    def lab_check(self, _):
        with self.lock:
            lab = self._l()
            res = lab.check()
            done = len(lab.passed) == len(lab.lab["tasks"])
            out = {"results": res, "passed": sorted(lab.passed), "done": done}
            if done and not lab.recorded:
                core.record_lab(lab.lab, len(lab.hints_used), time.time() - lab.started)
                lab.recorded = True
                out["readiness"] = _snap()
            return out

    def lab_stop(self, _):
        with self.lock:
            if self.lab:
                self.lab.stop()
                self.lab = None
            return {"ok": True}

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

    def practice_log(self, b):
        q = b.get("questions")
        try:
            core.log_practice_exam(str(b.get("source", "")), b.get("percent"),
                                   questions=int(q) if q not in (None, "") else None)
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
    ("POST", "/api/guide/notes"): "guide_notes", ("POST", "/api/settings"): "settings", ("POST", "/api/practice"): "practice_log",
    ("POST", "/api/pack"): "switch_pack", ("GET", "/api/labs"): "labs",
    ("POST", "/api/lab/start"): "lab_start", ("POST", "/api/lab/out"): "lab_out",
    ("POST", "/api/lab/in"): "lab_in", ("POST", "/api/lab/resize"): "lab_resize",
    ("POST", "/api/lab/restart"): "lab_restart", ("POST", "/api/lab/hint"): "lab_hint",
    ("POST", "/api/lab/check"): "lab_check", ("POST", "/api/lab/stop"): "lab_stop",
}


def token_path():
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "cert-quiz" / "web-token"


def load_token(rotate: bool = False) -> str:
    """Long-lived token in a 600 file, so a bookmarked link keeps working across restarts."""
    p = token_path()
    if not rotate:
        try:
            t = p.read_text().strip()
            if len(t) >= 32:
                return t
        except OSError:
            pass
    t = secrets.token_urlsafe(32)
    p.parent.mkdir(parents=True, exist_ok=True)
    core._write_private(p, t + "\n")
    return t


CF_HEADERS = ("Cf-Access-Jwt-Assertion", "Cf-Ray", "Cf-Connecting-Ip")


def make_handler(app: App, token: str, allowed_hosts: set[str], public_hosts: set[str] = frozenset(),
                 access: cq_access.AccessVerifier | None = None):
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

        def _via_cloudflare(self) -> bool:
            host = (self.headers.get("Host") or "").lower().rsplit(":", 1)[0]
            return host in public_hosts or any(self.headers.get(h) for h in CF_HEADERS)

        def _handle(self, method: str):
            if not self._host_ok():
                return self._send(421, b"bad host", "text/plain")
            if self._via_cloudflare():
                if not access:
                    return self._send(403, b"Cloudflare request but Access checking is not configured",
                                      "text/plain")
                try:
                    access.verify(self.headers.get("Cf-Access-Jwt-Assertion", ""))
                except cq_access.AccessError as e:
                    return self._send(403, f"Access check failed: {e}".encode(), "text/plain")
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
                try:
                    n = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    return self._json(400, {"error": "bad Content-Length"})
                if n < 0:      # -1 would make read() wait for the client to close: a stuck thread
                    return self._json(400, {"error": "bad Content-Length"})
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
    token = load_token(rotate=getattr(args, "new_token", False))
    host, port = args.host, args.port
    loopback = host in ("127.0.0.1", "localhost", "::1")
    if not loopback:
        print(f"WARNING: binding {host} exposes the quiz to your network (token still required, "
              "traffic is plain HTTP). Prefer 127.0.0.1.")
    allowed = {f"{host}:{port}".lower()}
    if loopback:
        allowed |= {f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"}
    public = [h.strip().lower() for h in (getattr(args, "public_host", None) or []) if h.strip()]
    for h in public:
        allowed |= {h, f"{h}:443"}
    access = None
    team, aud = getattr(args, "access_team", None), getattr(args, "access_aud", None)
    if team or aud:
        try:
            access = cq_access.AccessVerifier(team or "", aud or "", getattr(args, "access_email", None))
            access.check()
        except cq_access.AccessError as e:
            raise SystemExit(f"Cloudflare Access check not usable: {e}")
    if public and not access:
        raise SystemExit("--public-host needs --access-team and --access-aud (fail closed: the quiz is "
                         "never published without verifying Cloudflare Access logins).")
    cq_lab.cleanup_stale()
    app = App(gen, ver, not args.fast, gen_error)
    httpd = ThreadingHTTPServer((host, port), make_handler(app, token, allowed, set(public), access))
    shown = "127.0.0.1" if loopback else host
    url = f"http://{shown}:{port}/#t={token}"
    print(f"cert-quiz {core.VERSION} [{core.PACK['name']}] browser version")
    print(f"Writer: {gen.name if gen else 'NONE (' + str(gen_error) + ')'}   "
          f"Checker: {ver.name if ver else 'none'}")
    if sys.stdout.isatty():
        print(f"Open: {url}")
    else:   # running as a service: never write the token into logs
        print(f"Open: http://{shown}:{port}/#t=<token in {token_path()}>")
    for h in public:
        print(f"Public:  https://{h}/#t=<same token>   (Cloudflare Access verified: {access.issuer})")
    print("The token in that link is your key; don't share it. Bookmark it or store it in Bitwarden.\n"
          "It stays the same across restarts (--new-token rotates it). Ctrl+C stops the server.")
    if not args.no_open:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        app.shutdown()
        httpd.server_close()
        print("\nStopped." + ("  An unsubmitted exam stays available." if app.exam and not app.exam.report else ""))

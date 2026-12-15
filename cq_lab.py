"""
cq_lab.py - hands-on terminal labs in a throwaway container.

A lab is defined in a pack under "terminal_labs": setup script, tasks, and a check
script per task (run as root inside the container; exit 0 = pass).

Sandbox (per lab session):
- Rootless podman preferred (container root maps to your own user, not real root);
  docker works too. Override with CERT_QUIZ_LAB_RUNTIME.
- --network none (no LAN, no internet), all capabilities dropped except the few that
  useradd/chown/sudo need inside the box, pid/memory/CPU limits, removed on stop.
- The browser talks to a real bash through a pseudo-terminal; nothing on the host is
  mounted into the container.
Standard library only.
"""
from __future__ import annotations

import fcntl
import os
import pty
import secrets
import shutil
import signal
import struct
import subprocess
import termios
import threading
import time
from pathlib import Path

from cq_core import EDITORS

IMAGE = "cert-quiz-lab:2"   # bump when labs/Containerfile changes, so --lab-build is required
LABEL = "cert-quiz=lab"
CONTAINERFILE_DIR = Path(__file__).resolve().parent / "labs"
IDLE_MINUTES = 30
OUT_CAP = 512 * 1024          # bytes of terminal output kept for the page
CHECK_TIMEOUT = 15
# Helpers available to every check script.
CHECK_PRELUDE = r"""
ans() { tr -d '[:space:]' < "/home/student/answers/$1" 2>/dev/null; }
hist() { grep -Eq "$1" /home/student/.bash_history 2>/dev/null; }
"""
CAPS = ["CHOWN", "DAC_OVERRIDE", "FOWNER", "FSETID", "SETUID", "SETGID", "KILL", "AUDIT_WRITE"]


class LabError(RuntimeError):
    pass


def resolve_editor(lab: dict, choice) -> str | None:
    """The editor for this lab: the user's choice if the lab offers it, else the lab's first."""
    offered = lab.get("editors", [])
    if not offered:
        return None
    if choice is None:
        return offered[0]
    if not isinstance(choice, str) or choice not in offered or choice not in EDITORS:
        raise LabError(f"Pick one of this lab's editors: {', '.join(offered)}")
    return choice


def editor_env(editor: str | None) -> list[str]:
    """podman/docker exec arguments that set $EDITOR and $VISUAL in the lab shell."""
    if not editor:
        return []
    cmd = EDITORS[editor]
    return ["-e", f"EDITOR={cmd}", "-e", f"VISUAL={cmd}"]


def runtime() -> str | None:
    want = os.environ.get("CERT_QUIZ_LAB_RUNTIME")
    if want:
        return shutil.which(want)
    return shutil.which("podman") or shutil.which("docker")


def _run(args: list[str], timeout: int = 60, inp: str | None = None) -> subprocess.CompletedProcess:
    rt = runtime()
    if not rt:
        raise LabError("No container runtime. Install podman: sudo apt install podman")
    return subprocess.run([rt, *args], input=inp, capture_output=True, text=True, timeout=timeout)


def image_ready() -> bool:
    try:
        return _run(["image", "inspect", IMAGE], timeout=20).returncode == 0
    except (LabError, subprocess.TimeoutExpired):
        return False


def build_image(progress=print) -> None:
    rt = runtime()
    if not rt:
        raise LabError("No container runtime. Install podman: sudo apt install podman")
    progress(f"Building {IMAGE} with {Path(rt).name} (needs internet once, a few minutes)...")
    p = subprocess.run([rt, "build", "-t", IMAGE, "-f", str(CONTAINERFILE_DIR / "Containerfile"),
                        str(CONTAINERFILE_DIR)])
    if p.returncode != 0:
        raise LabError("Image build failed (see output above).")
    progress("Lab image ready.")


def cleanup_stale() -> None:
    """Remove lab containers left behind by a crash."""
    try:
        p = _run(["ps", "-aq", "--filter", f"label={LABEL}"], timeout=20)
        ids = p.stdout.split()
        if ids:
            _run(["rm", "-f", *ids], timeout=60)
    except (LabError, subprocess.TimeoutExpired, OSError):
        pass


def status() -> dict:
    rt = runtime()
    return {"runtime": Path(rt).name if rt else None, "image": bool(rt) and image_ready()}


class LabSession:
    """One running lab: container + interactive shell on a pseudo-terminal."""

    def __init__(self, lab: dict, pty_shell: bool = True, editor: str | None = None):
        self.lab = lab
        self.editor = resolve_editor(lab, editor)
        self.pty_shell = pty_shell
        self.name = "cq-lab-" + secrets.token_hex(4)
        self.buf = bytearray()
        self.base = 0                 # stream offset of buf[0]
        self.cond = threading.Condition()
        self.pid = None
        self.fd = None
        self.alive = False
        self.last_input = time.time()
        self.hints_used: set[int] = set()
        self.passed: set[int] = set()
        self.started = time.time()
        self.recorded = False
        self._start()

    # ---------------- lifecycle
    def _start(self) -> None:
        if not image_ready():
            raise LabError("Lab image not built yet. Run once on this machine: cert-quiz --lab-build")
        base = ["run", "-d", "--rm", "--init", "--name", self.name, "--label", LABEL, "--hostname", "lab",
                "--network", "none", "--cap-drop", "ALL", *sum((["--cap-add", c] for c in CAPS), [])]
        limits = ["--pids-limit", "256", "--memory", "512m", "--cpus", "1"]
        p = _run(base + limits + [IMAGE, "sleep", "infinity"], timeout=60)
        if p.returncode != 0 and "cgroup" in p.stderr.lower():
            # rootless podman without cgroup delegation can't set limits; run without them
            _run(["rm", "-f", self.name], timeout=30)
            p = _run(base + [IMAGE, "sleep", "infinity"], timeout=60)
        if p.returncode != 0:
            raise LabError("Could not start the lab container: " + (p.stderr.strip()[-300:] or "unknown error"))
        setup = self.lab.get("setup", "")
        if setup:
            s = _run(["exec", "-i", self.name, "bash", "-s"], timeout=60,
                     inp="set -e\numask 022\ngrep -qw lab /etc/hosts || echo '127.0.1.1 lab' >> /etc/hosts\n" + setup + "\nchown -R student:student /home/student\n"
                     + self.lab.get("post_setup", "") + "\n")
            if s.returncode != 0:
                self.stop()
                raise LabError("Lab setup failed: " + (s.stderr.strip()[-300:] or "unknown error"))
        if self.pty_shell:
            self._spawn_shell()

    def shell_argv(self) -> list[str]:
        """Command for an interactive shell in this lab (used directly by the terminal version)."""
        return [runtime(), "exec", "-it", "-u", "student", "-w", "/home/student",
                "-e", "TERM=" + os.environ.get("TERM", "xterm-256color"), *editor_env(self.editor),
                self.name, "bash", "-l"]

    def _spawn_shell(self) -> None:
        rt = runtime()
        pid, fd = pty.fork()
        if pid == 0:  # child: become the container shell
            try:
                argv = self.shell_argv()
                argv[argv.index("-e") + 1] = "TERM=xterm-256color"
                os.execv(rt, argv)
            finally:
                os._exit(127)
        self.pid, self.fd, self.alive = pid, fd, True
        self.resize(100, 30)
        threading.Thread(target=self._reader, daemon=True).start()

    def _reader(self) -> None:
        while True:
            try:
                data = os.read(self.fd, 4096)
            except OSError:
                data = b""
            with self.cond:
                if not data:
                    self.alive = False
                    self.cond.notify_all()
                    return
                self.buf += data
                if len(self.buf) > OUT_CAP:
                    cut = len(self.buf) - OUT_CAP
                    del self.buf[:cut]
                    self.base += cut
                self.cond.notify_all()

    def stop(self) -> None:
        if self.pid:
            try:
                os.kill(self.pid, signal.SIGTERM)
                os.waitpid(self.pid, os.WNOHANG)
            except (OSError, ChildProcessError):
                pass
        if self.fd is not None:
            try:
                os.close(self.fd)
            except OSError:
                pass
            self.fd = None
        self.alive = False
        try:
            _run(["rm", "-f", self.name], timeout=60)
        except (LabError, subprocess.TimeoutExpired, OSError):
            pass

    def restart_shell(self) -> None:
        """New shell in the same container (files kept), e.g. after typing exit."""
        if self.fd is not None:
            try:
                os.close(self.fd)
            except OSError:
                pass
        self._spawn_shell()

    def idle(self) -> bool:
        return time.time() - self.last_input > IDLE_MINUTES * 60

    # ---------------- terminal I/O
    def write(self, data: str) -> None:
        if not self.alive:
            raise LabError("The shell has exited. Press Restart shell.")
        self.last_input = time.time()
        os.write(self.fd, data.encode("utf-8", "replace"))

    def read(self, since: int, wait: float = 15.0) -> dict:
        end = time.time() + wait
        with self.cond:
            while self.base + len(self.buf) <= since and self.alive and time.time() < end:
                self.cond.wait(max(0.0, end - time.time()))
            start = max(since, self.base) - self.base
            chunk = bytes(self.buf[start:])
            return {"data": chunk.decode("utf-8", "replace"), "next": self.base + len(self.buf),
                    "alive": self.alive}

    def resize(self, cols: int, rows: int) -> None:
        if self.fd is not None:
            fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))

    # ---------------- grading
    def check(self) -> list[dict]:
        out = []
        for i, t in enumerate(self.lab["tasks"]):
            try:
                p = _run(["exec", "-i", self.name, "bash", "-s"], timeout=CHECK_TIMEOUT,
                         inp=CHECK_PRELUDE + "cd /home/student\n" + t["check"] + "\n")
                ok = p.returncode == 0
            except subprocess.TimeoutExpired:
                ok = False
            if ok:
                self.passed.add(i)
            out.append({"ok": ok, "explain": t.get("explain", "") if ok else ""})
        return out

    def hint(self, i: int) -> str:
        self.hints_used.add(i)
        return self.lab["tasks"][i].get("hint", "No hint for this one.")

    def public(self) -> dict:
        lab = self.lab
        return {"id": lab["id"], "title": lab["title"], "objective": lab["objective"],
                "intro": lab.get("intro", ""), "minutes": lab.get("minutes"),
                "editors": lab.get("editors", []), "editor": self.editor,
                "tasks": [{"prompt": t["prompt"], "has_hint": bool(t.get("hint"))} for t in lab["tasks"]],
                "passed": sorted(self.passed), "hints": sorted(self.hints_used)}

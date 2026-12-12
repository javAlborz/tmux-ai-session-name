#!/usr/bin/env python3
"""Pane-owned agent state and the shared window renderer.

Hooks update only their originating pane. Polling observes titles and optional
provider activity. Adapters may reconcile state from verified live metadata.
"""
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shlex
import signal
import subprocess
import sys
import time

def shell_join(args):
    return " ".join(shlex.quote(arg) for arg in args)

FIELDS = ["pane_id", "window_id", "pane_pid", "pane_dead", "pane_active", "pane_height", "window_active", "session_name",
          "@ai-pane-working", "@ai-pane-waiting", "@ai-pane-unread", "@ai-pane-attn",
          "@ai-pane-review-id", "@ai-pane-attn-prev", "@ai-pane-waiting-id", "@ai-pane-exited-title", "@ai-status-version",
          "@ai-working", "@ai-waiting", "@ai-unread", "@ai-attn", "@ai-pane-status", "pane_title"]


SHELLS = {"bash", "sh", "dash", "zsh", "fish", "ksh", "mksh"}
SHELL_OPTIONS = {"-i", "-l", "-il", "-li", "-f", "--interactive", "--login",
                 "--noprofile", "--norc", "--no-config", "--no-rcs"}


def pane_exited(row, proc=Path("/proc")):
    """Prove the pane is dead or back at an unoccupied foreground shell.

    Missing/unknown process information keeps existing status. In particular,
    a shell command/script, a suspended job and a background child are not an
    idle prompt. Check all shell threads and recheck identity before returning.
    """
    pid = row["pane_pid"]
    if not pid.isdigit():
        return False
    path = proc / pid
    if row["pane_dead"] == "1":
        return proc.is_dir() and not path.exists()
    try:
        if path.stat().st_uid != os.getuid():
            return False
        executable = (path / "exe").readlink()
        if executable.name not in SHELLS:
            return False
        command = (path / "cmdline").read_bytes()
        args = command.decode().rstrip("\0").split("\0")
        if Path(args[0]).name.lstrip("-") not in SHELLS or any(arg not in SHELL_OPTIONS for arg in args[1:]):
            return False

        def identity():
            raw = (path / "stat").read_text()
            fields = raw[raw.rindex(")") + 2:].split()
            return (raw[raw.index("(") + 1:raw.rindex(")")], fields[0],
                    fields[2], fields[4], fields[5], fields[19])

        before = identity()
        if before[0] not in SHELLS or before[1] != "S" or before[2] != pid or before[4] != pid or before[3] == "0":
            return False
        threads = list((path / "task").iterdir())
        if not threads or any((thread / "children").read_text().strip() for thread in threads):
            return False
        return (identity() == before and (path / "exe").readlink() == executable and
                (path / "cmdline").read_bytes() == command)
    except (OSError, ValueError, IndexError):
        return False


class Status:
    fields = FIELDS
    review_field = "@ai-pane-review-id"
    entrypoint = None

    def __init__(self, socket=""):
        socket = socket or os.environ.get("TMUX", "").split(",")[0] or "default"
        self.command = ["tmux", "-S" if "/" in socket else "-L", socket]
        self.socket = self.call("display-message", "-p", "#{socket_path}").strip()
        self.pid = self.call("display-message", "-p", "#{pid}").strip()
        key = hashlib.sha256(self.socket.encode()).hexdigest()[:20]
        runtime = Path(os.environ.get("XDG_RUNTIME_DIR", "/tmp"))
        self.lock_path = runtime / f"ai-status.{os.getuid()}.{key}.lock"
        self.tick_lock = os.environ.get("AI_SPINNER_TICK_LOCK", str(runtime / f"ai-tick.{os.getuid()}.{key}.lock"))
        self.changes = []

    def call(self, *args):
        return subprocess.run([*self.command, *args], check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=5).stdout

    def set(self, obj, key, value, pane=True):
        value = str(value)
        if obj.get(key, "") == value:
            return
        obj[key] = value
        if self.changes:
            self.changes.append(";")
        self.changes.extend(["set-option", "-p" if pane else "-w", "-t", obj["pane_id" if pane else "window_id"], key, value])

    def question_activity(self, row):
        return None

    def accept_event(self, row, event, payload):
        """Adapters may reject events from a superseded process or session."""
        return True

    def reconcile(self, row, event, payload):
        """Adapters may repair pane state from verified live provider metadata."""
        pass

    def permission_uses_dialog(self, payload):
        """Adapters select permission checks whose outcome is decided after the hook."""
        return os.environ.get("AI_STATUS_PERMISSION_UI") == "1"

    def review_visible(self, row, title):
        if not row.get(self.review_field) or "Action Required" in title:
            return False
        if title and 0x2800 <= ord(title[0]) <= 0x28ff:
            return False
        # A custom title can omit the attention indicator. Only inspect the
        # visible pane, and require both the selected option and the live footer.
        try:
            screen = self.call("capture-pane", "-p", "-J", "-t", row["pane_id"])
        except (OSError, subprocess.SubprocessError):
            return False
        return (screen.rstrip().endswith("Press enter to confirm or esc to cancel")
                and re.search(r"(?m)^ *› +[1-9]\d*\. \S", screen) is not None)

    def refresh(self, event="refresh", pane="", payload=None, frame=None):
        with self.lock_path.open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self._refresh(event, pane, payload or {}, frame)

    def exited_titles(self, panes):
        exited = {pane: row for pane, row in panes.items() if pane_exited(row)}
        if not exited:
            return {}
        # A process can set its final title and exit after the first pane snapshot.
        # Read all final titles in one tmux call after observing the process exits.
        titles = {}
        for line in self.call("list-panes", "-a", "-F", "#{pane_id}\t#{pane_pid}\t#{pane_title}").splitlines():
            fields = line.split("\t", 2)
            if len(fields) != 3:
                continue
            pane, pid, title = fields
            row = exited.get(pane)
            if row and row["pane_pid"] == pid and (title == row["pane_title"] or pane_exited(row)):
                titles[pane] = title
        return titles

    def _refresh(self, event, target, payload, frame):
        self.changes = []
        rows = self.call("list-panes", "-a", "-F", "\t".join("#{" + field + "}" for field in self.fields)).splitlines()
        panes = {}
        locations = {}
        windows = {}
        for line in rows:
            values = line.split("\t", len(self.fields) - 1)
            if len(values) != len(self.fields):
                continue
            row = dict(zip(self.fields, values))
            locations.setdefault(row["pane_id"], []).append(row)
            panes.setdefault(row["pane_id"], row)
            windows.setdefault(row["window_id"], row.copy())

        try:
            watch = int(self.call("show-option", "-gqv", "@ai-unread-watch-seconds").strip() or "120")
            if watch < 0:
                watch = 120
        except ValueError:
            watch = 120
        now = time.time()
        watched_sessions = set()
        for line in self.call("list-clients", "-F", "#{client_activity}\t#{client_session}").splitlines():
            activity, _, session = line.partition("\t")
            if activity.isdigit() and 0 <= now - int(activity) < watch:
                watched_sessions.add(session)

        def watching(pane):
            return any(r["pane_active"] == "1" and r["window_active"] == "1" and r["session_name"] in watched_sessions for r in locations[pane])

        # One-time upgrade of window flags to the active pane. Once migrated,
        # the window options below are outputs only, never shared agent state.
        for row in panes.values():
            if row["@ai-status-version"] != "2" and row["pane_active"] == "1":
                for flag in ("working", "waiting", "unread", "attn"):
                    if row[f"@ai-pane-{flag}"] == "" and row[f"@ai-{flag}"] == "1":
                        self.set(row, f"@ai-pane-{flag}", 1)
        for window in windows.values():
            self.set(window, "@ai-status-version", 2, pane=False)

        row = panes.get(target)
        applied_event = event if row and self.accept_event(row, event, payload) else "refresh"
        if row and applied_event != "refresh":
            if event in ("start", "waiting", "tool"):
                self.set(row, "@ai-pane-exited-title", "")
            call_id = str(payload.get("tool_use_id") or payload.get("tool_call_id") or payload.get("call_id") or "")
            review = row.get(self.review_field)
            if review and (event in ("start", "stop", "idle") or
                           (event == "tool" and (review == "*" or review == call_id))):
                self.set(row, self.review_field, "")
            if (event == "waiting" and payload.get("hook_event_name") == "PermissionRequest"
                    and self.permission_uses_dialog(payload)):
                self.set(row, self.review_field, call_id or "*")
            elif event == "start":
                for flag in ("waiting", "unread", "attn"):
                    self.set(row, f"@ai-pane-{flag}", 0)
                self.set(row, "@ai-pane-working", 1)
                self.set(row, "@ai-pane-waiting-id", "")
            elif event == "stop":
                self.set(row, "@ai-pane-working", 0)
                self.set(row, "@ai-pane-waiting", 0)
                self.set(row, "@ai-pane-waiting-id", "")
                self.set(row, "@ai-pane-unread", int(not watching(target)))
            elif event == "waiting":
                self.set(row, "@ai-pane-waiting", 1)
                self.set(row, "@ai-pane-waiting-id", call_id)
            elif event == "tool":
                waiting_id = row["@ai-pane-waiting-id"]
                if not waiting_id or call_id == waiting_id:
                    self.set(row, "@ai-pane-waiting", 0)
                    self.set(row, "@ai-pane-waiting-id", "")
                self.set(row, "@ai-pane-working", 1)
            elif event == "idle":
                for flag in ("working", "waiting", "unread", "attn"):
                    self.set(row, f"@ai-pane-{flag}", 0)
                self.set(row, "@ai-pane-waiting-id", "")
            elif event == "view":
                self.set(row, "@ai-pane-unread", 0)
                self.set(row, "@ai-pane-attn", 0)

        aggregate = {wid: dict(working=0, waiting=0, unread=0, attn=0) for wid in windows}
        exited_titles = self.exited_titles(panes)
        for pane, row in panes.items():
            self.reconcile(row, applied_event if pane == target else "refresh", payload if pane == target else {})
            title = exited_titles.get(pane, row["pane_title"])
            title_hash = hashlib.sha256(title.encode()).hexdigest()
            exited = pane in exited_titles
            if exited:
                self.set(row, self.review_field, "")
                for flag in ("working", "waiting", "attn", "attn-prev"):
                    self.set(row, f"@ai-pane-{flag}", 0)
                self.set(row, "@ai-pane-waiting-id", "")
                # Keep unread completion and the user's actual terminal title.
                # Suppress the abandoned title even during a later shell command.
                self.set(row, "@ai-pane-exited-title", title_hash)
            elif row["@ai-pane-exited-title"] and row["@ai-pane-exited-title"] != title_hash:
                self.set(row, "@ai-pane-exited-title", "")
            if exited or row["@ai-pane-exited-title"] == title_hash:
                title = ""
            attention = "Action Required" in title
            question_working = None
            if attention and row["@ai-pane-waiting"] != "1":
                question_working = self.question_activity(row)
                if question_working is not None:
                    attention = False
                    # Also remove attention latched by an older worker which
                    # mistook this optional question for a blocking request.
                    self.set(row, "@ai-pane-attn", 0)
            if attention and row["@ai-pane-attn-prev"] != "1" and not watching(pane):
                self.set(row, "@ai-pane-attn", 1)
            self.set(row, "@ai-pane-attn-prev", int(attention))
            braille = bool(title) and 0x2800 <= ord(title[0]) <= 0x28FF
            working = braille or row["@ai-pane-working"] == "1"
            if question_working is not None:
                working = question_working
            waiting = attention or row["@ai-pane-waiting"] == "1" or (
                not exited and self.review_visible(row, title))
            unread = row["@ai-pane-unread"] == "1"
            # Keep effective flags together, including the ones hidden by a
            # higher priority marker. Limit writes on fast animation ticks.
            stamp = int(now) // 5 * 5
            self.set(row, "@ai-pane-status",
                     f"1:{row['pane_pid']}:{stamp}:{int(waiting)}{int(working)}{int(unread)}")
            state = aggregate[row["window_id"]]
            state["working"] |= int(working)
            state["waiting"] |= int(waiting)
            state["unread"] |= int(unread)
            state["attn"] |= int(row["@ai-pane-attn"] == "1")
        for wid, state in aggregate.items():
            for flag, value in state.items():
                self.set(windows[wid], f"@ai-{flag}", value, pane=False)
        state_changed = bool(self.changes)
        if frame is not None:
            if self.changes:
                self.changes.append(";")
            self.changes.extend(["set-option", "-g", "@spin-frame", frame])
        if self.changes:
            self.call(*self.changes)
        trace = os.environ.get("AI_SPINNER_TICK_TRACE") or os.environ.get("AI_MARKER_TRACE") or os.environ.get("AI_WAITING_TRACE")
        default_trace = Path.home() / ".tmux/ai-waiting-trace.log"
        if not trace and default_trace.is_file():
            trace = str(default_trace)
        if trace and (event != "refresh" or state_changed):
            with open(trace, "a") as file:
                file.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} pane={target} event={event}\n")

    def install(self):
        script = str(Path(self.entrypoint or __file__).with_name("ai-spinner-tick.sh"))
        launch = shell_join([script, self.socket])
        spawn = "run-shell -b " + shlex.quote(f"setsid -f {launch} </dev/null >/dev/null 2>&1")
        for hook in ("client-attached", "session-created", "after-new-window"):
            for line in self.call("show-hooks", "-g", hook).splitlines():
                entry = line.split(" ", 1)[0]
                if script in line and entry != f"{hook}[93]":
                    self.call("set-hook", "-gu", entry)
            self.call("set-hook", "-g", f"{hook}[93]", spawn)
        view = "run-shell -b " + shlex.quote(shell_join([script, "--view", "#{pane_id}", self.socket]))
        for hook in ("after-select-window", "after-select-pane", "session-window-changed", "client-focus-in", "client-session-changed"):
            self.call("set-hook", "-g", f"{hook}[91]", view)
        subprocess.Popen([script, self.socket], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)

    def tick(self):
        with open(self.tick_lock, "a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return
            self.call("set-option", "-g", "@ai-status-worker-pid", str(os.getpid()))
            i = 0
            while (self.call("display-message", "-p", "#{pid}").strip() == self.pid
                   and self.call("show-option", "-gqv", "@ai-session-enabled").strip() != "0"):
                self.refresh(frame="◐◓◑◒"[i % 4])
                i += 1
                try:
                    interval = float(self.call("show-option", "-gqv", "@ai-spinner-interval").strip() or "0.2")
                    if not math.isfinite(interval) or interval <= 0:
                        interval = 0.2
                except ValueError:
                    interval = 0.2
                time.sleep(interval)

    def restart(self):
        worker = self.call("show-option", "-gqv", "@ai-status-worker-pid").strip()
        if worker.isdigit():
            try:
                args = Path(f"/proc/{worker}/cmdline").read_bytes().decode().split("\0")
                if len(args) > 3 and Path(args[1]).resolve() == Path(self.entrypoint or __file__).resolve() and args[2] == "tick":
                    requested = args[3] or "default"
                    if requested in (self.socket, Path(self.socket).name):
                        os.kill(int(worker), signal.SIGTERM)
                        # Wait for the lock, not a guessed process shutdown delay.
                        with open(self.tick_lock, "a") as lock:
                            fcntl.flock(lock, fcntl.LOCK_EX)
            except (OSError, UnicodeError):
                pass
        self.install()


def main(status_class=Status):
    event = sys.argv[1]
    target = os.environ.get("TMUX_PANE", "")
    socket = ""
    if event in ("tick", "install", "restart"):
        socket = sys.argv[2] if len(sys.argv) > 2 else ""
    elif event == "view":
        target = sys.argv[2] if len(sys.argv) > 2 else target
        socket = sys.argv[3] if len(sys.argv) > 3 else ""
    elif event != "refresh" and not target:
        return
    payload = {}
    if event in ("start", "stop", "idle", "waiting", "tool") and not sys.stdin.isatty():
        try:
            value = json.load(sys.stdin)
            if isinstance(value, dict):
                payload = value
        except (ValueError, OSError):
            pass
    if event == "waiting" and payload.get("notification_type") == "idle_prompt":
        return
    status = status_class(socket)
    if event == "install":
        status.install()
    elif event == "restart":
        status.restart()
    elif event == "tick":
        status.tick()
    else:
        status.refresh(event, target, payload)


if __name__ == "__main__":
    try:
        main()
    except (OSError, subprocess.SubprocessError):
        # Closing a pane/server must not turn an agent hook into a failed tool.
        pass

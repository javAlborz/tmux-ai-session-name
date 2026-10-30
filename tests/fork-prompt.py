#!/usr/bin/env python3
"""Exercise the real tmux popup and launch boundary with inert agent fixtures."""
import json
import fcntl
import os
from pathlib import Path
import pty
import select
import shutil
import shlex
import signal
import struct
import subprocess
import tempfile
import termios
import time

plugin = Path(__file__).resolve().parents[1]
tmux = shutil.which("tmux")
socket = f"agent-fork-prompt-test-{os.getpid()}"
env = dict(os.environ, TERM="xterm-256color")
env.pop("TMUX", None)

with tempfile.TemporaryDirectory(prefix="agent-fork-prompt-") as tmp:
    root = Path(tmp)
    bindir = root / "bin"
    bindir.mkdir()
    standin = root / "standin"
    standin.mkdir()
    shutil.copy("/usr/bin/sleep", standin / "claude")
    log = root / "argv.json"
    (bindir / "claude").write_text(
        "#!/usr/bin/python3\nimport json,sys,time\n"
        f"open({str(log)!r},'w').write(json.dumps(sys.argv[1:]))\ntime.sleep(30)\n"
    )
    (bindir / "claude").chmod(0o755)
    failure = root / "fail-command"
    (bindir / "tmux").write_text(
        "#!/usr/bin/python3\nimport os,sys\nfrom pathlib import Path\n"
        f"failure=Path({str(failure)!r})\n"
        "if failure.exists() and sys.argv[1] == failure.read_text():\n"
        "    print('simulated tmux failure', file=sys.stderr)\n    sys.exit(1)\n"
        f"os.execv({tmux!r}, [{tmux!r}, '-L', {socket!r}] + sys.argv[1:])\n"
    )
    (bindir / "tmux").chmod(0o755)
    env["PATH"] = str(bindir) + ":" + env["PATH"]

    def t(*args):
        return subprocess.run([tmux, "-L", socket, *args], env=env,
                              text=True, capture_output=True, check=True).stdout.strip()

    client = None
    master = None
    helper = None

    def drain():
        data = b""
        while select.select([master], [], [], 0)[0]:
            data += os.read(master, 65536)
        return data

    def wait_for(probe, label):
        deadline = time.monotonic() + 5
        seen = b""
        while time.monotonic() < deadline:
            seen += drain()
            if probe(seen):
                return seen
            time.sleep(0.02)
        raise AssertionError(label + ": " + repr(seen[-500:]))

    def resize(width, height):
        fcntl.ioctl(master, termios.TIOCSWINSZ, struct.pack("HHHH", height, width, 0, 0))
        # Popen shares the test's session rather than owning this PTY, so
        # explicitly deliver the resize signal a real terminal would send.
        client.send_signal(signal.SIGWINCH)
        wait_for(lambda _: t("list-clients", "-F", "#{client_width}x#{client_height}") == f"{width}x{height}",
                 "client did not resize")

    try:
        t("-f", "/dev/null", "new-session", "-d", "-s", "probe", "-c", tmp,
          str(standin / "claude") + " 120")
        t("set", "-g", "default-shell", "/bin/bash")
        window = t("list-windows", "-F", "#{window_id}")
        source = t("list-panes", "-t", window, "-F", "#{pane_id}:#{pane_pid}")
        binding = shlex.join([str(plugin / "scripts/agent-fork.sh"), "#{window_id}"])
        t("bind-key", "B", "run-shell", binding)
        master, slave = pty.openpty()
        # A real sized terminal is required for display-popup.
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 120, 0, 0))
        client = subprocess.Popen([tmux, "-L", socket, "attach", "-t", "probe"],
                                  env=env, stdin=slave, stdout=slave, stderr=slave)
        os.close(slave)
        wait_for(lambda _: bool(t("list-clients")), "client did not attach")
        cases = [
            (120, 30, "audit $(printf EXPANDED)", False),
            (120, 30, "Bob's \"branch\"; $USER `printf nope`", False),
            (120, 30, "", False),
            (56, 25, "mobile branch", True),
            (56, 25, "Bob's \"branch\"; $USER `printf nope`", False),
            (56, 25, "", False),
            (56, 25, False, False),  # Ctrl+C
            (40, 12, "small branch", False),
            (56, 4, "short branch", False),
        ]
        for width, height, name, via_key in cases:
            log.unlink(missing_ok=True)
            t("select-window", "-t", window)
            resize(width, height)
            drain()
            if via_key:
                # Exercise the actual prefix+B event, including tmux's
                # synchronous run-shell binding, at the reported phone size.
                os.write(master, b"\x02B")
                helper = None
            else:
                helper = subprocess.Popen(["bash", str(plugin / "scripts/agent-fork.sh"), window],
                                          env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            wait_for(lambda seen: b"empty to cancel" in seen, f"popup missing at {width}x{height}")
            keys = b"\x03" if name is False else name.encode() + b"\r"
            os.write(master, keys)
            if helper is not None:
                wait_for(lambda _: helper.poll() is not None, "popup did not close")
                _, stderr = helper.communicate(timeout=5)
                assert helper.returncode == 0, stderr
                helper = None
            if name:
                wait_for(lambda _: log.exists() and log.stat().st_size, "fork did not launch")
                actual = json.loads(log.read_text())
                assert actual == ["--resume", "--fork-session", "-n", name], actual
                windows = t("list-windows", "-F", "#{window_id}").splitlines()
                assert len(windows) == 2 and window in windows, windows
                fork_window = next(w for w in windows if w != window)
                t("kill-window", "-t", fork_window)
                print(f"ok - {width}x{height} {'prefix+B' if via_key else 'popup'} launches literal branch name:", repr(name))
            else:
                assert not log.exists(), "empty name launched an agent"
                assert t("list-windows", "-F", "#{window_id}") == window
                print(f"ok - {width}x{height} cancellation {keys!r} launches no agent")
            assert t("list-panes", "-t", window, "-F", "#{pane_id}:#{pane_pid}") == source
        assert "agent-fork:" not in t("show-messages"), "ordinary cancellation displayed an error"

        # Real status messages must survive failures at both launch boundaries.
        resize(120, 30)
        for command, marker in [("display-popup", b"branch prompt failed"), ("new-window", b"branch window failed")]:
            log.unlink(missing_ok=True)
            failure.write_text(command)
            drain()
            helper = subprocess.Popen(["bash", str(plugin / "scripts/agent-fork.sh"), window],
                                      env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            if command == "new-window":
                wait_for(lambda seen: b"empty to cancel" in seen, "error fixture popup missing")
                os.write(master, b"branch\r")
            wait_for(lambda seen: marker in seen, "failure not visible on the terminal")
            helper.communicate(timeout=5)
            helper = None
            assert not log.exists(), "failed launch reached the agent"
            assert t("list-windows", "-F", "#{window_id}") == window
            failure.unlink()
            print("ok -", command, "failure is visible and leaves the source alone")

        resize(56, 2)
        drain()
        helper = subprocess.Popen(["bash", str(plugin / "scripts/agent-fork.sh"), window],
                                  env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        wait_for(lambda seen: b"terminal too small" in seen, "tiny terminal error not visible")
        helper.communicate(timeout=5)
        assert helper.returncode == 1
        helper = None
        assert not log.exists()
        assert t("list-panes", "-t", window, "-F", "#{pane_id}:#{pane_pid}") == source
        print("ok - terminal too short for a bordered popup reports the problem")
    finally:
        subprocess.run([tmux, "-L", socket, "kill-server"], env=env, capture_output=True)
        if helper is not None:
            helper.communicate(timeout=5)
        if client is not None:
            client.wait(timeout=5)
        if master is not None:
            os.close(master)

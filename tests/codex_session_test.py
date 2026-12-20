#!/usr/bin/env python3
"""Codex session discovery helpers, using only a throwaway HOME and fake process data."""
import json, os, re, shlex, shutil, socket, subprocess, sys, tempfile, time
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SOURCE = open(os.path.join(ROOT, "stackwatch"), encoding="utf-8").read()
match = re.search(r"CLAUDE_SESSIONS = r'''(.*?)\n'''", SOURCE, re.S)
if not match:
    raise SystemExit("FAIL: embedded server session finder not found")
ns = {"__name__": "codex_discovery_test"}
exec(compile(match.group(1), "stackwatch:CLAUDE_SESSIONS", "exec"), ns)


def check(value, message):
    if not value:
        raise SystemExit("FAIL: " + message)
    print("  ok", message)


interactive = {"tty": "ttys001", "comm": "codex", "args": "codex", "ppid": 1, "secs": 9}
exec_task = {"tty": "ttys002", "comm": "codex", "args": "codex exec summarize", "ppid": 1, "secs": 8}
app_server = {"tty": "ttys003", "comm": "codex", "args": "codex app-server", "ppid": 1, "secs": 7}
mcp = {"tty": "ttys004", "comm": "codex", "args": "codex mcp-server", "ppid": 1, "secs": 6}
child = {"tty": "ttys005", "comm": "codex", "args": "codex", "ppid": 101, "secs": 5}
node_cli = {"tty": "ttys006", "comm": "node", "args": "node /opt/@openai/codex/bin/codex.js", "ppid": 1, "secs": 4}
no_tty = {"tty": "", "comm": "codex", "args": "codex", "ppid": 1, "secs": 3}
exec_no_tty = {"tty": "", "comm": "codex", "args": "codex -C /work e summarize", "ppid": 1, "secs": 2}
resume_id = "12345678-abcd-1234-abcd-123456789abc"
resume = {"tty": "ttys008", "comm": "codex", "args": "codex -C /work resume " + resume_id, "ppid": 1, "secs": 2}
wrapper = {"tty": "ttys009", "comm": "node", "args": "node /opt/@openai/codex/bin/codex.js", "ppid": 1, "secs": 2}
native_child = {"tty": "ttys009", "comm": "codex", "args": "codex", "ppid": 109, "secs": 1}

check(ns["codex_process"](interactive) == "interactive", "interactive Codex TTY is eligible")
check(ns["codex_process"](exec_task) == "exec", "Codex exec is classified as a task")
check(ns["codex_process"](exec_no_tty) == "exec", "Codex exec remains visible without a tty")
check(ns["codex_process"](app_server) is None and ns["codex_process"](mcp) is None,
      "app-server and MCP processes are excluded")
check(ns["codex_process"](no_tty) is None, "Codex without a tty is excluded")

with tempfile.TemporaryDirectory(prefix="sw-codex-") as temp:
    home = os.path.join(temp, "home")
    codex_home = os.path.join(temp, "custom-codex-home")
    sessions = os.path.join(codex_home, "sessions", "2026", "12", "20")
    os.makedirs(sessions)
    rollout = os.path.join(sessions, "rollout-2026-12-20-12345678-abcd-1234-abcd-123456789abc.jsonl")
    outside_rollout = os.path.join(temp, "outside-rollout.jsonl")
    with open(rollout, "w", encoding="utf-8") as fh:
        fh.write("this deliberately is not parsed as session data\n")
    procs = {101: interactive, 102: exec_task, 103: app_server, 104: mcp,
             105: dict(child, ppid=101), 106: node_cli, 107: no_tty, 108: resume,
             109: wrapper, 110: native_child}
    real_listdir, real_readlink = os.listdir, os.readlink
    real_realpath = os.path.realpath

    def listdir(path):
        if path.startswith("/proc/") and path.endswith("/fd"):
            return ["3"] if path in ("/proc/101/fd", "/proc/102/fd", "/proc/106/fd", "/proc/110/fd") else []
        return real_listdir(path)

    def readlink(path):
        if path == "/proc/101/fd/3":
            return rollout
        if path == "/proc/102/fd/3":
            return rollout
        if path == "/proc/106/fd/3":
            return outside_rollout
        if path == "/proc/110/fd/3":
            return rollout
        return real_readlink(path)

    def guarded_realpath(path, *args, **kwargs):
        if path == outside_rollout:
            raise AssertionError("outside rollout path must be rejected lexically")
        return real_realpath(path, *args, **kwargs)

    with patch.dict(os.environ, {"HOME": home, "CODEX_HOME": codex_home}), \
         patch.object(ns["os"], "listdir", listdir), patch.object(ns["os"], "readlink", readlink), \
         patch.object(ns["os"].path, "realpath", guarded_realpath), \
         patch.dict(ns, {"codex_processes": lambda: procs, "process_cwd": lambda pid: "/work/project",
                         "process_start": lambda pid: "start-%d" % pid}):
        rows = ns["codex_sessions"]()

    by_pid = {row["pid"]: row for row in rows}
    check(set(by_pid) == {101, 102, 106, 108, 110}, "only top-level interactive and exec Codex processes are listed")
    check(by_pid[101]["tool"] == "codex" and not by_pid[101]["session_id"],
          "rollout filenames are not exposed as session identifiers")
    check(by_pid[101]["last"] == int(os.path.getmtime(rollout)), "rollout mtime comes from an open file path")
    check(by_pid[102]["kind"] == "exec" and by_pid[102]["status"] == "busy" and not by_pid[102]["control"],
          "exec is a running task with controls disabled")
    check(by_pid[106]["last"] == 0 and not by_pid[106]["session_id"],
          "a rollout outside the isolated Codex sessions directory is ignored")
    check(109 not in by_pid and by_pid[110]["tool"] == "codex",
          "native Codex child is preferred to its Node wrapper")
    check(by_pid[108]["session_id"] == resume_id and by_pid[108]["last"] == int(os.path.getmtime(rollout)),
          "resume UUID matches only its rollout path without reading content")

print("all Codex session discovery checks passed")

if shutil.which("tmux"):
    temp = tempfile.mkdtemp(prefix="sw-cdx-", dir="/tmp")
    home = os.path.join(temp, "home")
    project = os.path.join(home, "project")
    codex_home = os.path.join(temp, "custom-codex-home")
    sessions = os.path.join(codex_home, "sessions", "2026", "12", "20")
    os.makedirs(project)
    os.makedirs(sessions)
    socket_dir = os.path.join(temp, "tmux-%d" % os.getuid())
    os.makedirs(socket_dir)
    sock = os.path.join(socket_dir, "default")
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
            probe.bind(os.path.join(socket_dir, "can-bind"))
    except PermissionError:
        shutil.rmtree(temp, ignore_errors=True)
        print("SKIP: sandbox disallows binding the private tmux fixture socket")
        raise SystemExit(0)
    tmux_bin = shutil.which("tmux")
    rollout = os.path.join(sessions, "rollout-2026-12-20-fixture.jsonl")
    open(rollout, "w").write("not read by the finder\n")
    fake = os.path.join(temp, "fake_codex.py")
    got = os.path.join(temp, "delivered")
    open(fake, "w").write(r'''
import os, sys, time, tty
rollout, pidfile, label, got = sys.argv[1:5]
held = open(rollout, 'a')
if label != 'ready':
    open(pidfile, 'w').write('%d|%s' % (os.getpid(), time.time()))
    while True: time.sleep(1)

tty.setraw(0)
def draw(draft):
    rule = '\u2500' * 80
    row = 29 if draft else 28
    text = draft or '\x1b[2mAsk Codex to do anything\x1b[0m'
    screen = ('\x1b[2J\x1b[?2004h\x1b[%d;1H' % (row - 1) + rule + '\x1b[%d;1H\x1b[1m\u203a\x1b[22m ' % row + text
              + '\x1b[%d;1H' % (row + 1) + rule + ('' if draft else '\x1b[30;1H  ? for shortcuts')
              + '\x1b[%d;%dH\x1b[?25h' % (row, 3 + len(draft)))
    os.write(1, screen.encode('utf-8'))

draw('')
open(pidfile, 'w').write('%d|%s' % (os.getpid(), time.time()))
pending = b''
draft = ''
while True:
    data = os.read(0, 4096)
    if not data:
        break
    pending += data
    if pending.startswith(b'\x1b[200~') and b'\x1b[201~' in pending:
        text, pending = pending[6:].split(b'\x1b[201~', 1)
        draft = text.decode('utf-8')
        draw(draft)
    if pending == b'\r' and draft:
        open(got, 'w').write(draft)
        pending, draft = b'', ''
        draw('')
''')
    env = {k: v for k, v in os.environ.items() if k not in ("TMUX", "TMUX_PANE", "CLAUDE_CONFIG_DIR", "CODEX_HOME")}
    env.update(HOME=home, CODEX_HOME=codex_home, TMUX_TMPDIR=temp, NO_COLOR="1")

    def tmux(*args):
        return subprocess.run([tmux_bin, "-f", "/dev/null", "-u", "-S", sock] + list(args), env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=10)

    server_started = False
    background = None
    try:
        entries = []
        for name, label, argv in (("codex-active", "ready", "codex"),
                                  ("codex-exec", "task", "codex exec summarize")):
            pidfile = os.path.join(temp, name + ".pid")
            command = " ".join(shlex.quote(x) for x in (sys.executable, fake, rollout, pidfile, label, got))
            result = tmux("new-session", "-d", "-s", name, "-x", "100", "-y", "30", "-c", project, command)
            if result.returncode:
                raise SystemExit("FAIL: could not create private tmux Codex fixture: " + result.stderr.strip())
            server_started = True
            deadline = time.time() + 10
            while time.time() < deadline and not os.path.exists(pidfile):
                time.sleep(0.05)
            if not os.path.exists(pidfile):
                raise SystemExit("FAIL: fake Codex did not start in private tmux")
            pid, started = open(pidfile).read().split("|", 1)
            pid = int(pid)
            pane = tmux("list-panes", "-t", name, "-F", "#{pane_tty}")
            if pane.returncode or not pane.stdout.strip():
                raise SystemExit("FAIL: no private tmux pane for fake Codex")
            tty = pane.stdout.strip().splitlines()[0].replace("/dev/", "", 1)
            entries.append((pid, {"ppid": 1, "tty": tty, "stat": "Ss+",
                                  "secs": int(time.time() - float(started)), "comm": "codex", "args": argv}))
        background_pidfile = os.path.join(temp, "codex-exec-background.pid")
        background = subprocess.Popen([sys.executable, fake, rollout, background_pidfile, "background", got], cwd=project,
                                      env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.time() + 10
        while time.time() < deadline and not os.path.exists(background_pidfile):
            time.sleep(0.05)
        if not os.path.exists(background_pidfile):
            raise SystemExit("FAIL: no-tty fake Codex exec did not start")
        background_pid, started = open(background_pidfile).read().split("|", 1)
        background_pid = int(background_pid)
        entries.append((background_pid, {"ppid": 1, "tty": "", "stat": "S", "secs": int(time.time() - float(started)),
                                         "comm": "codex", "args": "codex exec background task"}))
        procs = dict(entries)
        server_pid = int(tmux("display-message", "-p", "-t", "codex-active", "#{pid}").stdout.strip())
        procs[server_pid] = {"ppid": 1, "tty": "", "stat": "Ss", "secs": 1, "comm": "tmux: server",
                             "args": "tmux -f /dev/null -u -S " + sock}
        fixture_processes = {"processes": lambda: procs, "process_start": lambda pid: "fixture-%d" % pid}
        with patch.dict(os.environ, env, clear=True), patch.dict(ns, fixture_processes):
            rows, targets = ns["scan"]()
        found = {row["pid"]: row for row in rows if row.get("tool") == "codex"}
        active = next(row for row in found.values() if row["kind"] == "interactive")
        task = next(row for row in found.values() if row["pid"] == background_pid)
        pane_task = next(row for row in found.values() if row["kind"] == "exec" and row["pid"] != background_pid)
        check(os.path.realpath(active["cwd"]) == os.path.realpath(project) and 0 <= active["secs"] < 60,
              "private tmux discovery returns the active Codex cwd and process runtime")
        check(active["tmux"]["session"] == "codex-active" and active["status"] == "idle",
              "active Codex row maps to its private tmux pane")
        check(pane_task["tmux"]["session"] == "codex-exec" and not pane_task["control"],
              "tmux Codex exec is listed without controls")
        check(task["kind"] == "exec" and task["tmux"] is None and not task["control"],
              "Codex exec without a tty remains listed without controls")
        wire = json.loads(json.dumps(rows))
        check(sum(1 for row in wire if row.get("tool") == "codex") == 3,
              "Codex discovery rows remain JSON probe compatible")
        with patch.dict(os.environ, env, clear=True), patch.dict(ns, fixture_processes):
            req = {"action": "check", "pid": active["pid"], "start": active["start"], "tool": "codex",
                   "session_id": "", "pane": active["tmux"]["pane"], "text": "confirm this example;"}
            review = ns["message"](req)
            check(review["ok"] and not os.path.exists(got), "Codex review sends no input")
            sent = ns["message"](dict(req, action="send"))
            deadline = time.time() + 5
            while sent["sent"] and time.time() < deadline and not os.path.exists(got):
                time.sleep(.05)
            check(sent["sent"] and open(got).read() == req["text"], "confirm submits the exact text in private tmux")
    finally:
        if background is not None:
            background.terminate()
            background.wait()
        if server_started:
            tmux("kill-server")
        shutil.rmtree(temp, ignore_errors=True)

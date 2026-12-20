#!/usr/bin/env python3
"""Claude session listing and messaging, against a fake `claude` in a private tmux server.

Throwaway HOME and TMUX_TMPDIR; your own tmux and Claude sessions are never touched.
Usage: python3 tests/session_test.py
"""
import json, os, shutil, socket, subprocess, sys, tempfile, time, urllib.error, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
SW = os.path.join(os.path.dirname(HERE), "stackwatch")
if not shutil.which("tmux"):
    raise SystemExit("FAIL: tmux is required for the private session test")
tmp = os.path.realpath(tempfile.mkdtemp(prefix="sws-", dir="/tmp"))  # short: socket paths are limited to ~100 characters
try:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
        probe.bind(os.path.join(tmp, "can-bind"))
except PermissionError:
    shutil.rmtree(tmp, ignore_errors=True)
    print("SKIP: sandbox disallows binding the private tmux fixture socket")
    raise SystemExit(0)
home, got, reg = os.path.join(tmp, "h"), os.path.join(tmp, "got"), os.path.join(tmp, "h", ".claude", "sessions")
os.makedirs(reg)
os.makedirs(os.path.join(home, ".config", "stackwatch"))
os.makedirs(os.path.join(home, "proj"))
open(got, "w").close()
bindir = os.path.join(tmp, "bin")
os.makedirs(bindir)
start_log = os.path.join(tmp, "started")
claude = os.path.join(bindir, "claude")
open(claude, "w").write("#!%s\nimport os, sys, time\nopen(os.environ['SW_START_LOG'], 'w').write(os.getcwd())\nprint('fake claude ready', flush=True)\nwhile True: time.sleep(1)\n" % sys.executable)
os.chmod(claude, 0o755)
env = {k: v for k, v in os.environ.items() if k not in ("TMUX", "TMUX_PANE", "CLAUDE_CONFIG_DIR", "STACKWATCH_CONFIG", "STACKWATCH_STATE")}
env.update(HOME=home, TMUX_TMPDIR=tmp, NO_COLOR="1", XDG_CONFIG_HOME=home + "/.config", XDG_CACHE_HOME=home + "/.cache",
           NO_PROXY="127.0.0.1", no_proxy="127.0.0.1", SW_START_LOG=start_log,
           PATH=bindir + os.pathsep + os.environ.get("PATH", ""))
try:
    subprocess.run(["ps", "-u", str(os.getuid()), "-o", "pid=,ppid=,tty=,stat=,etime=,comm="],
                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)
except PermissionError:
    # Native ps is blocked in some app sandboxes. Expose only the two fake
    # sessions created below, using real private-tmux pane metadata.
    ps_fixture = os.path.join(bindir, "ps")
    fixture = """#!__PYTHON__
import json, os, subprocess, sys
REG = __REG__
TMUX = __TMUX__
SOCK = os.path.join(os.environ["TMUX_TMPDIR"], "tmux-%d" % os.getuid(), "default")
PANES = {}
p = subprocess.run([TMUX, "-u", "-S", SOCK, "list-panes", "-a", "-F",
                    "#{session_name}|#{pane_tty}"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
for line in p.stdout.splitlines():
    f = line.split("|", 1)
    if len(f) == 2:
        PANES[f[0]] = f[1].replace("/dev/", "", 1)
BY_ID = {"sess-one": "work", "sess-two": "draft"}
print("99999999 1 ? Ss 00:10 tmux tmux -S " + SOCK)
for filename in os.listdir(REG):
    try:
        d = json.load(open(os.path.join(REG, filename)))
        pane = PANES.get(BY_ID.get(d.get("sessionId")))
        if pane:
            print("%d 1 %s Ss+ 00:10 claude" % (int(d["pid"]), pane))
    except Exception:
        pass
"""
    fixture = fixture.replace("__PYTHON__", sys.executable).replace("__REG__", repr(reg)).replace(
        "__TMUX__", repr(shutil.which("tmux")))
    open(ps_fixture, "w").write(fixture)
    os.chmod(ps_fixture, 0o755)
open(os.path.join(home, ".config", "stackwatch", "config.ini"), "w").write(
    "[general]\ninterval = 600\nnotify_macos = false\n[cluster:box.example]\nhost = local\nscheduler = none\n[azure]\nenabled = false\n")
FAKE = os.path.join(tmp, "fake.py")
open(FAKE, "w").write(r'''
import json, os, sys, time
reg, got, sid, draft = sys.argv[1:5]
pid = os.getpid()
try:
    start = open("/proc/%d/stat" % pid).read().rsplit(")", 1)[1].split()[19]
except OSError:
    start = "Sat Dec 19 09:48:37 2026"
t = int(time.time() * 1000)
sys.stdout.write("\u276f 1. an old message\n\n\u276f\xa0" + (draft or "\x1b[2mTry something\x1b[0m\r\u276f\xa0")); sys.stdout.flush()
rec = {"pid": pid, "sessionId": sid, "cwd": os.getcwd(), "startedAt": t - 7200000, "procStart": start, "name": "Fake " + sid,
       "kind": "interactive", "status": "idle", "statusUpdatedAt": t - 600000}
with open(os.path.join(reg, "%d.tmp" % pid), "w") as fh:
    json.dump(rec, fh)
os.rename(os.path.join(reg, "%d.tmp" % pid), os.path.join(reg, "%d.json" % pid))
for line in sys.stdin:
    with open(got, "a") as fh:
        fh.write(line)
    sys.stdout.write("\u276f\xa0"); sys.stdout.flush()
''')
passed = 0


def check(cond, what):
    global passed
    if not cond:
        raise SystemExit("FAIL: " + what)
    passed += 1
    print("  ok", what)


def until(f, what):
    end = time.time() + 15
    while time.time() < end:
        v = f()
        if v:
            return v
        time.sleep(0.05)
    raise SystemExit("FAIL: timed out waiting for " + what)


def tmux(*a):
    return subprocess.run(["tmux", "-u"] + list(a), env=env, capture_output=True, text=True).stdout


def session_names():
    return tmux("list-sessions", "-F", "#{session_name}").splitlines()


def sw(*a, stdin=""):
    p = subprocess.run([sys.executable, SW] + list(a), env=env, input=stdin, capture_output=True, text=True, timeout=60)
    return p.returncode, p.stdout + p.stderr


def rows():
    r = json.loads(sw("sessions", "--json")[1])["box.example"]
    return {x["session_id"]: x for x in r["sessions"] if x["session_id"]}  # leave out real ones on this machine


def record(sid, **kw):
    for f in os.listdir(reg):
        d = json.load(open(os.path.join(reg, f)))
        if d["sessionId"] == sid:
            d.update(kw)
            open(os.path.join(reg, f), "w").write(json.dumps(d))


def start(name, sid, draft=""):
    cmd = " ".join(f"'{x}'" for x in (sys.executable, FAKE, reg, got, sid, draft))
    tmux("-f", "/dev/null", "new-session", "-d", "-s", name, "-x", "100", "-y", "30", "-c", os.path.join(home, "proj"), cmd)


srv = None
try:
    start("work", "sess-one")
    start("draft", "sess-two", "half a thought")
    json.dump({"pid": 999999, "sessionId": "dead", "cwd": "/x", "startedAt": 1, "status": "idle"}, open(os.path.join(reg, "999999.json"), "w"))
    until(lambda: len(os.listdir(reg)) == 3, "the fake sessions")
    until(lambda: "half a thought" in tmux("capture-pane", "-p", "-t", "draft"), "the draft")

    print("listing")
    rs = rows()
    one = rs.get("sess-one") or {}
    check(set(rs) == {"sess-one", "sess-two"}, "live sessions listed, ended ones left out")
    check(one["cwd"].endswith("/proj") and one["tmux"]["session"] == "work" and one["status"] == "idle" and not one["why"],
          "folder, tmux session and state")
    check(0 <= one["secs"] < 60 and 590 <= time.time() - one["last"] <= 700, "run time from the process, last activity from Claude")
    code, out = sw("status")
    check("AI sessions" in out and "Claude Code" in out and "waiting for input" in out and "tmux work:0.0" in out,
          "shown in the terminal view")

    print("sending from the terminal")
    code, out = sw("send", "box", "work", "hello", "--dry-run")
    check(code == 0 and "nothing was typed" in out, "dry run checks only; a cluster can be named by its first letters")
    check(sw("send", "box", "work", "hello")[0] == 1 and sw("send", "box", "work", "hello", stdin="n\n")[0] == 1, "no answer or 'n' sends nothing")
    check(open(got).read() == "" and "hello" not in tmux("capture-pane", "-p", "-t", "work"), "and nothing was typed so far")
    msg = "-l first $(touch x) `id` 'q' \"w\";\nsecond ünï ❤;"
    code, out = sw("send", "box", "work", msg, stdin="y\n")
    check(code == 0 and until(lambda: open(got).read().count("\n") >= 2 and open(got).read(), "the message") == msg + "\n",
          "after 'y' the exact text arrives: quotes, $(), line break, leading -, trailing ;")
    check("half a thought" in (tmux("capture-pane", "-p", "-t", "draft")), "the other session is untouched")
    code, out = sw("remote", "box", "work", stdin="n\n")
    check(code == 1 and "not sent" in out, "remote-control uses the same confirmation")
    code, out = sw("remote", "box", "work", stdin="y\n")
    check(code == 0 and open(got).read().endswith("/remote-control\n"), "remote sends exactly /remote-control through send")

    print("starting Claude")
    marker, format_marker = os.path.join(tmp, "shell-pwned"), os.path.join(tmp, "format-pwned")
    odd_dir = os.path.join(home, "proj $(touch " + marker + ") #(touch " + format_marker + ") with space;")
    os.makedirs(odd_dir)
    code, out = sw("start", "box", odd_dir, "--name", "started-1", "--dry-run")
    check(code == 0 and "dry run: nothing was started" in out and "started-1" not in session_names(),
          "start dry run checks without creating a tmux session")
    check(sw("start", "box", odd_dir, "--name", "not a valid name", "--dry-run")[0] == 1,
          "invalid tmux names are rejected")
    check("directory does not exist" in sw("start", "box", os.path.join(home, "missing"), "--name", "missing",
                                            "--dry-run")[1],
          "the requested directory must exist on the server")
    check(sw("start", "box", odd_dir, "--name", "started-1")[0] == 1 and "started-1" not in session_names(),
          "start needs an explicit confirmation")
    code, out = sw("start", "box", odd_dir, "--name", "started-1", stdin="y\n")
    check(code == 0 and "started detached tmux session started-1" in out
          and until(lambda: os.path.exists(start_log), "Claude to start") and open(start_log).read() == odd_dir
          and "started-1" in session_names() and not os.path.exists(marker) and not os.path.exists(format_marker),
          "confirmed start launches in the exact directory, treating its path as data")
    check("already in use" in sw("start", "box", odd_dir, "--name", "started-1", "--dry-run")[1],
          "an existing tmux name is rejected")

    print("refusals")
    refused = lambda who, why: (lambda r: r[0] == 1 and why in r[1])(sw("send", "box", who, "hi", stdin="y\n"))
    check(refused("draft", "unsent draft"), "a session with a half-written message")
    record("sess-one", status="waiting", waitingFor="permission prompt")
    check(refused("work", "permission prompt is open"), "a session with a permission prompt open")
    check("needs an answer" in sw("sessions")[1], "listed as needing an answer")
    record("sess-one", status=None)
    check(refused("work", "doesn't say"), "a session whose state is unknown")
    record("sess-one", status="idle")
    tmux("copy-mode", "-t", "work")
    check(refused("work", "copy mode"), "a pane in copy mode")
    tmux("send-keys", "-t", "work", "-X", "cancel")
    check("control characters" in sw("send", "box", "work", "a\x1b[Ab", stdin="y\n")[1], "control characters")
    check("sessions match nope" in sw("send", "box", "nope", "hi", stdin="y\n")[1], "an unknown session")

    print("dashboard")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    srv = subprocess.Popen([sys.executable, SW, "serve", "--port", str(port)], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"

    def post(obj, **headers):
        h = {"Content-Type": "application/json", "X-Stackwatch": "1", "Origin": base}
        h.update({k.replace("_", "-"): v for k, v in headers.items()})
        req = urllib.request.Request(base + "/api/message", data=json.dumps(obj).encode(), headers={k: v for k, v in h.items() if v})
        try:
            return json.loads(urllib.request.urlopen(req, timeout=30).read())
        except urllib.error.HTTPError as e:
            return {"code": e.code}

    def api():
        try:
            return json.loads(urllib.request.urlopen(base + "/api/status", timeout=30).read())
        except OSError:
            return None
    snap = until(api, "the dashboard")
    check(sum(1 for x in snap["clusters"]["box.example"]["claude_sessions"] if x["session_id"]) == 2, "sessions in the dashboard data")
    before = open(got).read()
    q = {"cluster": "box.example", "pid": one["pid"], "start": one["start"], "session_id": "sess-one", "text": "from the dashboard"}
    check(post(q, Origin="https://evil.example") == {"code": 403} and post(q, X_Stackwatch="") == {"code": 403}
          and post(q, Host="hub.your-tailnet.ts.net") == {"code": 403}, "other web pages and other machines can't send")
    r = post(q)
    check(r["ok"] and r["token"] and r["text"] == "from the dashboard" and r["session"]["tmux"]["session"] == "work", "review returns what will be sent")
    check(not post({"token": "guess"})["ok"] and open(got).read() == before, "reviewing sends nothing, a made-up token is refused")
    check(post({"token": r["token"]})["ok"] and until(lambda: open(got).read() != before, "the message")
          and open(got).read() == before + "from the dashboard\n", "confirming sends it")
    check(not post({"token": r["token"]})["ok"] and open(got).read().count("from the dashboard") == 1, "a confirmation works once")
    check(not post(dict(q, start="other"))["ok"], "a restarted session needs a fresh look")
finally:
    if srv:
        srv.terminate()
        srv.wait()
    tmux("kill-server")
    shutil.rmtree(tmp, ignore_errors=True)
print(f"\nall {passed} session checks passed")

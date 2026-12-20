#!/usr/bin/env python3
"""Detached Claude launch checks using a throwaway HOME and private tmux server."""
import importlib.util, os, shutil, socket, subprocess, sys, tempfile, time
from importlib.machinery import SourceFileLoader

HERE = os.path.dirname(os.path.abspath(__file__))
SW = os.path.join(os.path.dirname(HERE), "stackwatch")
tmux_bin = shutil.which("tmux")
if not tmux_bin:
    raise SystemExit("FAIL: tmux is required for the private start test")
tmp = os.path.realpath(tempfile.mkdtemp(prefix="swstart-", dir="/tmp"))
home = os.path.join(tmp, "h")
bindir = os.path.join(tmp, "bin")
os.makedirs(os.path.join(home, ".config", "stackwatch"))
os.makedirs(bindir)
start_log = os.path.join(tmp, "started")
marker = os.path.join(tmp, "shell-pwned")
format_marker = os.path.join(tmp, "format-pwned")
directory = os.path.join(home, "proj $(touch " + marker + ") #(touch " + format_marker + ") with space;")
os.makedirs(directory)
open(os.path.join(home, ".config", "stackwatch", "config.ini"), "w").write(
    "[general]\ninterval = 600\nnotify_macos = false\n[cluster:box.example]\nhost = local\nscheduler = none\n[azure]\nenabled = false\n")
claude = os.path.join(bindir, "claude")
open(claude, "w").write(
    "#!%s\nimport os, time\nopen(os.environ['SW_START_LOG'], 'w').write(os.getcwd())\n"
    "print('fake claude ready', flush=True)\nwhile True: time.sleep(1)\n" % sys.executable)
os.chmod(claude, 0o755)
env = {k: v for k, v in os.environ.items() if k not in (
    "TMUX", "TMUX_PANE", "CLAUDE_CONFIG_DIR", "STACKWATCH_CONFIG", "STACKWATCH_STATE")}
env.update(HOME=home, TMUX_TMPDIR=tmp, XDG_CONFIG_HOME=os.path.join(home, ".config"),
           XDG_CACHE_HOME=os.path.join(home, ".cache"), PATH=bindir + os.pathsep + os.environ.get("PATH", ""),
           SW_START_LOG=start_log, NO_COLOR="1")
sock = os.path.join(tmp, "tmux-%d" % os.getuid(), "default")
passed = 0


def check(cond, what):
    global passed
    if not cond:
        raise SystemExit("FAIL: " + what)
    passed += 1
    print("  ok", what)


def sw(*args, stdin=""):
    p = subprocess.run([sys.executable, SW] + list(args), env=env, input=stdin,
                       capture_output=True, text=True, timeout=60)
    return p.returncode, p.stdout + p.stderr


def names():
    p = subprocess.run([tmux_bin, "-u", "-S", sock, "list-sessions", "-F", "#{session_name}"],
                       env=env, capture_output=True, text=True)
    return p.stdout.splitlines()


try:
    code, out = sw("start", "box", directory, "--name", "safe-start", "--dry-run")
    check(code == 0 and "dry run: nothing was started" in out and "safe-start" not in names(),
          "dry run prechecks tools, directory and name without starting a session")
    check(sw("start", "box", directory, "--name", "bad name", "--dry-run")[0] == 1,
          "invalid tmux names are rejected")
    check("directory does not exist" in sw("start", "box", os.path.join(home, "missing"), "--name", "missing",
                                            "--dry-run")[1],
          "missing directories are rejected")
    check(sw("start", "box", directory, "--name", "safe-start")[0] == 1 and "safe-start" not in names(),
          "start requires confirmation")
    os.makedirs(os.path.dirname(sock), mode=0o700, exist_ok=True)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as stale:
        stale.bind(sock)  # closing leaves the socket file without a listener
    code, out = sw("start", "box", directory, "--name", "safe-start", stdin="y\n")
    end = time.time() + 10
    while time.time() < end and not os.path.exists(start_log):
        time.sleep(0.05)
    if code != 0 or not os.path.exists(start_log):
        print("  start output:", out)
    check(code == 0 and "started detached tmux session safe-start" in out
          and os.path.exists(start_log) and open(start_log).read() == directory
          and "safe-start" in names() and not os.path.exists(marker) and not os.path.exists(format_marker),
          "confirmed start over a stale socket uses the exact directory and reports the detached session")
    check("already in use" in sw("start", "box", directory, "--name", "safe-start", "--dry-run")[1],
          "an occupied name is rejected")
    for key in ("STACKWATCH_CONFIG", "STACKWATCH_STATE", "CLAUDE_CONFIG_DIR"):
        os.environ.pop(key, None)
    os.environ.update(env)
    loader = SourceFileLoader("stackwatch_start_test", SW)
    spec = importlib.util.spec_from_loader(loader.name, loader)
    app = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = app
    spec.loader.exec_module(app)
    remote = {"__name__": "stackwatch_start_remote_test"}
    exec(compile(app.CLAUDE_SESSIONS, "<sessions>", "exec"), remote)
    incompatible = os.path.join(bindir, "tmux-incompatible")
    with open(incompatible, "w") as fh:
        fh.write("#!/bin/sh\nexit 1\n")
    os.chmod(incompatible, 0o700)
    remote["processes"] = lambda: {1: {"comm": "tmux: server"}, 2: {"comm": "tmux: server"}}
    remote["tmux_exe"] = {1: incompatible, 2: tmux_bin}.__getitem__
    check(remote["start_tmux"]() == (tmux_bin, sock),
          "selects the server's matching binary when an incompatible build cannot inspect its private socket")
    remote["start_tmux"] = lambda: (incompatible, sock)
    refused = remote["start_request"]({"name": "incompatible-start", "dir": directory}, launch=True)
    check(not refused["ok"] and refused["note"] == "could not inspect the running tmux server",
          "refuses to start when the socket is listening but the server cannot be inspected")
    messenger = app.Messenger(app.Config())
    review = messenger.review({"action": "start", "cluster": "box.example", "dir": directory,
                               "name": "dashboard-start"}, actor="alice@example")
    check(review["ok"] and review["token"] and review["preview"].endswith("dashboard-start on box.example."),
          "dashboard start review checks first and returns a one-time action")
    wrong_actor = messenger.send({"token": review["token"]}, actor="someone-else@example")
    check(not wrong_actor["ok"] and "another signed-in user" in wrong_actor["note"],
          "another signed-in user cannot confirm the reviewed start")
    sent = messenger.send({"token": review["token"]}, actor="alice@example")
    end = time.time() + 10
    while time.time() < end and len(names()) < 2:
        time.sleep(0.05)
    check(sent["ok"] and sent["name"] == "dashboard-start" and "dashboard-start" in names(),
          "the matching dashboard actor confirms the start once")
finally:
    subprocess.run([tmux_bin, "-u", "-S", sock, "kill-server"], env=env,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    shutil.rmtree(tmp, ignore_errors=True)
print("\nall %d start checks passed" % passed)

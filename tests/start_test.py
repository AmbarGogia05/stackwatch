#!/usr/bin/env python3
"""Detached Claude launch checks using a throwaway HOME and private tmux server."""
import importlib.util, os, pwd, shutil, socket, subprocess, sys, tempfile, time, types
from importlib.machinery import SourceFileLoader

HERE = os.path.dirname(os.path.abspath(__file__))
SW = os.path.join(os.path.dirname(HERE), "stackwatch")
tmux_bin = shutil.which("tmux")
if not tmux_bin:
    raise SystemExit("FAIL: tmux is required for the private start test")
tmp = os.path.realpath(tempfile.mkdtemp(prefix="swstart-", dir="/tmp"))
home = os.path.join(tmp, "h")
os.makedirs(os.path.join(home, ".config", "stackwatch"))
bindir = os.path.join(home, ".local", "bin")
os.makedirs(bindir)
start_log = os.path.join(tmp, "started")
codex_log = os.path.join(tmp, "codex-started")
marker = os.path.join(tmp, "shell-pwned")
format_marker = os.path.join(tmp, "format-pwned")
directory = os.path.join(home, "proj $(touch " + marker + ") #(touch " + format_marker + ") with space;")
os.makedirs(directory)
open(os.path.join(home, ".config", "stackwatch", "config.ini"), "w").write(
    "[general]\ninterval = 600\nnotify_macos = false\n[cluster:fixture-cluster]\nhost = local\nscheduler = none\n[azure]\nenabled = false\n")
claude = os.path.join(bindir, "claude")
open(claude, "w").write(
    "#!%s\nimport os, time\nopen(os.environ['SW_START_LOG'], 'w').write(os.getcwd())\n"
    "print('fake claude ready', flush=True)\nwhile True: time.sleep(1)\n" % sys.executable)
os.chmod(claude, 0o755)
codex = os.path.join(bindir, "codex")
open(codex, "w").write(
    "#!%s\nimport json, os, sys, time\n"
    "open(os.environ['SW_CODEX_LOG'], 'w').write(json.dumps([os.getcwd(), sys.argv[1:]]))\n"
    "while True: time.sleep(1)\n" % sys.executable)
os.chmod(codex, 0o755)
shell = os.environ.get("SHELL") or pwd.getpwuid(os.getuid()).pw_shell
env = {k: v for k, v in os.environ.items() if k not in (
    "TMUX", "TMUX_PANE", "CLAUDE_CONFIG_DIR", "STACKWATCH_CONFIG", "STACKWATCH_STATE")}
env.update(HOME=home, TMUX_TMPDIR=tmp, XDG_CONFIG_HOME=os.path.join(home, ".config"),
           XDG_CACHE_HOME=os.path.join(home, ".cache"), PATH=os.environ.get("PATH", ""),
           SW_START_LOG=start_log, SW_CODEX_LOG=codex_log, NO_COLOR="1")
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
    for key in ("STACKWATCH_CONFIG", "STACKWATCH_STATE", "CLAUDE_CONFIG_DIR"):
        os.environ.pop(key, None)
    os.environ.update(env)
    loader = SourceFileLoader("stackwatch_start_test", SW)
    spec = importlib.util.spec_from_loader(loader.name, loader)
    app = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = app
    spec.loader.exec_module(app)
    probed = app.parse_probe("@@META\nuser=test\nhost=fixture\nsched=none\n@@TOOLS\n"
                             "claude=1\ncodex=0\nshell=1\npython3=1\ntmux=0\n")
    check(probed["tools"] == {"claude": True, "codex": False, "shell": True}
          and probed["start_ready"] == {"python3": True, "tmux": False},
          "regular server probe includes tool availability and launch prerequisites")
    remote = {"__name__": "stackwatch_start_remote_test"}
    exec(compile(app.CLAUDE_SESSIONS, "<sessions>", "exec"), remote)

    code, out = sw("start", "fixture-cluster", directory, "--name", "safe-start", "--dry-run")
    check(code == 0 and "dry run: nothing was started" in out and "safe-start" not in names(),
          "dry run prechecks tools, directory and name without starting a session")
    check(sw("start", "fixture-cluster", directory, "--name", "bad name", "--dry-run")[0] == 1,
          "invalid tmux names are rejected")
    check("directory does not exist" in sw("start", "fixture-cluster", os.path.join(home, "missing"), "--name", "missing",
                                            "--dry-run")[1],
          "missing directories are rejected")
    check(sw("start", "fixture-cluster", directory, "--name", "safe-start")[0] == 1 and "safe-start" not in names(),
          "start requires confirmation")
    code, out = sw("start", "fixture-cluster", directory, "--tool", "codex", "--name", "codex-start", "--dry-run")
    check(code == 0 and "command: codex" in out and "dry run: nothing was started" in out,
          "Codex is selected and checked without starting a session")
    code, out = sw("start", "fixture-cluster", directory, "--tool", "shell", "--name", "shell-start", "--dry-run")
    check(code == 0 and "login shell" in out and "dry run: nothing was started" in out,
          "shell login command is checked without starting a session")
    old_tmux_start, old_tmux_use = remote["start_tmux"], remote["tmux_socket_in_use"]
    old_subprocess = remote["subprocess"]
    stub_calls = []
    def stub_tmux(args, **kwargs):
        stub_calls.append(args)
        return types.SimpleNamespace(returncode=0, stdout=b"", stderr=b"")
    remote["start_tmux"] = lambda: (tmux_bin, os.path.join(tmp, "stub-tmux", "default"))
    remote["tmux_socket_in_use"] = lambda path: False
    remote["subprocess"] = types.SimpleNamespace(run=stub_tmux, DEVNULL=subprocess.DEVNULL,
                                                  PIPE=subprocess.PIPE)
    path_before_stubs = os.environ.get("PATH", "")
    os.environ["PATH"] = bindir + os.pathsep + path_before_stubs
    try:
        capabilities = remote["start_request"]({"name": "capability-check", "dir": directory, "tool": "codex"})
        check(capabilities["ok"] and capabilities["tool"] == "codex" and capabilities["command"] == "codex"
              and capabilities["tools"] == {"claude": True, "codex": True, "shell": True}
              and capabilities["start_ready"] == {"python3": True, "tmux": True},
              "server start check reports selectable tools and common prerequisites")
        old_shell = os.environ.pop("SHELL", None)
        try:
            account_shell = pwd.getpwuid(os.getuid()).pw_shell
            fallback_shell = remote["start_request"]({"name": "account-shell", "dir": directory, "tool": "shell"})
        finally:
            if old_shell is not None:
                os.environ["SHELL"] = old_shell
        check(fallback_shell["tools"]["shell"] == bool(account_shell and shutil.which(account_shell))
              and fallback_shell["command"].startswith(os.path.basename(account_shell)),
              "missing SHELL uses the account's configured login shell")
        codex_launch = remote["start_request"]({"name": "stub-codex", "dir": directory, "tool": "codex"}, launch=True)
        codex_command = stub_calls[-1][-1]
        check(codex_launch["ok"] and stub_calls[-1][-3] == "/usr/bin/env" and codex_command == codex,
              "backend starts Codex with no additional CLI flags")
        shell_launch = remote["start_request"]({"name": "stub-shell", "dir": directory, "tool": "shell"}, launch=True)
        shell_command = stub_calls[-1][-1]
        check(shell_launch["ok"] and stub_calls[-1][-4] == "/usr/bin/env"
              and stub_calls[-1][-2:] == [shutil.which(shell), "-l"],
              "backend starts the configured shell with login mode")
        which = remote["shutil"].which
        remote["shutil"].which = lambda name: None if name == "codex" else which(name)
        try:
            missing_codex = remote["start_request"]({"name": "missing-codex", "dir": directory, "tool": "codex"})
        finally:
            remote["shutil"].which = which
    finally:
        os.environ["PATH"] = path_before_stubs
    check(not missing_codex["ok"] and not missing_codex["tools"]["codex"]
          and "official installer" in missing_codex["note"] and "codex" in missing_codex["note"].lower(),
          "missing Codex reports official install guidance")
    remote["start_tmux"], remote["tmux_socket_in_use"], remote["subprocess"] = old_tmux_start, old_tmux_use, old_subprocess
    os.makedirs(os.path.dirname(sock), mode=0o700, exist_ok=True)
    live_tmux = True
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as stale:
            stale.bind(sock)  # closing leaves a socket file without a listener
    except PermissionError:
        live_tmux = False
        print("  skip live tmux launches: sandbox denied a bind to the private test socket")
    if live_tmux:
        code, out = sw("start", "fixture-cluster", directory, "--name", "safe-start", stdin="y\n")
        end = time.time() + 10
        while time.time() < end and not os.path.exists(start_log):
            time.sleep(0.05)
        if code != 0 or not os.path.exists(start_log):
            print("  start output:", out)
        check(code == 0 and "started detached tmux session safe-start" in out
              and os.path.exists(start_log) and open(start_log).read() == directory
              and "safe-start" in names() and not os.path.exists(marker) and not os.path.exists(format_marker),
              "confirmed start over a stale socket uses the exact directory and reports the detached session")
        check("already in use" in sw("start", "fixture-cluster", directory, "--name", "safe-start", "--dry-run")[1],
              "an occupied name is rejected")
        code, out = sw("start", "fixture-cluster", directory, "--tool", "codex", "--name", "codex-start", stdin="y\n")
        end = time.time() + 10
        while time.time() < end and not os.path.exists(codex_log):
            time.sleep(0.05)
        if code != 0 or not os.path.exists(codex_log):
            print("  Codex start output:", out)
        check(code == 0 and os.path.exists(codex_log)
              and __import__("json").loads(open(codex_log).read()) == [directory, []]
              and "codex-start" in names(),
              "Codex starts interactively with no command-line flags")
        code, out = sw("start", "fixture-cluster", directory, "--tool", "shell", "--name", "shell-start", stdin="y\n")
        check(code == 0 and "started detached tmux session shell-start" in out and "shell-start" in names(),
              "shell starts in the requested directory as a login shell")
    else:
        print("  skip live CLI launch checks: stubbed backend command checks above cover tool argv")
    for key in ("STACKWATCH_CONFIG", "STACKWATCH_STATE", "CLAUDE_CONFIG_DIR"):
        os.environ.pop(key, None)
    os.environ.update(env)
    incompatible = os.path.join(bindir, "tmux-incompatible")
    with open(incompatible, "w") as fh:
        fh.write("#!/bin/sh\nexit 1\n")
    os.chmod(incompatible, 0o700)
    remote["processes"] = lambda: {1: {"comm": "tmux: server"}, 2: {"comm": "tmux: server"}}
    remote["tmux_exe"] = {1: incompatible, 2: tmux_bin}.__getitem__
    old_subprocess = remote["subprocess"]
    remote["subprocess"] = types.SimpleNamespace(run=lambda args, **kwargs: types.SimpleNamespace(
        returncode=1 if args[0] == incompatible else 0, stdout=b"", stderr=b""))
    check(remote["start_tmux"]() == (tmux_bin, sock),
          "selects the server's matching binary when an incompatible build cannot inspect its private socket")
    remote["subprocess"] = old_subprocess
    remote["start_tmux"] = lambda: (incompatible, sock)
    remote["tmux_socket_in_use"] = lambda path: True
    refused = remote["start_request"]({"name": "incompatible-start", "dir": directory}, launch=True)
    check(not refused["ok"] and refused["note"] == "could not inspect the running tmux server",
          "refuses to start when the socket is listening but the server cannot be inspected")
    remote["tmux_socket_in_use"] = old_tmux_use
    messenger = app.Messenger(app.Config())
    review = messenger.review({"action": "start", "cluster": "fixture-cluster", "dir": directory,
                               "name": "dashboard-start"}, actor="fixture-user")
    check(review["ok"] and review["token"] and review["preview"].endswith("dashboard-start on fixture-cluster."),
          "dashboard start review checks first and returns a one-time action")
    wrong_actor = messenger.send({"token": review["token"]}, actor="other-fixture-user")
    check(not wrong_actor["ok"] and "another signed-in user" in wrong_actor["note"],
          "another signed-in user cannot confirm the reviewed start")
    if live_tmux:
        sent = messenger.send({"token": review["token"]}, actor="fixture-user")
        end = time.time() + 10
        while time.time() < end and len(names()) < 2:
            time.sleep(0.05)
        check(sent["ok"] and sent["name"] == "dashboard-start" and "dashboard-start" in names(),
              "the matching dashboard actor confirms the start once")
    else:
        old_sessions_remote = app.sessions_remote
        app.sessions_remote = lambda cluster, req: {"ok": True, "started": True,
                                                      "name": req.get("name"), "tool": req.get("tool")}
        try:
            sent = messenger.send({"token": review["token"]}, actor="fixture-user")
        finally:
            app.sessions_remote = old_sessions_remote
        check(sent["ok"] and sent["name"] == "dashboard-start",
              "the matching dashboard actor confirms the reviewed start once")
finally:
    subprocess.run([tmux_bin, "-u", "-S", sock, "kill-server"], env=env,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    shutil.rmtree(tmp, ignore_errors=True)
print("\nall %d start checks passed" % passed)

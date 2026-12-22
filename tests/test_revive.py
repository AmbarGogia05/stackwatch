#!/usr/bin/env python3
"""Sandbox tests for revive: real tmux (private sockets), fake claude/codex/ssh, fake boot ids.
Each fake host gets its own HOME, TMUX_TMPDIR, boot_id and node name."""
import ast, importlib.machinery, importlib.util, json, os, shutil, subprocess, sys, tempfile, time

HERE = os.path.dirname(os.path.abspath(__file__))
REVIVE = os.environ.get("REVIVE_BIN") or next(
    (p for p in (os.path.join(HERE, "revive"), os.path.join(HERE, "..", "revive")) if os.path.isfile(p)),
    os.path.join(HERE, "revive"))
ROOT = tempfile.mkdtemp(prefix="revive-test-")
BIN = os.path.join(ROOT, "bin")
PASS = FAIL = 0


def check(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("ok   " + name)
    else:
        FAIL += 1
        print("FAIL " + name + ("  " + str(extra) if extra else ""))


def w(path, text, mode=0o644):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)
    os.chmod(path, mode)


def hostdir(h):
    return os.path.join(ROOT, "hosts", h)


def henv(h):
    e = dict(os.environ)
    e.update(HOME=os.path.join(hostdir(h), "home"), TMUX_TMPDIR=os.path.join(hostdir(h), "tmux"),
             REVIVE_BOOT_ID_FILE=os.path.join(hostdir(h), "boot_id"),
             REVIVE_NODE=open(os.path.join(hostdir(h), "node")).read().strip(),
             PATH=BIN + ":" + os.environ["PATH"], SHELL="/bin/bash", REVIVE_SSH=os.path.join(BIN, "ssh"),
             STACKWATCH_CONFIG=os.path.join(ROOT, "config.ini"))
    e.pop("TMUX", None)
    return e


def mkhost(h, boot="boot-1"):
    for d in ("home", "tmux"):
        os.makedirs(os.path.join(hostdir(h), d), exist_ok=True)
    w(os.path.join(hostdir(h), "boot_id"), boot)
    w(os.path.join(hostdir(h), "node"), h + "-node01")
    # tmux starts login shells, which reset PATH from /etc/profile: put the fakes first again
    w(os.path.join(hostdir(h), "home", ".bash_profile"), 'export PATH="%s:$PATH"\n' % BIN)


def tm(h, *a):
    return subprocess.run(["tmux"] + list(a), env=henv(h), stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True)


def rv(*a, host="local", inp=None):
    return subprocess.run([sys.executable, REVIVE] + list(a), env=henv(host), input=inp,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)


def typed(h, target, cmd):
    tm(h, "send-keys", "-t", target, "-l", cmd)
    tm(h, "send-keys", "-t", target, "Enter")


def calls(h, prog):
    p = os.path.join(hostdir(h), "home", ".calls", prog)
    return open(p).read().splitlines() if os.path.exists(p) else []


def enc(cwd):
    import re
    return re.sub(r"[^A-Za-z0-9]", "-", cwd)


def claude_session(h, cwd, sid):
    w(os.path.join(hostdir(h), "home", ".claude", "projects", enc(cwd), sid + ".jsonl"),
      json.dumps({"type": "user", "cwd": cwd, "sessionId": sid}) + "\n")


def codex_session(h, cwd, sid):
    w(os.path.join(hostdir(h), "home", ".codex", "sessions", "2026", "12", "20",
                   "rollout-2026-12-20T10-00-00-%s.jsonl" % sid),
      json.dumps({"type": "session_meta", "payload": {"id": sid, "cwd": cwd}}) + "\n")


def snaps(h):
    d = os.path.join(ROOT, "state", h)
    return sorted(n for n in os.listdir(d) if n[0].isdigit()) if os.path.isdir(d) else []


def latest(h):
    return json.load(open(os.path.join(ROOT, "state", h, snaps(h)[-1])))


def panes_of(snap):
    out = {}
    for s in snap["sessions"]:
        for wi in s["windows"]:
            for p in wi["panes"]:
                out["%s:%s.%s" % (s["name"], wi["index"], p["index"])] = p
    return out


def wait_for(fn, timeout=6):
    end = time.time() + timeout
    while time.time() < end:
        if fn():
            return True
        time.sleep(0.2)
    return False


def setup():
    fake = ('#!/bin/sh\nmkdir -p "$HOME/.calls"; echo "$*" >> "$HOME/.calls/{p}"\n'
            '{hook}sleep 100000\n')
    hook = ('if [ -n "$FAKE_HOOK_SID" ]; then printf \'{"session_id":"%s","cwd":"%s"}\' '
            '"$FAKE_HOOK_SID" "$PWD" | ' + sys.executable + ' ' + REVIVE + ' hook-record; fi\n')
    w(os.path.join(BIN, "claude"), fake.format(p="claude", hook=hook), 0o755)
    w(os.path.join(BIN, "codex"), fake.format(p="codex", hook=""), 0o755)
    # fake ssh: ssh [-o X]... HOST CMD... -> run CMD locally as that host
    w(os.path.join(BIN, "ssh"), r'''#!/bin/sh
while [ "$1" = "-o" ]; do shift 2; done
h="$1"; shift
d="%s/hosts/$h"
[ -d "$d" ] || { echo "ssh: Could not resolve hostname $h" >&2; exit 255; }
export HOME="$d/home" TMUX_TMPDIR="$d/tmux" REVIVE_BOOT_ID_FILE="$d/boot_id" REVIVE_NODE="$(cat $d/node)"
unset TMUX
cd "$HOME"; exec sh -c "$*"
''' % ROOT, 0o755)
    w(os.path.join(ROOT, "config.ini"), """[stackwatch]
x = 1
[revive]
state_dir = %s/state
hosts = gpu1, oldbox, dead
skip = oldbox
auto_restore = local
keep = 4
""" % ROOT)
    for h in ("local", "gpu1"):
        mkhost(h)


def unit_tests():
    loader = importlib.machinery.SourceFileLoader("revive_mod", REVIVE)
    spec = importlib.util.spec_from_loader("revive_mod", loader)
    m = importlib.util.module_from_spec(spec)
    loader.exec_module(m)
    pc = m.parse_claude
    check("claude: prompt dropped, value flags kept",
          pc(["--model", "opus", "--dangerously-skip-permissions", "fix it"])["args"] ==
          ["--model", "opus", "--dangerously-skip-permissions"])
    check("claude: old --resume id and -c stripped",
          pc(["-c", "--resume", "11111111-2222-3333-4444-555555555555", "--model", "x"])["args"] == ["--model", "x"])
    check("claude: bare --resume does not eat next flag", pc(["--resume", "--verbose"])["args"] == ["--verbose"])
    check("claude: -p is headless", pc(["-p", "summarise"])["headless"])
    check("claude: remote-control is a subcommand", pc(["remote-control"])["sub"] == "remote-control")
    px = m.parse_codex
    check("codex: profile kept, prompt dropped", px(["-p", "sol", "write tests"]) == {"sub": None, "args": ["-p", "sol"]})
    check("codex: exec is not interactive", px(["exec", "--full-auto", "x"])["sub"] == "exec")
    check("codex: resume id stripped", px(["resume", "11111111-2222-3333-4444-555555555555", "-m", "m"])["args"] == ["-m", "m"])
    cl = m.classify
    check("classify node-wrapped claude", cl(["node", "/x/@anthropic-ai/claude-code/cli.js", "--model", "a"]) == ("claude", ["--model", "a"]))
    check("classify node-wrapped codex", cl(["node", "/usr/lib/node_modules/@openai/codex/bin/codex.js", "-p", "sol"]) == ("codex", ["-p", "sol"]))
    check("classify login shell", cl(["-bash"])[0] == "shell")
    check("classify python job is other", cl(["python", "train.py"])[0] == "other")
    check("plan: other is never rerun", m.plan_cmd({"kind": "other", "argv": ["python", "train.py"]}, {})[0] is None)
    # rotation keeps newest per boot for the last 3 boots
    cfg = {"state": os.path.join(ROOT, "rot"), "keep": 2}
    t0 = 1_800_000_000
    for i in range(12):
        m.save(cfg, "h", {"taken": t0 + i, "boot_id": "b%d" % (i // 3), "sessions": []})
    kept = [s.get("boot_id") for _, s in m.snapshots(cfg, "h")]
    check("rotation: keep=2 plus newest of last 3 boots", kept == ["b1", "b2", "b3", "b3"], kept)
    out = rv("units", "--user", "azureuser").stdout
    check("units: KillMode=process, timer, user", "KillMode=process" in out and "OnUnitActiveSec=5min" in out
          and "User=azureuser" in out and "tick" in out)
    for v in ((3, 6),) if sys.version_info < (3, 13) else ((3, 7),):
        try:
            ast.parse(open(REVIVE).read(), feature_version=v)
            check("grammar parses as Python %d.%d" % v, True)
        except SyntaxError as e:
            check("grammar parses as Python %d.%d" % v, False, e)


def local_flow():
    L = "local"
    work = {k: os.path.join(ROOT, "work", k) for k in "abcdefg"}
    for d in work.values():
        os.makedirs(d, exist_ok=True)
    tm(L, "new-session", "-d", "-s", "main", "-n", "agent", "-c", work["a"], "-x", "200", "-y", "50")
    typed(L, "main:0.0", 'claude --model opus "fix the bug"')
    tm(L, "split-window", "-h", "-t", "main:0", "-c", work["b"])
    typed(L, "main:0.1", "sleep 99999")
    tm(L, "new-window", "-t", "main", "-n", "cx", "-c", work["c"])
    typed(L, "main:1.0", "codex -p sol")
    tm(L, "new-session", "-d", "-s", "pair", "-c", work["d"])
    typed(L, "pair:0.0", "FAKE_HOOK_SID=aaaaaaaa-0000-0000-0000-000000000001 claude")
    tm(L, "new-window", "-t", "pair", "-c", work["d"])
    typed(L, "pair:1.0", "claude --dangerously-skip-permissions")
    tm(L, "new-session", "-d", "-s", "rc", "-c", work["e"], "claude remote-control")
    tm(L, "new-session", "-d", "-s", "batch", "-c", work["f"])
    typed(L, "batch:0.0", 'claude -p "summarise logs"')
    tm(L, "new-session", "-d", "-s", "noid", "-c", work["g"])
    typed(L, "noid:0.0", "claude")
    tm(L, "new-session", "-d", "-s", "cxexec", "-c", work["c"])
    typed(L, "cxexec:0.0", 'codex exec --full-auto "do x"')
    check("fake programs started", wait_for(lambda: len(calls(L, "claude")) >= 6 and len(calls(L, "codex")) >= 2),
          (calls(L, "claude"), calls(L, "codex")))
    time.sleep(0.5)
    claude_session(L, work["a"], "bbbbbbbb-0000-0000-0000-00000000000a")
    claude_session(L, work["d"], "bbbbbbbb-0000-0000-0000-00000000000d")
    claude_session(L, work["d"], "aaaaaaaa-0000-0000-0000-000000000001")  # hook's own file
    codex_session(L, work["c"], "cccccccc-0000-0000-0000-00000000000c")
    hookf = os.path.join(hostdir(L), "home", ".local", "state", "revive", "claude")
    check("hook-record wrote a pid file for the hooked Claude", wait_for(lambda: os.path.isdir(hookf) and os.listdir(hookf)))

    r = rv("snapshot", "local")
    check("snapshot local", r.returncode == 0 and "local: 6 session(s) saved" in r.stdout, r.stdout + r.stderr)
    s = latest(L)
    P = panes_of(s)
    check("pane kinds", [P[k]["kind"] for k in ("main:0.0", "main:0.1", "main:1.0", "rc:0.0", "batch:0.0")]
          == ["claude", "other", "codex", "claude", "claude"], {k: v["kind"] for k, v in P.items()})
    check("claude id matched by folder", P["main:0.0"]["resume"] == {"id": "bbbbbbbb-0000-0000-0000-00000000000a", "how": "match"}, P["main:0.0"].get("resume"))
    check("hooked claude id from hook", P["pair:0.0"]["resume"]["how"] == "hook" and P["pair:0.0"]["resume"]["id"].startswith("aaaaaaaa"), P["pair:0.0"].get("resume"))
    check("second claude in same folder gets the other file", P["pair:1.0"]["resume"]["id"] == "bbbbbbbb-0000-0000-0000-00000000000d", P["pair:1.0"].get("resume"))
    check("codex id from rollout cwd", P["main:1.0"]["resume"]["id"] == "cccccccc-0000-0000-0000-00000000000c", P["main:1.0"].get("resume"))
    check("claude without a file -> continue", P["noid:0.0"]["resume"] == {"id": None, "how": "continue"})
    check("other pane records the command", "sleep" in " ".join(P["main:0.1"]["argv"]))
    check("layout saved", s["sessions"][0]["windows"][0]["layout"] != "")
    show = rv("show", "local")
    check("show lists the resume command", "--resume bbbbbbbb-0000-0000-0000-00000000000a --model opus" in show.stdout, show.stdout)

    # dry run changes nothing
    tm(L, "kill-session", "-t", "noid")
    d = rv("restore", "local", "--dry-run", "--only", "noid")
    check("dry-run plans noid", "noid: dry-run" in d.stdout and "claude --continue" in d.stdout, d.stdout + d.stderr)
    check("dry-run created nothing", tm(L, "has-session", "-t", "noid").returncode != 0)
    d = rv("restore", "local", "--only", "noid")
    check("manual restore of one killed session (same boot)", "noid: restored" in d.stdout, d.stdout + d.stderr)
    check("...others skipped as running", "main" not in d.stdout)

    # reboot: tmux server gone, new boot id
    tm(L, "kill-server")
    subprocess.run(["pkill", "-f", os.path.join(ROOT, "bin")])
    shutil.rmtree(os.path.join(hostdir(L), "home", ".calls"))
    w(os.path.join(hostdir(L), "boot_id"), "boot-2")
    wait_for(lambda: tm(L, "list-sessions").returncode != 0)  # kill-server finishes asynchronously
    time.sleep(0.5)
    tm(L, "new-session", "-d", "-s", "rc", "-c", work["e"])  # user already started "rc" by hand
    check("hand-started rc session is up", tm(L, "has-session", "-t", "rc").returncode == 0)
    r = rv("tick")
    check("tick restores local after reboot", "local rebooted: restored 5 tmux session(s)" in r.stdout, r.stdout + r.stderr)
    check("tick: oldbox skipped by config", "oldbox: skipped" in r.stderr, r.stderr)
    check("tick: unreachable host logged, not fatal", r.returncode == 0 and "probe failed" in open(os.path.join(ROOT, "state", "revive.log")).read())
    check("restored programs started", wait_for(lambda: len(calls(L, "claude")) >= 3 and len(calls(L, "codex")) >= 1),
          (calls(L, "claude"), calls(L, "codex")))
    cc = calls(L, "claude")
    check("claude resumed by id, prompt dropped", "--resume bbbbbbbb-0000-0000-0000-00000000000a --model opus" in cc, cc)
    check("hooked claude resumed with its own id", "--resume aaaaaaaa-0000-0000-0000-000000000001" in cc, cc)
    check("flags kept on resume", "--resume bbbbbbbb-0000-0000-0000-00000000000d --dangerously-skip-permissions" in cc, cc)
    check("noid -> continue", "--continue" in cc, cc)
    check("headless claude -p not rerun", not any("summarise" in c or c.startswith("-p") for c in cc), cc)
    check("existing rc session untouched", "remote-control" not in cc, cc)
    cx = calls(L, "codex")
    check("codex resumed by id with profile", cx == ["resume cccccccc-0000-0000-0000-00000000000c -p sol"], cx)
    lp = tm(L, "list-panes", "-a", "-F", "#{session_name}:#{window_index}.#{pane_index} #{pane_current_path} #{pane_title}").stdout
    check("window/pane structure back", lp.count("main:") == 3 and "pair:" in lp and "cxexec:" in lp and "batch:" in lp, lp)
    check("pane folders back", os.path.join(ROOT, "work", "b") in lp and os.path.join(ROOT, "work", "c") in lp, lp)
    check("plain command not rerun, shown in pane title", "was: sleep 99999" in lp, lp)
    check("restore marker written", os.path.exists(os.path.join(ROOT, "state", "local", "restored-boot-2")))
    n = len(snaps(L))
    r = rv("tick")
    check("second tick: no second restore", "restored" not in r.stdout and len(snaps(L)) == n + 1, r.stdout)
    check("rotation keeps the pre-reboot snapshot", any(json.load(open(os.path.join(ROOT, "state", L, x)))["boot_id"] == "boot-1" for x in snaps(L)))
    st = json.loads(rv("status", "--json").stdout)
    check("status json", st["local"]["claude"] >= 4 and st["local"]["last_restore"], st)


def remote_flow():
    V = "gpu1"
    wd = os.path.join(hostdir(V), "home", "proj")
    os.makedirs(wd, exist_ok=True)
    tm(V, "new-session", "-d", "-s", "sweep", "-c", wd)
    typed(V, "sweep:0.0", "claude --model sonnet")
    check("remote claude started", wait_for(lambda: calls(V, "claude")))
    time.sleep(0.3)
    claude_session(V, wd, "dddddddd-0000-0000-0000-00000000000e")
    r = rv("snapshot", "gpu1")
    check("snapshot over ssh", "gpu1: 1 session(s) saved" in r.stdout, r.stdout + r.stderr)
    p = panes_of(latest(V))["sweep:0.0"]
    check("remote id found over ssh", p["resume"]["id"] == "dddddddd-0000-0000-0000-00000000000e", p)
    tm(V, "kill-server")
    subprocess.run(["pkill", "-f", os.path.join(ROOT, "bin")])
    os.remove(os.path.join(hostdir(V), "home", ".calls", "claude"))
    w(os.path.join(hostdir(V), "boot_id"), "boot-9")
    r = rv("tick")
    check("opt-out host: reboot reported, not restored", "gpu1 rebooted: run `revive restore gpu1`" in r.stdout, r.stdout)
    check("...nothing started", tm(V, "has-session", "-t", "sweep").returncode != 0)
    w(os.path.join(hostdir(V), "node"), "gpu1-node02")
    r = rv("restore", "gpu1")
    check("different login node refused", r.returncode == 1 and "--any-node" in r.stderr, r.stdout + r.stderr)
    w(os.path.join(hostdir(V), "node"), "gpu1-node01")
    r = rv("restore", "gpu1")
    check("manual remote restore picks the pre-reboot snapshot", "gpu1/sweep: restored" in r.stdout, r.stdout + r.stderr)
    check("remote claude resumed", wait_for(lambda: "--resume dddddddd-0000-0000-0000-00000000000e --model sonnet" in calls(V, "claude")), calls(V, "claude"))
    lst = rv("list", "gpu1").stdout
    check("list shows snapshots", "node=gpu1-node01" in lst, lst)


def main():
    setup()
    try:
        unit_tests()
        local_flow()
        remote_flow()
    finally:
        for h in ("local", "gpu1"):
            tm(h, "kill-server")
        subprocess.run(["pkill", "-f", os.path.join(ROOT, "bin")])
        shutil.rmtree(ROOT, ignore_errors=True)
    print("\n%d passed, %d failed" % (PASS, FAIL))
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()

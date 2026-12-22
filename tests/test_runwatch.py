#!/usr/bin/env python3
"""Sandbox tests for runwatch: real processes and tmux on private sockets, fake ssh, nvidia-smi,
qselect and qstat. Each fake host has its own HOME and TMUX_TMPDIR. Nothing real is touched."""
import ast, importlib.machinery, importlib.util, json, os, re, shutil, subprocess, sys, tempfile, time

HERE = os.path.dirname(os.path.abspath(__file__))
RW = os.environ.get("RUNWATCH_BIN") or next(
    (p for p in (os.path.join(HERE, "runwatch"), os.path.join(HERE, "..", "runwatch")) if os.path.isfile(p)),
    os.path.join(HERE, "runwatch"))
ROOT = tempfile.mkdtemp(prefix="runwatch-test-")
BIN = os.path.join(ROOT, "bin")
PY = sys.executable
PASS = FAIL = 0
PROCS = []


def check(name, cond, extra=""):
    global PASS, FAIL
    PASS, FAIL = (PASS + 1, FAIL) if cond else (PASS, FAIL + 1)
    print(("ok   " if cond else "FAIL ") + name + ("" if cond or not extra else "  " + str(extra)[:600]))


def w(path, text, mode=0o644):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)
    os.chmod(path, mode)


def home(h):
    return os.path.join(ROOT, "hosts", h, "home")


def henv(h):
    e = dict(os.environ)
    e.update(HOME=home(h), TMUX_TMPDIR=os.path.join(ROOT, "hosts", h, "tmux"), SHELL="/bin/bash",
             PATH=BIN + ":" + os.environ["PATH"], RUNWATCH_SSH=os.path.join(BIN, "ssh"),
             STACKWATCH_CONFIG=os.path.join(ROOT, "config.ini"), USER="alice")
    e.pop("TMUX", None)
    return e


def tm(h, *a):
    return subprocess.run(["tmux"] + list(a), env=henv(h), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          universal_newlines=True)


def rw(*a):
    return subprocess.run([PY, RW] + list(a), env=henv("hub"), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          universal_newlines=True)


def poll():
    r = rw("poll", "--json")
    try:
        return json.loads(r.stdout)
    except ValueError:
        print(r.stdout, r.stderr)
        return []


def wait_for(fn, timeout=8):
    end = time.time() + timeout
    while time.time() < end:
        if fn():
            return True
        time.sleep(0.15)
    return False


def lines_in(path):
    return open(path).read().splitlines() if os.path.exists(path) else []


TRAIN = r'''import os, sys, time
mode, go = sys.argv[1], sys.argv[2]
for s in range(3):
    print("step %d loss %.3f lr 3e-4" % (s, 0.9 - 0.1 * s), flush=True)
if mode == "nan":
    print("step 3 loss nan lr 3e-4", flush=True)
if mode == "stall":
    time.sleep(100000)
while not os.path.exists(go):
    time.sleep(0.1)
if mode == "ok":
    print("epoch 1 val_acc 0.812 val_loss 0.41", flush=True)
    print("saved checkpoint to ckpt/best.pt", flush=True)
    sys.exit(0)
if mode == "oom":
    print("Traceback (most recent call last):")
    print('  File "train.py", line 88, in <module>')
    print("    loss.backward()")
    print("torch.OutOfMemoryError: CUDA out of memory. Tried to allocate 2.00 GiB (GPU 0; 79.1 GiB total)", flush=True)
    sys.exit(1)
if mode == "nccl":
    print("[rank1]:[E ProcessGroupNCCL.cpp:563] Watchdog caught collective operation timeout: WorkNCCL(OpType=ALLREDUCE)")
    print("Traceback (most recent call last):")
    print('  File "train.py", line 120, in <module>')
    print("RuntimeError: NCCL error in: ProcessGroupNCCL.cpp:1275, unhandled system error", flush=True)
    sys.exit(1)
time.sleep(100000)
'''


def setup():
    # fake ssh: run the command locally as that host
    w(os.path.join(BIN, "ssh"), r'''#!/bin/sh
while [ "$1" = "-o" ]; do shift 2; done
h="$1"; shift
d="%s/hosts/$h"
[ -d "$d" ] || { echo "ssh: connect to host $h port 22: No route to host" >&2; exit 255; }
export HOME="$d/home" TMUX_TMPDIR="$d/tmux"
unset TMUX
cd "$HOME"; exec sh -c "$*"
''' % ROOT, 0o755)
    w(os.path.join(BIN, "nvidia-smi"), r'''#!/bin/sh
[ -f "$HOME/gpu.json" ] || { echo "NVIDIA-SMI has failed" >&2; exit 9; }
exec %s - "$@" <<'EOF'
import json, os, sys
g = json.load(open(os.path.expanduser("~/gpu.json")))
a = " ".join(sys.argv[1:])
if "--query-gpu" in a:
    for x in g["gpus"]: print("%%d, %%s, %%d, 1000" %% (x["index"], x["uuid"], x["util"]))
elif "--query-compute-apps" in a:
    for x in g["apps"]: print("%%s, %%d" %% (x["uuid"], x["pid"]))
EOF
''' % PY, 0o755)
    w(os.path.join(BIN, "qselect"), r'''#!/bin/sh
[ -f "$HOME/pbs.json" ] || exit 0
exec %s -c 'import json,os; [print(k) for k,v in json.load(open(os.path.expanduser("~/pbs.json")))["Jobs"].items() if v["job_state"]=="R"]'
''' % PY, 0o755)
    w(os.path.join(BIN, "qstat"), r'''#!/bin/sh
[ "$1" = "--version" ] && { echo "pbs_version = 2026.1"; exit 0; }
exec %s - "$@" <<'EOF'
import json, os, sys
a = sys.argv[1:]
f = "~/pbs_hist.json" if "-x" in a else "~/pbs.json"
try: jobs = json.load(open(os.path.expanduser(f)))["Jobs"]
except OSError: jobs = {}
ids = [x for x in a if not x.startswith("-") and x != "json"]
print(json.dumps({"Jobs": {k: v for k, v in jobs.items() if k.split(".")[0] in ids}}))
EOF
''' % PY, 0o755)
    for h in ("hub", "gpu1", "cluster1"):
        os.makedirs(home(h), exist_ok=True)
        os.makedirs(os.path.join(ROOT, "hosts", h, "tmux"), exist_ok=True)
        w(os.path.join(home(h), ".bash_profile"), 'export PATH="%s:$PATH"\n' % BIN)
    w(os.path.join(home("gpu1"), "train.py"), TRAIN)
    w(os.path.join(ROOT, "config.ini"), """[stackwatch]
public_url = https://sw-hub.your-tailnet.ts.net:8443/
[runwatch]
state_dir = %s/state
hosts = gpu1, cluster1, oldbox, dead
pbs_hosts = cluster1
skip = oldbox
stall_min = 0.02
auto_min_age_min = 0
walltime_warn_min = 10
""" % ROOT)


def spawn_log(h, mode, go, log):
    env = henv(h)
    f = open(os.path.join(home(h), log), "w")
    p = subprocess.Popen([PY, os.path.join(home(h), "train.py"), mode, os.path.join(home(h), go)],
                         stdout=f, stderr=subprocess.STDOUT, env=env, cwd=home(h))
    PROCS.append(p)
    return p


def unit():
    loader = importlib.machinery.SourceFileLoader("rw", RW)
    spec = importlib.util.spec_from_loader("rw", loader)
    m = importlib.util.module_from_spec(spec)
    loader.exec_module(m)
    check("new_lines after anchor", m.new_lines(["a", "b", "c"], ["b", "c", "d", "e"]) == ["d", "e"])
    check("new_lines window scrolled past", m.new_lines(["x", "y"], ["p", "q"]) == ["p", "q"])
    check("OOM wins over plain traceback", m.find_error(["Traceback (most recent call last):", "  x", "torch.OutOfMemoryError: CUDA out of memory."])[0] == "CUDA out of memory")
    check("plain exception", m.find_error(["Traceback (most recent call last):", "  f", "ValueError: bad"])[0] == "Python exception")
    rx = re.compile(m.DEFAULT_METRIC)
    check("nan detected", m.nan_lines(["step 9 loss nan", "step 8 loss 0.3", "val_loss=inf"], rx) == ["step 9 loss nan", "val_loss=inf"])
    check("trainish: script yes, jupyter/tensorboard no",
          m.trainish(["python3", "train.py"]) and m.trainish(["torchrun", "--nproc_per_node=4", "t.py"])
          and m.trainish(["python", "-m", "torch.distributed.run", "t.py"]) and not m.trainish(["python3", "-m", "ipykernel_launcher"])
          and not m.trainish(["python3"]) and not m.trainish(["python", "/usr/bin/tensorboard", "--logdir", "x"]))
    check("walltime parse", m.hms("23:52:10") == 85930 and m.hms("05:00") == 300)
    ctx = m.error_context(["step 1", "Traceback (most recent call last):", '  File "t.py"', "    x()", "KeyError: 'y'", "trailing"], 1)
    check("traceback context ends at the exception", ctx[-1] == "KeyError: 'y'", ctx)
    if sys.version_info < (3, 13):
        try:
            ast.parse(open(RW).read(), feature_version=(3, 6))
            check("grammar parses as Python 3.6", True)
        except SyntaxError as e:
            check("grammar parses as Python 3.6", False, e)


def flow():
    V, P = "gpu1", "cluster1"
    vh = home(V)
    # (a) tmux run that will finish cleanly
    tm(V, "new-session", "-d", "-s", "sweep", "-c", vh, "-x", "200", "-y", "50")
    tm(V, "send-keys", "-t", "sweep", "-l", "%s train.py ok %s/go1" % (PY, vh))
    tm(V, "send-keys", "-t", "sweep", "Enter")
    # (c) tmux run that logs a NaN loss
    tm(V, "new-session", "-d", "-s", "nanrun", "-c", vh, "-x", "200", "-y", "50")
    tm(V, "send-keys", "-t", "nanrun", "-l", "%s train.py nan %s/go3" % (PY, vh))
    tm(V, "send-keys", "-t", "nanrun", "Enter")
    # (b) log-file run that will hit CUDA OOM, (d) one that stalls, (e) an unregistered one (auto) that hits NCCL
    os.makedirs(os.path.join(vh, "runs"), exist_ok=True)
    oom = spawn_log(V, "oom", "go2", "runs/oom.log")
    stall = spawn_log(V, "stall", "nogo", "runs/stall.log")
    auto = spawn_log(V, "nccl", "go5", "runs/auto.log")
    plain = spawn_log(V, "stall", "nogo", "runs/cpu.log")  # python, no GPU: must not be auto-watched
    check("runs printed their first steps",
          wait_for(lambda: all(len(lines_in(os.path.join(vh, "runs", f))) >= 3 for f in ("oom.log", "stall.log", "auto.log"))
                   and "step 2" in tm(V, "capture-pane", "-p", "-t", "sweep").stdout
                   and "loss nan" in tm(V, "capture-pane", "-p", "-t", "nanrun").stdout))

    def pane_python(sess):
        pp = int(tm(V, "display-message", "-p", "-t", sess, "#{pane_pid}").stdout.strip())
        out = subprocess.run(["pgrep", "-P", str(pp)], stdout=subprocess.PIPE, universal_newlines=True).stdout.split()
        return int(out[0]) if out else None
    sweep_pid = pane_python("sweep")
    nan_pid = pane_python("nanrun")
    gpus = [{"index": 0, "uuid": "GPU-a", "util": 93}, {"index": 1, "uuid": "GPU-b", "util": 0},
            {"index": 2, "uuid": "GPU-c", "util": 41}]
    apps = [{"uuid": "GPU-a", "pid": sweep_pid}, {"uuid": "GPU-a", "pid": nan_pid}, {"uuid": "GPU-a", "pid": oom.pid},
            {"uuid": "GPU-b", "pid": stall.pid}, {"uuid": "GPU-c", "pid": auto.pid}]
    w(os.path.join(vh, "gpu.json"), json.dumps({"gpus": gpus, "apps": apps}))

    # cluster1: one running PBS job near walltime (auto), one registered job
    ph = home(P)
    w(os.path.join(ph, "pbs", "splade.o4242"), "epoch 3 ndcg@10 0.391\nepoch 4 ndcg@10 0.402\n")
    w(os.path.join(ph, "pbs", "bm25.o4300"), "indexing shard 7/8\n")
    job = lambda name, used, out: {"Job_Name": name, "job_state": "R", "Resource_List": {"walltime": "01:00:00"},
                                   "resources_used": {"walltime": used}, "Output_Path": "cluster1:" + out}
    w(os.path.join(ph, "pbs.json"), json.dumps({"Jobs": {
        "4242.cluster1-pbs": job("splade-ft", "00:55:00", os.path.join(ph, "pbs", "splade.o4242")),
        "4300.cluster1-pbs": job("bm25-index", "00:10:00", os.path.join(ph, "pbs", "bm25.o4300"))}}))

    r = rw("add", V, "sweep")
    check("add tmux run", r.returncode == 0 and "gpu1:tmux:sweep" in r.stdout, r.stdout + r.stderr)
    rw("add", V, "nanrun")
    rw("add", V, "~/runs/oom.log", "--name", "oom-run")
    rw("add", V, "~/runs/stall.log", "--name", "stall-run")
    rw("add", P, "pbs:4300", "--name", "bm25-index")
    r = rw("add", "oldbox", "main")
    check("oldbox refused (paused)", r.returncode == 1 and "skip" in r.stderr)

    e1 = poll()
    t1 = [e["title"] for e in e1]
    check("poll 1: NaN warning", any(t.startswith("⚠️ NaN loss in nanrun on gpu1") for t in t1), t1)
    check("poll 1: walltime warning for the auto PBS job", any("splade-ft on cluster1: 5 min of walltime left" in t for t in t1), t1)
    check("poll 1: nothing else yet", len(e1) == 2, t1)
    ls = json.loads(rw("list", "--json").stdout)
    names = [(x["host"], x["name"], x["auto"]) for x in ls]
    check("auto-detected the unregistered GPU run", ("gpu1", "train.py", True) in names, names)
    check("registered runs not duplicated as auto", sum(1 for x in names if x[2] and x[0] == "gpu1") == 1, names)
    check("no-GPU python process not auto-watched", not any(str(plain.pid) in str(x["target"]) for x in ls), ls)
    check("registered runs show running", {x["name"]: x["state"] for x in ls}.get("sweep") == "running", ls)

    time.sleep(2.7)
    e2 = poll()
    t2 = [e["title"] for e in e2]
    check("poll 2: stalled run with idle GPU flagged", any(t.startswith("⏸ stall-run stalled on gpu1") and "GPU 1: 0%" in t for t in t2), t2)
    check("poll 2: quiet runs on busy GPUs not flagged", not any("sweep" in t or "oom-run" in t for t in t2), t2)
    check("poll 2: no repeated NaN/walltime", not any("NaN" in t or "walltime" in t for t in t2), t2)

    # things finish / crash
    for g in ("go1", "go2", "go3", "go5"):
        w(os.path.join(vh, g), "")
    w(os.path.join(ph, "pbs.json"), json.dumps({"Jobs": {}}))
    with open(os.path.join(ph, "pbs", "splade.o4242"), "a") as f:
        f.write("=>> PBS: job killed: walltime 3612 exceeded limit 3600\n")
    with open(os.path.join(ph, "pbs", "bm25.o4300"), "a") as f:
        f.write("indexing shard 8/8\nrecall@100 0.873\n")
    hist = {"4242.cluster1-pbs": dict(job("splade-ft", "01:00:12", os.path.join(ph, "pbs", "splade.o4242")), job_state="F", Exit_status=271),
            "4300.cluster1-pbs": dict(job("bm25-index", "00:14:00", os.path.join(ph, "pbs", "bm25.o4300")), job_state="F", Exit_status=0)}
    w(os.path.join(ph, "pbs_hist.json"), json.dumps({"Jobs": hist}))
    check("runs ended", wait_for(lambda: oom.poll() is not None and auto.poll() is not None and pane_python("sweep") is None))
    e3 = poll()
    by = {e["title"]: e for e in e3}
    t3 = list(by)
    fin = [e for e in e3 if e["title"].startswith("🏁 sweep finished on gpu1")]
    check("sweep finished, body has last metrics", fin and "val_acc 0.812" in fin[0]["body"] and fin[0]["kind"] == "done", t3)
    oomv = [e for e in e3 if e["title"] == "❌ oom-run crashed on gpu1: CUDA out of memory"]
    check("OOM crash with the error lines", oomv and oomv[0]["body"].splitlines()[-1].startswith("torch.OutOfMemoryError") and oomv[0]["kind"] == "fail", t3)
    nc = [e for e in e3 if e["title"] == "❌ train.py crashed on gpu1: NCCL error"]
    check("auto run NCCL crash", nc and "RuntimeError: NCCL error" in nc[0]["body"], t3)
    wt = [e for e in e3 if e["title"].startswith("❌ splade-ft crashed on cluster1")]
    check("PBS job killed at walltime: crash with exit status", wt and "271" in wt[0]["title"] + wt[0]["body"] and "walltime" in wt[0]["body"], t3)
    bm = [e for e in e3 if e["title"].startswith("🏁 bm25-index finished on cluster1")]
    check("registered PBS job finished with metric", bm and "recall@100 0.873" in bm[0]["body"], t3)
    check("nanrun still running, not reported ended", not any("nanrun" in t for t in t3), t3)
    ev = e3[0] if e3 else {}
    check("event shape for stackwatch", set(["ts", "kind", "cluster", "job", "title", "body", "source"]) <= set(ev)
          and ev.get("source") == "runwatch" and ev.get("actions", [{}])[0].get("url", "").startswith("https://sw-hub"), ev)
    check("bodies are short", all(len(e["body"].splitlines()) <= 6 for e in e3), [e["body"] for e in e3])

    e4 = poll()
    check("poll 4: no repeats", e4 == [], [e["title"] for e in e4])
    ls = json.loads(rw("list", "--json").stdout)
    st = {x["name"]: x["state"] for x in ls}
    check("auto runs forgotten after reporting", not any(x["auto"] for x in ls if x["host"] == "cluster1") and "train.py" not in st, ls)
    check("registered runs show ended", st.get("sweep") == "ended" and st.get("oom-run") == "ended" and st.get("bm25-index") == "ended", st)
    r = rw("rm", "sweep")
    check("rm", r.returncode == 0 and "sweep" not in [x["name"] for x in json.loads(rw("list", "--json").stdout)])
    stj = json.loads(rw("status", "--json").stdout)
    check("status json grouped by host", "gpu1" in stj and isinstance(stj["gpu1"], list), stj)


def main():
    setup()
    try:
        unit()
        flow()
    finally:
        for p in PROCS:
            p.kill()
        for h in ("hub", "gpu1", "cluster1"):
            tm(h, "kill-server")
        subprocess.run(["pkill", "-f", ROOT])
        shutil.rmtree(ROOT, ignore_errors=True)
    print("\n%d passed, %d failed" % (PASS, FAIL))
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()

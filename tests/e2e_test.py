#!/usr/bin/env python3
"""End-to-end test with mock Slurm + PBS schedulers and fake Claude logs.

Runs everything in a throwaway HOME; touches nothing real. Usage:
    python3 tests/e2e_test.py
"""
import json, os, shutil, socket, subprocess, sys, tempfile, time, urllib.request, urllib.error, datetime as dt

HERE = os.path.dirname(os.path.abspath(__file__))
SW = os.path.join(os.path.dirname(HERE), "stackwatch")
tmp = tempfile.mkdtemp(prefix="sw-test-")
home = os.path.join(tmp, "home")
mock = os.path.join(tmp, "mock")
binp = os.path.join(tmp, "bin")
os.makedirs(home); os.makedirs(mock)
shutil.copytree(os.path.join(HERE, "mockbin"), binp)
# Check an unreachable cluster without starting a real SSH connection.
open(os.path.join(binp, "ssh"), "w").write("#!/bin/sh\necho 'ssh: Could not resolve hostname' >&2\nexit 255\n")
for f in os.listdir(binp):
    os.chmod(os.path.join(binp, f), 0o755)

env = dict(os.environ, HOME=home, MOCK_DIR=mock, PATH=binp + ":" + os.environ["PATH"], NO_COLOR="1",
           XDG_CONFIG_HOME=os.path.join(home, ".config"), XDG_CACHE_HOME=os.path.join(home, ".cache"),
           TMUX_TMPDIR=tmp, NO_PROXY="127.0.0.1,localhost", no_proxy="127.0.0.1,localhost")
env.pop("STACKWATCH_CONFIG", None); env.pop("STACKWATCH_STATE", None); env.pop("TMUX", None)


def sw(*args, stdin=None):
    p = subprocess.run([sys.executable, SW] + list(args), env=env, input=stdin, capture_output=True, text=True, timeout=120)
    if p.returncode != 0:
        print(p.stdout, p.stderr)
        raise SystemExit(f"stackwatch {' '.join(args)} failed")
    return p.stdout


def w(name, text):
    open(os.path.join(mock, name), "w").write(text)


passed = 0


def check(cond, what):
    global passed
    if not cond:
        raise SystemExit("FAIL: " + what)
    passed += 1
    print("  ok", what)


# --- config: two "clusters" that run the probe locally against mock schedulers
os.makedirs(os.path.join(home, ".config", "stackwatch"))
open(os.path.join(home, ".config", "stackwatch", "config.ini"), "w").write("""
[general]
interval = 30
notify_macos = false
[cluster:gpu-node]
host = local
scheduler = slurm
claude = true
[cluster:render-node]
host = local
scheduler = pbs
[cluster:batch-node]
host = batch-node.invalid
[azure]
enabled = false
""")

# --- fake Claude Code logs (with a duplicate line that must be counted once)
now = time.time()
proj = os.path.join(home, ".claude", "projects", "-Users-researcher-sparse")
os.makedirs(proj)
lines = []
for i in range(6):
    ts = dt.datetime.fromtimestamp(now - 3600 * 2 + i * 600, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    lines.append(json.dumps({"type": "assistant", "timestamp": ts, "requestId": f"req_{i}",
                             "message": {"id": f"msg_{i}", "model": "claude-opus-5-5",
                                         "usage": {"input_tokens": 100, "output_tokens": 1000,
                                                   "cache_creation_input_tokens": 2000,
                                                   "cache_read_input_tokens": 10000}}}))
lines.append(lines[-1])  # duplicate
lines.append(json.dumps({"type": "user", "timestamp": "2026-12-18T00:00:00Z", "message": {"content": "hi"}}))
open(os.path.join(proj, "s1.jsonl"), "w").write("\n".join(lines) + "\n")

# --- round 1 scheduler state
w("squeue.txt", "101|train-a|RUNNING|1:00:00|4:00:00|1|gpu01|gpu|gres/gpu:2|2026-12-18T20:00:00\n"
                "102|eval-b|PENDING|0:00|1:00:00|1|(Priority)|gpu|gres/gpu:1|2026-12-18T21:00:00\n")
w("sacct.txt", "90|old-job|COMPLETED|00:10:00|0:0|2026-12-18T10:00:00|cpu\n")
w("pbs_ids.txt", "5001.pbs01\n")
w("pbs_q.json", json.dumps({"Jobs": {"5001.pbs01": {"Job_Name": "whisper-ft", "job_state": "R", "queue": "high",
                                                     "resources_used": {"walltime": "02:00:00"},
                                                     "Resource_List": {"walltime": "24:00:00", "ngpus": 4, "nodect": 1},
                                                     "exec_host": "gpu07/0*4"}}}))
w("pbs_hist_ids.txt", "")

print("round 1")
s1 = json.loads(sw("status", "--json"))
ob, vj, pr = s1["clusters"]["gpu-node"], s1["clusters"]["render-node"], s1["clusters"]["batch-node"]
check(ob["ok"] and ob["scheduler"] == "slurm", "slurm cluster reached")
check([j["state"] for j in ob["jobs"]] == ["RUNNING", "PENDING"], "slurm job states parsed")
check(ob["jobs"][1]["reason"] == "Priority", "pending reason parsed")
check(ob["recent"][0]["id"] == "90", "sacct history parsed")
check(vj["ok"] and vj["jobs"][0]["state"] == "RUNNING" and vj["jobs"][0]["gres"] == "gpu:4", "PBS JSON parsed")
check(not pr["ok"] and "batch-node" == pr["name"], "unreachable cluster reported, not fatal")
cl = s1["claude"]
check(cl["block"] is not None and cl["block"]["tok"][1] == 2 * 6000, "Claude logs: local + remote summaries merged, duplicate skipped")
check(len(ob["disk"]) >= 1, "disk usage parsed")

print("claude hook")
hook_in = json.dumps({"session_id": "abc123", "model": {"display_name": "Opus 5.5"},
                      "workspace": {"current_dir": "/Users/researcher/sparse"}, "context_window": {"used_percentage": 42},
                      "cost": {"total_cost_usd": 1.5},
                      "rate_limits": {"five_hour": {"used_percentage": 81.0, "resets_at": int(now) + 7200},
                                      "seven_day": {"used_percentage": 30.0, "resets_at": int(now) + 86400 * 3}}})
line = sw("claude-hook", stdin=hook_in)
check("5h 81%" in line and "Opus 5.5" in line, f"hook prints a status line: {line!r}")
line2 = sw("claude-hook", "--then", "echo my-own-statusline", stdin=hook_in)
check(line2.strip() == "my-own-statusline", "hook hands off to an existing status line")

print("hooks --install")
sett = os.path.join(home, ".claude", "settings.json")
orig = {"model": "opus", "statusLine": {"type": "command", "command": "printf '%s' \"it's mine\"", "padding": 0},
        "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "true"}]}]}}
json.dump(orig, open(sett, "w")); os.chmod(sett, 0o600)
sw("hooks", "--install")
new = json.load(open(sett))
backups = [f for f in os.listdir(os.path.dirname(sett)) if f.startswith("settings.json.bak-")]
check(len(backups) == 1 and json.load(open(os.path.join(home, ".claude", backups[0]))) == orig, "settings.json backed up first")
check({k: v for k, v in new.items() if k != "statusLine"} == {k: v for k, v in orig.items() if k != "statusLine"}
      and new["statusLine"]["padding"] == 0 and os.stat(sett).st_mode & 0o777 == 0o600, "everything but the command is kept")
got = subprocess.run(new["statusLine"]["command"], shell=True, env=env, input=hook_in, capture_output=True, text=True).stdout
check(got == "it's mine", f"the installed command still shows the old status line, quotes and all ({got!r})")
before = open(sett).read()
check("already installed" in sw("hooks", "--install") and open(sett).read() == before, "a second install changes nothing")
check("5h 81%" in sw("doctor"), "doctor prints the percentages")
open(sett, "w").write("{broken")
p = subprocess.run([sys.executable, SW, "hooks", "--install"], env=env, capture_output=True, text=True)
check(p.returncode == 1 and open(sett).read() == "{broken", "a settings file that isn't valid JSON is left alone")
os.remove(sett)

print("round 2: job 101 finishes, 102 starts, PBS job fails")
w("squeue.txt", "102|eval-b|RUNNING|0:05:00|1:00:00|1|gpu02|gpu|gres/gpu:1|2026-12-18T21:00:00\n")
w("sacct.txt", "90|old-job|COMPLETED|00:10:00|0:0|2026-12-18T10:00:00|cpu\n"
               "101|train-a|COMPLETED|01:30:00|0:0|2026-12-18T22:30:00|gpu\n")
w("pbs_ids.txt", "")
w("pbs_hist_ids.txt", "5001.pbs01\n")
w("pbs_hist.json", json.dumps({"Jobs": {"5001.pbs01": {"Job_Name": "whisper-ft", "job_state": "F", "queue": "high",
                                                        "resources_used": {"walltime": "02:10:00"},
                                                        "Resource_List": {"walltime": "24:00:00"}, "Exit_status": 1}}}))
s2 = json.loads(sw("status", "--json"))
titles = [e["title"] for e in s2["events"]]
check(any("train-a completed on gpu-node" in t for t in titles), "finish event for Slurm job")
check(any("eval-b started on gpu-node" in t for t in titles), "start event for Slurm job")
check(any("whisper-ft failed on render-node" in t for t in titles), "failure event for PBS job (Exit_status 1)")
check(any("Claude 5-hour limit at 81%" in t for t in titles), "Claude threshold event from hook snapshot")
check(s2["claude"]["limits"]["five_hour"]["pct"] == 81.0, "official limits picked up")
check(s2["claude"]["sessions"][0]["dir"] == "sparse", "live Claude session listed")

print("round 3: nothing changes, no duplicate events")
n_before = len(s2["events"])
s3 = json.loads(sw("status", "--json"))
check(len(s3["events"]) == n_before, "no repeated events")

print("claude session hooks")
import socket
host = socket.gethostname().split(".")[0]
ev = lambda **k: sw("claude-event", stdin=json.dumps(dict(session_id="sess9", cwd="/Users/researcher/sparse", **k)))
check(ev(hook_event_name="UserPromptSubmit", prompt="run the sweep") == "", "UserPromptSubmit hook prints nothing")
ev(hook_event_name="Notification", notification_type="permission_prompt", message="Claude needs your permission to use Bash")
s4 = json.loads(sw("status", "--json"))
sess = [x for x in s4["claude"]["sessions"] if x["session"] == "sess9"][0]
check(sess["state"] == "waiting" and s4["claude"]["waiting"] == 1, "waiting session detected")
check(any("Claude needs you on " + host in e["title"] for e in s4["events"]), "needs-you event raised")
stp = os.path.join(home, ".cache", "stackwatch", "claude", "state", f"{host}-sess9.json")
st = json.load(open(stp)); st["turn_start"] = int(time.time()) - 600; json.dump(st, open(stp, "w"))
ev(hook_event_name="Stop", last_assistant_message="**Done.** Sweep launched as job 103.\nDetails...")
s5 = json.loads(sw("status", "--json"))
check(any("Claude finished on " + host in e["title"] and "after 10m" in e["title"] for e in s5["events"]),
      "long-turn finished event raised")
check(any(e.get("body") == "Done. Sweep launched as job 103." for e in s5["events"]), "turn summary kept")
n5 = len(s5["events"])
check(len(json.loads(sw("status", "--json"))["events"]) == n5, "no repeated Claude events")

print("job logs")
logf = os.path.join(mock, "eval-b-102.out")
open(logf, "w").write("\n".join(f"epoch {i} loss {1/(i+1):.3f}" for i in range(200)) + "\n")
w("scontrol.txt", f"JobId=102 JobName=eval-b UserId=x(1) JobState=RUNNING NodeList=gpu02 StdErr={logf} StdOut={logf} WorkDir={mock}\n")
out = sw("logs", "gpu-node", "102", "-n", "5")
check("epoch 199" in out and "epoch 194" not in out and logf in out, "Slurm job log tail via scontrol")
pbsf = os.path.join(mock, "whisper-ft.o5001")
open(pbsf, "w").write("step 1\nstep 2\nfinished\n")
hist = json.load(open(os.path.join(mock, "pbs_hist.json")))
hist["Jobs"]["5001.pbs01"]["Output_Path"] = "gpu07:" + pbsf
w("pbs_hist.json", json.dumps(hist))
out = sw("logs", "render-node", "5001")
check("finished" in out, "PBS job log via Output_Path")

print("renderers")
txt = sw("status", "--cached")
check("train-a" in txt and "81%" in txt and "batch-node" in txt, "terminal view renders")
bar = sw("swiftbar")
check(bar.splitlines()[0].startswith("▶1") and "Open dashboard" in bar, f"swiftbar title: {bar.splitlines()[0]!r}")
check("stackwatch" in sw("demo") and "▶" in sw("demo", "swiftbar"), "demo mode renders")

print("dashboard server")
with socket.socket() as s:
    s.bind(("127.0.0.1", 0))
    port = str(s.getsockname()[1])
srv = subprocess.Popen([sys.executable, SW, "serve", "--port", port], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
try:
    for _ in range(60):
        try:
            page = urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=2).read().decode()
            break
        except Exception:
            time.sleep(0.5)
    api = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/status", timeout=10).read())
    check("<title>stackwatch</title>" in page, "dashboard page served")
    check("gpu-node" in api["clusters"], "dashboard API returns snapshot")
    lg = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/logs?c=gpu-node&j=102&n=3", timeout=30).read())
    check(lg["ok"] and lg["files"][0]["lines"][-1] == "epoch 199 loss 0.005", "dashboard log endpoint")
    req = urllib.request.Request(f"http://127.0.0.1:{port}/api/status", headers={"Host": "evil.example:80"})
    try:
        urllib.request.urlopen(req, timeout=5); blocked = False
    except urllib.error.HTTPError as e:
        blocked = e.code == 403
    check(blocked, "requests with a foreign Host header are refused")
finally:
    srv.terminate()
    srv.wait(timeout=10)

print("init from ssh config")
os.remove(os.path.join(home, ".config", "stackwatch", "config.ini"))
os.makedirs(os.path.join(home, ".ssh"))
open(os.path.join(home, ".ssh", "config"), "w").write(
    "Host gpu-node\n  HostName 10.0.0.1\nHost render-node batch-node\n  User x\nHost github.com\nHost *\n  ServerAliveInterval 30\n")
out = sw("init")
cfg = open(os.path.join(home, ".config", "stackwatch", "config.ini")).read()
check("[cluster:gpu-node]" in cfg and "[cluster:batch-node]" in cfg and ";[cluster:github.com]" in cfg, "init picks cluster hosts")

shutil.rmtree(tmp)
print(f"\nall {passed} checks passed")

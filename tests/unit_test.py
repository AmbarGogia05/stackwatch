#!/usr/bin/env python3
"""Unit checks for GPU-server parsing and events. Usage: python3 tests/unit_test.py"""
from contextlib import redirect_stdout
from io import StringIO
import os, sys
from importlib.machinery import SourceFileLoader
from unittest.mock import patch
sys.argv = ["stackwatch"]
sw = SourceFileLoader("sw", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "stackwatch")).load_module()
passed = 0


def check(cond, what):
    global passed
    if not cond:
        raise SystemExit("FAIL: " + what)
    passed += 1
    print("  ok", what)


secs = {
    "HOST": "os=Linux\nncpu=64\nload=21.4 19.8 18.0\nmem_total_kb=528000000\nmem_avail_kb=264000000\nuptime=99999",
    "GPU": "0, GPU-a, NVIDIA A100-SXM4-80GB, 97, 61200, 81920, 71\n1, GPU-b, NVIDIA A100-SXM4-80GB, 88, 40100, 81920, 66\n"
           "2, GPU-c, NVIDIA A100-SXM4-80GB, 0, 4, 81920, 34",
    "GPUAPPS": "GPU-a|12345|61000|researcher|4000|python scripts/train_big.py --lr 3e-4|python\n"
               "GPU-b|777|40000|rohan|9000|python -m torch.distributed.run x|python",
    "PROCS": "12345 4000 250.0 2048000 python scripts/train_big.py --lr 3e-4\n"
             "  222 9000   0.1    1000 -bash\n"
             "  333  100  99.0    1000 python short.py\n"
             "  444 5000  50.0    1000 /home/researcher/.vscode-server/bin/node server.js\n"
             "  555 7000  80.0 4000000 python -m mypkg.preprocess\n"
             "  666 7000   1.0    1000 python idle_notebook.py",
    "TMUX": "exp1|3|1700000000|1|1700000100",
}
res = {"user": "researcher", "jobs": [], "warnings": []}
sw.parse_hostinfo(secs, res)
hi = res["hostinfo"]
check(hi["ncpu"] == 64 and hi["load"][0] == 21.4 and hi["mem"]["used_pct"] == 50, "load and memory parsed")
check([g["index"] for g in hi["gpus"]] == [0, 1, 2], "three GPUs parsed")
check(hi["gpus"][0]["procs"][0]["mine"] and not hi["gpus"][1]["procs"][0]["mine"], "GPU owner: yours vs another user's")
check(hi["gpus"][1]["procs"][0]["user"] == "rohan" and hi["gpus"][1]["procs"][0]["cmd"] == "torch.distributed.run", "other user's process named")
check([g["free"] for g in hi["gpus"]] == [False, False, True], "only the idle, empty GPU counts as free")
names = [j["name"] for j in res["jobs"]]
check(names == ["train_big.py", "mypkg.preprocess"], f"tracked processes: long-running and busy only ({names})")
check(res["jobs"][0]["where"] == "GPU 0" and res["jobs"][0]["kind"] == "proc", "process tied to its GPU")
check(hi["tmux"][0]["name"] == "exp1" and hi["tmux"][0]["attached"], "tmux parsed")

cfg = sw.Config("/nonexistent")
old = {"clusters": {"gpu-node": {"ok": True, "jobs": res["jobs"], "recent": [], "hostinfo": {"gpus": [dict(g, free=False) for g in hi["gpus"]]}}},
       "claude": {"sessions": []}}
new = {"clusters": {"gpu-node": {"ok": True, "jobs": [], "recent": [], "hostinfo": hi}}, "claude": {"sessions": [], "limits": {}}}
ev = sw.diff_events(cfg, old, new)
titles = [e["title"] for e in ev]
check(any("train_big.py finished on gpu-node" in t for t in titles), "finished-process event")
check(any("1 GPU free on gpu-node" in t for t in titles), "GPU-free event when the first GPU frees up")
ev2 = sw.diff_events(cfg, {"clusters": new["clusters"], "claude": {"sessions": []}}, new)
check(not any("GPU free" in e["title"] for e in ev2), "no repeat while a GPU stays free")
lines = sw.render_hostinfo(hi, "researcher")
check(any("1/3 GPUs free" in l for l in lines) and any("rohan" in l for l in lines), "terminal shows free count and owners")
check(sw.short_cmd("python3 -u /x/y/finetune.py --a") == "finetune.py" and sw.short_cmd("torchrun train.py") == "train.py", "short names")

# --- ssh helpers
import stat, tempfile
tmp = tempfile.mkdtemp(prefix="sw-unit-")
sw.HOME = tmp
os.makedirs(os.path.join(tmp, ".ssh"))
open(os.path.join(tmp, ".ssh", "config"), "w").write(
    "Host hpc\nHost gpu-node gpu-node.example\nHost hpc\n  User x\nHost gpu-node hpc *.example\n")
check(sw.ssh_hosts() == ["hpc", "gpu-node", "gpu-node.example"], "repeated Host entries listed once")
sw.STATE_DIR = os.path.join(tmp, "cache", "stackwatch")
cmd = sw.ssh_base("hpc")
mode = stat.S_IMODE(os.stat(sw.STATE_DIR).st_mode)
check(mode == 0o700 and f"ControlPath={sw.STATE_DIR}/cm-%C" in cmd, "ssh_base makes the state folder first, mode 700")
os.chmod(sw.STATE_DIR, 0o755)
sw.ssh_base("hpc")
check(stat.S_IMODE(os.stat(sw.STATE_DIR).st_mode) == 0o700, "a state folder left open by an older version is tightened")

# --- official limits: a stale redraw must not hide the current number
import time
t0 = int(time.time())
snap = lambda ts, pct, reset: {"ts": ts, "host": "m", "session_id": str(ts), "rate_limits": {"five_hour": {"used_percentage": pct, "resets_at": reset}}}
ccfg = sw.Config("/nonexistent"); ccfg.claude_enabled = False
sw.SNAP_DIR = sw.STATE_SUB = "/nonexistent"
lim = lambda *sn: sw.collect_claude(ccfg, {"x": {"ok": True, "claude_snaps": list(sn)}})["limits"]["five_hour"]["pct"]
check(lim(snap(t0 - 50, 85, t0 + 9000), snap(t0, 27, t0 + 9000)) == 85, "an idle session redrawing an old % doesn't lower the limit")
check(lim(snap(t0 - 50, 85, t0 + 100), snap(t0, 2, t0 + 18000)) == 2, "a new window starts over")

def weekly(pct, reset, host="hook"):
    return {"limits": {"seven_day": {"pct": pct, "resets_at": reset, "seen": t0, "host": host}}}


reset = t0 + 86400
cache = os.path.join(sw.STATE_DIR, "snapshot.json")
sw.write_json(cache, {"ts": t0, "version": "0.8.2", "claude": weekly(70, reset)})
ccfg.claude_warn = [80, 95]
with patch.object(sw, "now", return_value=t0), patch.object(sw, "ensure_dirs"), \
        patch.object(sw, "collect_azure", return_value={}), patch.object(sw, "collect_claude") as limits, \
        patch.object(sw, "notify") as notify:
    def take(reading, **kwargs):
        limits.return_value = reading
        return sw.tick(ccfg, **kwargs)

    first = take(weekly(91, reset), force=False)
    event = first["events"][0]
    check(first["version"] == sw.VERSION and event["resets_at"] == reset and "body" not in event,
          "an upgrade bypasses the old cache and stores a structured reset time")
    check(notify.call_args.args[1] == [event], "the new alert is sent even in the same second as the previous snapshot")
    missing = take({"limits": {}})
    check(missing["claude"]["limits"] == {} and sw.read_json(cache, {})["claude_alerts"] == first["claude_alerts"],
          "the saved alert state survives missing limits without displaying old percentages")
    shifted = take(weekly(92, reset + 3600, host="/usage"))
    lower = take(weekly(65, reset - 3600))
    recovered = take(weekly(93, reset))
    check(all(s["events"] == [event] for s in (shifted, lower, recovered)),
          "hour rounding, missing data, and lower readings do not rearm a threshold")
    higher = take(weekly(96, reset))
    check([e["title"] for e in higher["events"]] == ["Claude weekly limit at 91%", "Claude weekly limit at 96%"],
          "a higher threshold still fires in the same window")
    next_reset = reset + 7 * 86400
    new_window = take(weekly(91, next_reset))
    check([e["resets_at"] for e in new_window["events"]] == [reset, reset, next_reset],
          "a true new window can alert again")
    check(take(weekly(94, reset))["claude_alerts"] == new_window["claude_alerts"],
          "an old source cannot move the alert state back a window")

zone = time.strftime("%Z", time.localtime(reset))
text = sw.render_text({"ts": t0, "configured": True, "events": [event], "clusters": {
    "cpu": {"ok": True, "scheduler": "none", "user": "me", "host": "cpu", "disk": [{"path": "/data", "pct": 10,
                                                                                 "free_gb": 10320038.9}],
            "jobs": [{"id": "1", "name": "worker", "state": "RUNNING", "where": ""}]}}})
check(f" {zone})" in text and "10,078.2 TB free" in text and "server · me@cpu" in text and "gpu server" not in text,
      "terminal uses a named zone for reset events, TB for large disks, and server for a CPU-only host")
ccfg.ntfy_topic = "test-topic"; ccfg.notify_macos = False
with patch.object(sw.urllib.request, "urlopen") as send:
    sw.notify(ccfg, [event])
check(f" {zone})" in send.call_args.args[0].data.decode() and "resets in" in send.call_args.args[0].data.decode(),
      "ntfy uses the hub's named zone for the reset time")

retry_snap = {"ts": t0 - 30, "azure": {"enabled": True, "retry_at": t0}}
with patch.object(sw, "now", return_value=t0 - 1):
    check(all("retrying at " in view(retry_snap, ccfg) for view in (sw.render_text, sw.render_swiftbar)),
          "terminal and SwiftBar show the future Azure retry time")
with patch.object(sw, "now", return_value=t0 + 1):
    check(all("retrying now" in view(retry_snap, ccfg) for view in (sw.render_text, sw.render_swiftbar)),
          "terminal and SwiftBar show an expired Azure retry time as retrying now")

print("doctor")
doctor_config = os.path.join(tmp, "doctor.ini")
with open(doctor_config, "w") as f:
    f.write("[cluster:paused-box]\nenabled = false\n[cluster:active-box]\nhost = local\n[claude]\nlogs =\n")
out = StringIO()
with patch.object(sw, "run_probe", return_value={"ok": False, "error": "mock probe"}) as probe, \
        patch.object(sw.shutil, "which", return_value=None), \
        patch.object(sw, "claude_settings_path", return_value=os.path.join(tmp, "settings.json")), redirect_stdout(out):
    sw.cmd_doctor(sw.Config(doctor_config))
check([c.args[0].name for c in probe.call_args_list] == ["active-box"] and "paused-box: paused" in out.getvalue(),
      "doctor reports paused clusters without probing them")

print("\nall %d unit checks passed" % passed)

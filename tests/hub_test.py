#!/usr/bin/env python3
"""Hub + agent test: an agent pushes signed reports from a mock cluster to a local hub.

Throwaway HOME, local ports only. Usage: python3 tests/hub_test.py
"""
import hashlib, hmac, json, os, shutil, socket, subprocess, sys, tempfile, time, urllib.error, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
SW = os.path.join(os.path.dirname(HERE), "stackwatch")
tmp = tempfile.mkdtemp(prefix="sw-hub-")
mock, binp = os.path.join(tmp, "mock"), os.path.join(tmp, "bin")
os.makedirs(mock)
shutil.copytree(os.path.join(HERE, "mockbin"), binp)
for f in os.listdir(binp):
    os.chmod(os.path.join(binp, f), 0o755)
passed = 0


def check(cond, what):
    global passed
    if not cond:
        raise SystemExit("FAIL: " + what)
    passed += 1
    print("  ok", what)


def env_for(name):
    home = os.path.join(tmp, name)
    os.makedirs(os.path.join(home, ".config", "stackwatch"), exist_ok=True)
    env = dict(os.environ, HOME=home, MOCK_DIR=mock, PATH=binp + ":" + os.environ["PATH"], NO_COLOR="1",
                      XDG_CONFIG_HOME=os.path.join(home, ".config"), XDG_CACHE_HOME=os.path.join(home, ".cache"),
                      NO_PROXY="127.0.0.1,localhost", no_proxy="127.0.0.1,localhost", TMUX_TMPDIR=tmp)
    for key in ("STACKWATCH_CONFIG", "STACKWATCH_STATE", "TMUX"):
        env.pop(key, None)
    return home, env


# --- generate a real bundle and use its secrets
out = os.path.join(tmp, "bundle")
suffix = "hub-fixture." + "ts.net"
settings = os.path.join(tmp, "settings.ini")
with open(settings, "w") as f:
    f.write(f"[azure]\nlocation = centralindia\nsize = Standard_B2als_v2\nresource_group = fixture-group\n"
            f"[tailscale]\nsuffix = {suffix}\n[agents]\nnames = labbox,mac\n")
subprocess.run([sys.executable, SW, "hub", "init", "--settings", settings, "--out", out],
               env=env_for("bundle-home")[1], check=True, capture_output=True)
check(set(os.listdir(out)) == {"agent-mac.ini", "agent-labbox.ini", "cloud-init.yaml", "create-hub.sh",
                              "hub-config.ini", "stackwatch"}, "hub init writes the bundle")
check(os.path.getsize(os.path.join(out, "cloud-init.yaml")) <= 65536, "cloud-init fits Azure's 64 KiB limit")
check('"$TS" ssh "$TARGET"' in open(os.path.join(out, "create-hub.sh")).read(), "create-hub copies stackwatch in over Tailscale")
check(oct(os.stat(os.path.join(out, "hub-config.ini")).st_mode & 0o777) == "0o600", "secret files are private (0600)")

with socket.socket() as dash_socket, socket.socket() as ingest_socket:
    dash_socket.bind(('127.0.0.1', 0))
    ingest_socket.bind(('127.0.0.1', 0))
    HUB_PORT, INGEST_PORT = dash_socket.getsockname()[1], ingest_socket.getsockname()[1]
hub_home, hub_env = env_for("hub")
cfg = open(os.path.join(out, "hub-config.ini")).read()
cfg = cfg.replace("interval = 60", f"interval = 30\nport = {HUB_PORT}").replace("ingest_port = 8766", f"ingest_port = {INGEST_PORT}")
cfg = cfg.replace("enabled = auto ", "enabled = false ").replace("usage = true", "usage = false")
cfg = "\n".join("ntfy_topic =" if l.startswith("ntfy_topic") else l for l in cfg.splitlines())  # no real pushes in tests
open(os.path.join(hub_home, ".config", "stackwatch", "config.ini"), "w").write(cfg)

ag_home, ag_env = env_for("agent")
acfg = open(os.path.join(out, "agent-labbox.ini")).read().replace(f"https://sw-hub.{suffix}", f"http://127.0.0.1:{INGEST_PORT}")
open(os.path.join(ag_home, ".config", "stackwatch", "config.ini"), "w").write(acfg)
secret = [l.split("=", 1)[1].strip() for l in acfg.splitlines() if l.startswith("secret")][0]

open(os.path.join(mock, "squeue.txt"), "w").write("201|sweep-1|RUNNING|0:10:00|2:00:00|1|gpu03|gpu|gres/gpu:1|x\n")
open(os.path.join(mock, "sacct.txt"), "w").write("")

hub = subprocess.Popen([sys.executable, SW, "serve"], env=hub_env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def get(path, host=None):
    req = urllib.request.Request(f"http://127.0.0.1:{HUB_PORT}{path}", headers={"Host": host} if host else {})
    return urllib.request.urlopen(req, timeout=10)


try:
    for _ in range(60):
        try:
            get("/")
            break
        except Exception:
            time.sleep(0.3)
    print("agent push")
    r = subprocess.run([sys.executable, SW, "agent", "--once"], env=ag_env, capture_output=True, text=True, timeout=60)
    check(r.returncode == 0 and "pushed labbox" in r.stdout, f"agent pushes a signed report ({r.stdout.strip()})")
    snap = json.loads(get("/api/status?refresh=1").read())
    ob = snap["clusters"].get("labbox") or {}
    check(ob.get("ok") and ob.get("via") == "labbox" and ob["jobs"][0]["name"] == "sweep-1", "hub shows the pushed jobs")

    print("ingest security")
    body = json.dumps({"agent": "labbox", "sent": time.time(), "every": 120, "reports": {"labbox": {"ok": True}}}).encode()

    def post(b, sig, agent="labbox"):
        req = urllib.request.Request(f"http://127.0.0.1:{INGEST_PORT}/ingest/{agent}", data=b, method="POST",
                                     headers={"X-Stackwatch-Signature": sig, "Content-Type": "application/json"})
        try:
            return urllib.request.urlopen(req, timeout=10).status
        except urllib.error.HTTPError as e:
            return e.code
    check(post(body, "00" * 32) == 403, "wrong signature refused")
    check(post(body, hmac.new(b"guess", body, hashlib.sha256).hexdigest(), agent="intruder") == 403, "unknown agent refused")
    good = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    check(post(body, good) == 200, "correctly signed report accepted")
    check(post(body, good) == 403, "replayed report refused")
    old = json.dumps({"agent": "labbox", "sent": time.time() - 3600, "reports": {}}).encode()
    check(post(old, hmac.new(secret.encode(), old, hashlib.sha256).hexdigest()) == 403, "hour-old report refused")
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{INGEST_PORT}/api/status", timeout=5)
        leaked = True
    except urllib.error.HTTPError:
        leaked = False
    check(not leaked, "the public ingest port serves nothing else")

    print("phone / PWA")
    check(json.loads(get("/manifest.webmanifest").read())["display"] == "standalone", "web app manifest served")
    png = get("/apple-touch-icon.png").read()
    check(png[:8] == b"\x89PNG\r\n\x1a\n" and len(png) > 500, "Home Screen icon is a valid PNG")
    check(b"serviceWorker" in get("/").read() and b"caches" in get("/sw.js").read(), "service worker for offline open")
    check(get("/api/status", host=f"sw-hub.{suffix}:8443").status == 200, "tailnet hostname allowed")
    try:
        get("/api/status", host="attacker.example")
        ok = False
    except urllib.error.HTTPError as e:
        ok = e.code == 403
    check(ok, "foreign hostname refused")

    print("stale agent")
    subprocess.run([sys.executable, SW, "agent", "--once"], env=ag_env, capture_output=True, text=True, timeout=60)
    get("/api/status?refresh=1").read()
    pushed = os.path.join(hub_home, ".cache", "stackwatch", "pushed", "labbox.json")
    rec = json.load(open(pushed)); rec["received"] -= 3600; json.dump(rec, open(pushed, "w"))
    snap = json.loads(get("/api/status?refresh=1").read())
    ob = snap["clusters"]["labbox"]
    check(not ob["ok"] and "no report from the labbox agent" in ob["error"] and ob["last_jobs"], "silent agent shown as stale with last known jobs")
    print("add a server with one command")
    hcfg = os.path.join(hub_home, ".config", "stackwatch", "config.ini")
    open(hcfg, "a").write("")
    txt = open(hcfg).read().replace(f"ingest_url = https://sw-hub.{suffix}", f"ingest_url = http://127.0.0.1:{INGEST_PORT}")
    open(hcfg, "w").write(txt)
    r = subprocess.run([sys.executable, SW, "hub", "add-agent", "gpubox", "--json"], env=hub_env, capture_output=True, text=True)
    res = json.loads(r.stdout)
    check(res["command"].startswith(f"curl -fsSL http://127.0.0.1:{INGEST_PORT}/bootstrap/"), "hub add-agent prints a one-line install")
    url = res["command"].split()[2]
    script = urllib.request.urlopen(url, timeout=10).read().decode()
    check(script.startswith("#!/bin/sh") and "gpubox" in script, "one-time link serves the installer")
    try:
        urllib.request.urlopen(url, timeout=10); reused = True
    except urllib.error.HTTPError:
        reused = False
    check(not reused, "install link works only once")
    box_home, box_env = env_for("gpubox")
    os.remove(os.path.join(box_home, ".config", "stackwatch", "config.ini")) if os.path.exists(os.path.join(box_home, ".config", "stackwatch", "config.ini")) else None
    gpubin = os.path.join(tmp, "gpubin"); shutil.copytree(os.path.join(HERE, "mockgpu"), gpubin)
    for f in os.listdir(gpubin):
        os.chmod(os.path.join(gpubin, f), 0o755)
    box_env.update(PATH=gpubin + ":/usr/bin:/bin", PERSIST="none", MOCK_GPU_PID="4242")
    r = subprocess.run(["sh"], input=script, env=box_env, capture_output=True, text=True, timeout=120)
    check(r.returncode == 0 and "pushed gpubox" in r.stdout, "installer sets up the agent and sends a first report")
    check(os.access(os.path.join(box_home, "bin", "stackwatch"), os.X_OK), "installer put stackwatch in ~/bin")
    snap = json.loads(get("/api/status?refresh=1").read())
    gb = snap["clusters"].get("gpubox") or {}
    gpus = (gb.get("hostinfo") or {}).get("gpus") or []
    check(gb.get("ok") and gb.get("scheduler") == "none" and len(gpus) == 2, "plain GPU server shows up with its GPUs")
    check(gpus[0]["procs"] and gpus[0]["procs"][0]["mine"] and gpus[1]["free"], "GPU owners and free GPUs detected")
    check([t["name"] for t in gb["hostinfo"].get("tmux", [])] == ["exp1", "sweep"], "tmux sessions listed")
    r = subprocess.run([sys.executable, SW, "hub", "remove-agent", "gpubox"], env=hub_env, capture_output=True, text=True)
    snap = json.loads(get("/api/status?refresh=1").read())
    check("gpubox" not in snap["clusters"], "hub remove-agent removes its card")
    r = subprocess.run([sys.executable, SW, "agent", "--once"], env=box_env, capture_output=True, text=True, timeout=60)
    check("403" in r.stdout or "push failed" in r.stdout, "a removed server can no longer push")
finally:
    hub.terminate()
    hub.wait(timeout=10)
    shutil.rmtree(tmp, ignore_errors=True)
print(f"\nall {passed} hub checks passed")

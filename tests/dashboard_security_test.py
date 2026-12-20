#!/usr/bin/env python3
"""Dashboard request-gate tests using a demo snapshot and a private temporary HOME."""
import http.client
import hashlib
import hmac
import importlib.machinery
import importlib.util
import json
import os
import shutil
import socket
import tempfile
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SW = os.path.join(ROOT, "stackwatch")
tmp = tempfile.mkdtemp(prefix="sw-dashboard-", dir="/tmp")
os.environ["HOME"] = tmp
os.environ["XDG_CONFIG_HOME"] = os.path.join(tmp, "config")
os.environ["XDG_CACHE_HOME"] = os.path.join(tmp, "cache")
os.makedirs(os.path.join(os.environ["XDG_CONFIG_HOME"], "stackwatch"))
config_path = os.path.join(os.environ["XDG_CONFIG_HOME"], "stackwatch", "config.ini")
os.environ["STACKWATCH_CONFIG"] = config_path
os.environ["STACKWATCH_STATE"] = os.path.join(tmp, "cache", "stackwatch")

loader = importlib.machinery.SourceFileLoader("stackwatch_dashboard_test", SW)
spec = importlib.util.spec_from_loader(loader.name, loader)
sw = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sw)

passed = 0


def check(condition, what):
    global passed
    if not condition:
        raise SystemExit("FAIL: " + what)
    passed += 1
    print("  ok", what)


def request(method, path, host, headers=None, payload=None, to_port=None):
    h = {"Host": host}
    h.update(headers or {})
    body = json.dumps(payload).encode() if payload is not None else None
    if body is not None:
        h.setdefault("Content-Type", "application/json")
    conn = http.client.HTTPConnection("127.0.0.1", to_port or port, timeout=3)
    conn.request(method, path, body=body, headers=h)
    res = conn.getresponse()
    try:
        data = res.read()
    except ConnectionResetError:
        data = b""
    conn.close()
    return res.status, data


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def start_ingest(public_ingest):
    global port
    dash_port, ingest_port = free_port(), free_port()
    open(config_path, "w").write(
        "[general]\ninterval = 600\n[hub]\nenabled = true\n"
        f"ingest_port = {ingest_port}\npublic_ingest = {'true' if public_ingest else 'false'}\n"
        "ingest_url = https://sw-hub.your-tailnet.ts.net\n[agent:test]\nsecret = test-secret\n")
    cfg = sw.Config()
    sw.tick = lambda cfg, demo=False, force=True: {"ts": int(time.time()), "clusters": {}, "events": []}
    threading.Thread(target=sw.serve, args=(cfg,), kwargs={"port": dash_port}, daemon=True).start()
    port = ingest_port
    end = time.time() + 10
    while time.time() < end:
        try:
            status, _ = request("GET", "/bootstrap/AAAAAAAAAA", "127.0.0.1:" + str(ingest_port),
                                {"Tailscale-Funnel-Request": "?1"}, to_port=ingest_port)
            if status in (200, 403, 404):
                return dash_port, ingest_port
        except OSError:
            time.sleep(.05)
    raise SystemExit("FAIL: ingest listener did not start")


try:
    open(config_path, "w").write("[hub]\nenabled = true\n")
    empty = sw.Config()
    check(empty.control_users == set(), "control_users defaults empty")
    check(not empty.public_ingest, "public_ingest defaults off")
    open(config_path, "w").write("[hub]\nenabled = true\ncontrol_users = alice@example.invalid, bob@example.invalid\n")
    cfg = sw.Config()
    check(cfg.control_users == {"alice@example.invalid", "bob@example.invalid"}, "control_users parses a comma-separated allowlist")
    open(config_path, "w").write("[hub]\nenabled = true\npublic_ingest = true\n")
    check(sw.Config().public_ingest, "public_ingest can be explicitly enabled")

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    threading.Thread(target=sw.serve, args=(cfg,), kwargs={"demo": True, "port": port}, daemon=True).start()
    host = "sw-hub.your-tailnet.ts.net"
    origin = "https://" + host
    until = time.time() + 10
    while time.time() < until:
        try:
            status, _ = request("GET", "/", host)
            if status == 200:
                break
        except OSError:
            time.sleep(.05)
    else:
        raise SystemExit("FAIL: dashboard did not start")

    print("dashboard hosts and Funnel headers")
    check(request("GET", "/", host)[0] == 200, "tailnet Host can read the dashboard")
    check(request("GET", "/api/status", host)[0] == 200, "tailnet Host can read dashboard data")
    payload = {"action": "remote", "cluster": "box", "pid": 42}
    good = {"Origin": origin, "X-Stackwatch": "1", "Tailscale-User-Login": "alice@example.invalid"}
    port_host = host + ":8443"
    code, _ = request("POST", "/api/message", port_host,
                      dict(good, **{"Origin": "https://" + port_host}), payload)
    check(code == 200, "remote Origin matches the complete Host including its port")
    check(request("GET", "/api/status", "evil.example")[0] == 403, "other Hosts remain blocked")
    for path in ("/", "/api/status", "/api/logs?c=x&j=1"):
        code, _ = request("GET", path, host, {"Tailscale-Funnel-Request": "?1"})
        check(code == 403, "Funnel GET is refused for " + path)

    print("message endpoint gates")
    code, body = request("POST", "/api/message", host, good, payload)
    check(code == 200 and json.loads(body).get("note") == "this is demo data", "allowlisted Tailscale identity passes the remote request gate")
    for headers, label in (
        ({"Origin": origin, "Tailscale-User-Login": "alice@example.invalid"}, "missing X-Stackwatch"),
        ({"Origin": "https://other.your-tailnet.ts.net", "X-Stackwatch": "1", "Tailscale-User-Login": "alice@example.invalid"}, "wrong Origin"),
        ({"X-Stackwatch": "1", "Tailscale-User-Login": "alice@example.invalid"}, "missing Origin"),
        ({"Origin": origin, "X-Stackwatch": "1", "Tailscale-User-Login": "eve@example.invalid"}, "unknown login"),
        ({"Origin": origin, "X-Stackwatch": "1", "Tailscale-User-Login": "Alice@example.invalid"}, "login matching is exact"),
    ):
        code, _ = request("POST", "/api/message", host, headers, payload)
        check(code == 403, label + " is denied")
    code, _ = request("POST", "/api/message", host, dict(good, **{"Tailscale-Funnel-Request": "?1"}), payload)
    check(code == 403, "Funnel POST is refused even with an allowed identity")
    check(request("POST", "/api/message", "127.0.0.1:" + str(port),
                  {"Origin": "http://127.0.0.1:" + str(port), "X-Stackwatch": "1"}, payload)[0] == 200,
          "local same-origin message path remains available")
    check(request("POST", "/api/message", "127.0.0.1:" + str(port),
                  {"Origin": "https://evil.example", "X-Stackwatch": "1"}, payload)[0] == 403,
          "local origin check remains enforced")

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        empty_port = sock.getsockname()[1]
    threading.Thread(target=sw.serve, args=(empty,), kwargs={"demo": True, "port": empty_port}, daemon=True).start()
    until = time.time() + 10
    while time.time() < until:
        try:
            status, _ = request("GET", "/", host, to_port=empty_port)
            if status == 200:
                break
        except OSError:
            time.sleep(.05)
    else:
        raise SystemExit("FAIL: loopback-only dashboard did not start")
    check(request("POST", "/api/message", host, good, payload, to_port=empty_port)[0] == 403,
          "empty control_users keeps Tailscale message access loopback-only")

    print("opt-in public ingest Funnel handling")
    _, private_ingest_port = start_ingest(False)
    code, _ = request("GET", "/bootstrap/AAAAAAAAAA", "127.0.0.1:" + str(private_ingest_port),
                      {"Tailscale-Funnel-Request": "?1"}, to_port=private_ingest_port)
    check(code == 403, "Funnel bootstrap GET is blocked by default")
    report = json.dumps({"sent": time.time(), "reports": {}}).encode()
    signature = hmac.new(b"test-secret", report, hashlib.sha256).hexdigest()
    code, _ = request("POST", "/ingest/test", "127.0.0.1:" + str(private_ingest_port),
                      {"Tailscale-Funnel-Request": "?1", "X-Stackwatch-Signature": signature},
                      json.loads(report), to_port=private_ingest_port)
    check(code == 403, "Funnel signed-report POST is blocked by default")

    os.makedirs(sw.BOOT_DIR, exist_ok=True)
    token = "BBBBBBBBBB"
    sw.write_json(os.path.join(sw.BOOT_DIR, token + ".json"),
                  {"name": "test", "secret": "test-secret", "expires": int(time.time()) + 600})
    _, public_ingest_port = start_ingest(True)
    code, body = request("GET", "/bootstrap/" + token, "127.0.0.1:" + str(public_ingest_port),
                         {"Tailscale-Funnel-Request": "?1"}, to_port=public_ingest_port)
    check(code == 200 and b"stackwatch agent installer" in body,
          "explicit public_ingest allows the one-time bootstrap handler")
    report = json.dumps({"sent": time.time(), "reports": {}}).encode()
    signature = hmac.new(b"test-secret", report, hashlib.sha256).hexdigest()
    code, body = request("POST", "/ingest/test", "127.0.0.1:" + str(public_ingest_port),
                         {"Tailscale-Funnel-Request": "?1", "X-Stackwatch-Signature": signature},
                         json.loads(report), to_port=public_ingest_port)
    check(code == 200 and json.loads(body).get("stored") == [],
          "explicit public_ingest allows a correctly signed report")

    print("remote dashboard controls")
    page = sw.DASHBOARD
    check('class="remote"' in page and 'class="start"' in page, "session and server-card controls are present")
    check('action:"remote"' in page and 'action:"start"' in page and 'remote:"Turn on remote control"' in page and 'await post({token:m.token})' in page,
          "remote control and Start Claude use the review/confirm flow")
    check('host==="127.0.0.1"||host==="localhost"' in page and "&&!canControl)continue" in page,
          "local dashboard exposes Start Claude even on an idle server card")
finally:
    shutil.rmtree(tmp, ignore_errors=True)

print(f"\nall {passed} dashboard security checks passed")

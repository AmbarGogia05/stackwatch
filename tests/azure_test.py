#!/usr/bin/env python3
"""Azure caching and back-off against a fake Resource Manager. Usage: python3 tests/azure_test.py"""
import json, os, shutil, sys, tempfile, threading, time
from http.server import BaseHTTPRequestHandler, HTTPServer
from importlib.machinery import SourceFileLoader
from urllib.parse import parse_qs, urlparse

tmp = tempfile.mkdtemp(prefix="sw-azure-")
os.environ.update(STACKWATCH_STATE=os.path.join(tmp, "state"), NO_PROXY="127.0.0.1", no_proxy="127.0.0.1", TZ="UTC")
time.tzset()
sys.argv = ["stackwatch"]
sys.dont_write_bytecode = True
sw = SourceFileLoader("sw", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "stackwatch")).load_module()
passed = 0


def check(cond, what):
    global passed
    if not cond:
        raise SystemExit("FAIL: " + what)
    passed += 1
    print("  ok", what)


RID = "/subscriptions/S/resourceGroups/rg/providers/Microsoft.CognitiveServices/accounts/"
ACCTS = [{"id": RID + n, "kind": k, "location": loc} for n, k, loc in (
    ("aoai-1", "OpenAI", "eastus"), ("aoai-2", "AIServices", "eastus"), ("aoai-3", "OpenAI", "East US"), ("face", "Face", "westus"))]
calls, limit = [], {}


def series(name, dep, total):
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 3600))
    old = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 3 * 86400))
    return {"name": {"value": name}, "timeseries": [{"metadatavalues": [
        {"name": {"value": "modeldeploymentname"}, "value": dep}],
        "data": [{"timeStamp": stamp, "total": total}, {"timeStamp": old, "total": 1000}]}]}


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def go(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        u = urlparse(self.path)
        kind = "cost" if "CostManagement" in u.path else "metrics" if "Insights" in u.path else "accounts"
        query = parse_qs(u.query)
        calls.append((kind, query, self.headers.get("Authorization"), self.headers.get("ClientType")))
        body, code = {}, 200
        if kind in limit:
            code = 429
        elif kind == "accounts":
            page = int(query.get("$skiptoken", ["0"])[0])
            body = {"value": ACCTS if page == 2 else []}
            if page < 3:
                body["nextLink"] = f"{sw.MGMT}{u.path}?api-version=2023-05-01&%24skiptoken={page + 1}"
        elif kind == "metrics":
            body = {"value": [series("ProcessedPromptTokens", "gpt", 50)] if "aoai-1" in u.path
                    else [series("GeneratedTokens", "mini", 7)] if "aoai-2" in u.path else []}
        else:
            body = {"properties": {"columns": [{"name": "Cost"}, {"name": "ServiceName"}, {"name": "Currency"}],
                                   "rows": [[3.5, "Azure OpenAI", "USD"], [1.5, "Storage", "USD"]]}}
        self.send_response(code)
        for k, v in limit.get(kind, {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())
    do_GET = do_POST = go


srv = HTTPServer(("127.0.0.1", 0), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
sw.MGMT = f"http://127.0.0.1:{srv.server_port}"
real_which = shutil.which
sw.shutil.which = lambda n, *a: "/fake/az" if n == "az" else real_which(n, *a)
sw.az = lambda args, timeout=40: {"accessToken": "tok"} if "get-access-token" in args else {"id": "S", "name": "Test sub"}
T = [time.time()]
sw.now = lambda: T[0]
cfg = sw.Config("/nonexistent")
kinds = lambda: [c[0] for c in calls]

a = sw.collect_azure(cfg)
check([r["name"] for r in a["resources"]] == ["aoai-1", "aoai-2", "aoai-3"],
      "discovers AI accounts beyond empty pages and skips other kinds")
check(kinds() == ["accounts"] * 4 + ["metrics"] * 3 + ["cost"], "one cost query however many resources there are")
check(calls[-1][3] == "stackwatch", "the cost query identifies stackwatch as the client type")
check(calls[0][2] == "Bearer tok", "signed with the az CLI's token")
r1, r2 = a["resources"][0], a["resources"][1]
check(len(a["resources"]) == 3 and r1["in24"] == 50 and r1["in7"] == 1050 and r2["deployments"] == {"mini": [0, 1007]},
      "tokens credited to the right resource and deployment")
check(a["cost"] == {"mtd_total": 5.0, "mtd_ai": 3.5, "currency": "USD"}, "cost parsed")

calls.clear()
for _ in range(5):
    T[0] += 90
    sw.collect(cfg, force=True)
check(kinds() == [], "forced refreshes inside refresh_minutes ask Azure nothing")

T[0] += cfg.azure_ttl
limit["cost"] = {"Retry-After": "20", "x-ms-ratelimit-microsoft.costmanagement-entity-retry-after": "240"}
a = sw.collect_azure(cfg)
check(kinds().count("cost") == 1, "one cost query when the cache expires")
check(240 <= a["retry_at"] - T[0] <= 300 and a["retry_at"] % 60 == 0, "waits the longest time Azure asked for, to a whole minute")
check(a["cost"]["mtd_ai"] == 3.5 and not a["errors"], "last good numbers kept, no error shown")
note = "Azure: rate-limited, retrying at " + time.strftime("%H:%M", time.gmtime(a["retry_at"]))
snap = dict(sw.demo_snapshot(), azure=a)
check(note in sw.render_text(snap) and note in sw.render_swiftbar(snap, cfg), f"shown as: {note}")

calls.clear()
T[0] += 200
sw.collect_azure(cfg)
check(kinds() == [], "nothing is sent before the retry time")
limit.clear()
T[0] = a["retry_at"] + 1
a = sw.collect_azure(cfg)
check(kinds() == ["cost"] and "retry_at" not in a, "at the retry time only the missing query is sent, then the note goes away")

T[0] += cfg.azure_ttl + 60
limit["metrics"] = {"Retry-After": "30"}
calls.clear()
a = sw.collect_azure(cfg)
check(kinds() == ["accounts"] * 4 + ["metrics"] and a["resources"][0]["in24"] == 50,
      "a 429 on one resource stops the rest, old token counts stay")
T[0] = a["retry_at"] + 1
limit.clear()
sw.collect_azure(cfg)

limit["accounts"] = {}
waits = []
T[0] += cfg.azure_ttl + 60
for _ in range(3):
    calls.clear()
    a = sw.collect_azure(cfg)
    waits.append(a["retry_at"] - T[0])
    T[0] = a["retry_at"] + 1
check(waits[0] <= 121 and waits[1] > 119 and waits[2] > 239 and kinds() == ["accounts"], "no Retry-After: the wait doubles, other queries held back")
check(sw.retry_after_secs({"Retry-After": sw.email.utils.formatdate(T[0] + 90, usegmt=True)}) > 85, "Retry-After as a date")
shutil.rmtree(tmp)
print("\nall %d azure checks passed" % passed)

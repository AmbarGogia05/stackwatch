#!/usr/bin/env python3
"""Measure the dashboard and its dialogs in Chrome, with a private profile and fake data."""
import json
import os
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.machinery import SourceFileLoader
from pathlib import Path

WIDTHS = (320, 375, 390, 500, 768, 1024, 1440)
ROOT = Path(__file__).resolve().parents[1]
CHROME = next((p for name in ("google-chrome", "chromium", "chromium-browser",
                              "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
               if (p := shutil.which(name))), None)
if not CHROME:
    print("SKIP: no Chrome or Chromium installed")
    raise SystemExit(0)

sw = SourceFileLoader("sw_layout", str(ROOT / "stackwatch")).load_module()
snap = sw.demo_snapshot()
snap["demo"] = False
gpu = snap["clusters"]["gpu-node"]
snap["clusters"]["hub"] = {"ok": True, "scheduler": "none", "user": "dashboard-operator",
                           "host": "extremely-long-hub-hostname-that-must-wrap-inside-its-card",
                           "hostinfo": {}, "claude_sessions": gpu["claude_sessions"], "ai_sessions": gpu["ai_sessions"],
                           "tools": gpu["tools"], "start_ready": gpu["start_ready"]}
script = r"""
const fixture = SNAPSHOT;
window.fetch = async (url, options={}) => {
  if (url.startsWith("api/status")) return new Response(JSON.stringify(fixture));
  const q = JSON.parse(options.body);
  const session=fixture.clusters.hub.ai_sessions.find(x=>x.pid===q.pid);
  return new Response(JSON.stringify({ok:true,token:"mock-review",session,cluster:"hub",
    preview:q.action=="remote"?"/remote-control":q.action=="start"?"Start Codex in "+q.dir:q.text}));
};
render(fixture);
(async()=>{
  const width = Number(new URLSearchParams(location.search).get("w"));
  const assert = (ok, message) => {if(!ok)throw Error(message)};
  function measure(step){
    assert(innerWidth===width,"test iframe width: "+innerWidth);
    assert(Math.max(document.documentElement.scrollWidth,document.body.scrollWidth)<=innerWidth,
           "page scrolls sideways at "+step+": "+document.documentElement.scrollWidth);
    for(const b of document.querySelectorAll("button")){
      if(!b.getClientRects().length)continue;
      const r=b.getBoundingClientRect(), card=b.closest(".card");
      if(width<=500)assert(r.height>=40,"small touch target: "+b.textContent);
      if(card){
        const c=card.getBoundingClientRect();
        assert(r.left>=c.left&&r.right<=c.right&&r.top>=c.top&&r.bottom<=c.bottom,
               "button outside card at "+step+": "+b.textContent);
      }
    }
  }
  try{
    measure("dashboard");
    for(const row of document.querySelectorAll(".sess")){
      const actions=row.querySelector(".sessactions"), info=row.querySelector(".sessinfo"), why=row.querySelector(".sesswhy");
      if(row.dataset.tool==="codex")assert(!row.querySelector(".remote"),"Codex has remote control");
      if(row.textContent.includes("running a task"))assert(!actions,"task has buttons");
      else assert(actions.getBoundingClientRect().top>=info.getBoundingClientRect().bottom,"buttons are not below session details");
      if(why)assert(why.getBoundingClientRect().top>=actions.getBoundingClientRect().bottom &&
                    why.offsetWidth>0 && why.textContent.length>0,"disabled reason is not visible below the buttons");
    }
    for(const item of document.querySelectorAll(".sessdetail, .card h2"))
      assert(item.scrollWidth<=item.clientWidth,"session text or card header overflows");
    for(const [selector,label] of [["[data-tool=codex] button.msg","Send"],["button.remote","Turn on remote control"],["button.start","Start Codex"]]){
      document.querySelector(selector+":enabled").click();
      assert($("#msg").style.display=="flex","dialog did not open: "+selector);
      if(selector!="button.remote"){
        measure(label+" input");
        $("#msgt").value="Review this.";
        $("#msgdir").value="/"+ "very-long-absolute-path".repeat(15);
        $("#msgtool").value="codex";
        await msgNext();
      }
      for(let i=0;MSG.step=="check"&&i<20;i++)await new Promise(r=>setTimeout(r,10));
      assert(MSG.step=="review"&&$("#msgb").textContent==label,"review did not open: "+selector);
      measure(label+" review");
      msgBack();
      if($("#msg").style.display=="flex")msgBack();
    }
    parent.postMessage({width,ok:true},"*");
  }catch(e){parent.postMessage({width,error:e.message},"*")}
})();
"""
fixture = sw.dashboard_html().replace("\nlive();", "\n" + script.replace("SNAPSHOT", json.dumps(snap).replace("</", "<\\/")))
results_page = """<!doctype html><title>stackwatch layout test</title>
<script>
const results = {};
const widths = WIDTHS;
addEventListener("message", e => {
  if (e.origin !== location.origin || !widths.includes(e.data?.width)) return;
  results[e.data.width] = e.data;
  if (widths.every(w => w in results)) {
    fetch("/results", {method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(results)});
  }
});
</script>""".replace("WIDTHS", json.dumps(WIDTHS)) + "".join(
    f'<iframe src="/fixture?w={w}" style="position:absolute;left:0;top:0;border:0;width:{w}px;height:850px"></iframe>'
                       for w in WIDTHS)

finished = threading.Event()
results = {}


class FixtureServer(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        page = fixture if self.path.startswith("/fixture?") else results_page
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(page.encode())

    def do_POST(self):
        if self.path != "/results":
            self.send_error(404)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 65536:
                raise ValueError
            data = json.loads(self.rfile.read(length))
            if not isinstance(data, dict) or any(not isinstance(data.get(str(w)), dict) for w in WIDTHS):
                raise ValueError
        except ValueError:
            self.send_error(400)
            return
        results.update(data)
        self.send_response(204)
        self.end_headers()
        finished.set()


try:
    server = ThreadingHTTPServer(("127.0.0.1", 0), FixtureServer)
except PermissionError:
    print("SKIP: sandbox disallows a loopback fixture server")
    raise SystemExit(0)

with server, tempfile.TemporaryDirectory(prefix="sw-chrome-") as tmp:
    threading.Thread(target=server.serve_forever, daemon=True).start()
    profile = str(Path(tmp) / "profile")
    args = [CHROME, "--headless", "--no-sandbox", "--disable-gpu", "--disable-background-networking",
            "--disable-crashpad-for-testing",
            "--no-first-run", "--no-default-browser-check", "--no-proxy-server", "--window-size=1500,1000",
            f"--user-data-dir={profile}",
            f"http://127.0.0.1:{server.server_port}/"]
    try:
        with (Path(tmp) / "chrome.log").open("w+b") as log:
            proc = subprocess.Popen(args, env=dict(os.environ, HOME=tmp), start_new_session=True,
                                    stdout=log, stderr=subprocess.STDOUT)
            try:
                deadline = time.monotonic() + 60
                while not finished.wait(timeout=min(.25, max(0, deadline - time.monotonic()))):
                    if proc.poll() is not None or time.monotonic() >= deadline:
                        reason = "timed out waiting for layout results" if proc.returncode is None else f"exited {proc.returncode}"
                        log.seek(max(0, os.fstat(log.fileno()).st_size - 4096))
                        raise SystemExit(f"FAIL: Chrome {reason}: {log.read().decode(errors='replace').strip()}")
            finally:
                # The private session has its own process group; do not touch any other Chrome.
                try:
                    os.killpg(proc.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                proc.wait()
    finally:
        server.shutdown()

failures = [f"{w}px: {r.get('error', 'no result')}" for w in WIDTHS
            if not (r := results.get(str(w), {})).get("ok")]
if failures:
    raise SystemExit("FAIL: " + "; ".join(failures))
print("Dashboard and dialog widths and button bounds passed at " + ", ".join(map(str, WIDTHS)) + " px")

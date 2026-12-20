#!/usr/bin/env python3
"""Exercise the dashboard's review and confirm UI in Node with a fake DOM/API."""
import ast
import json
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SW = os.path.join(ROOT, "stackwatch")
if not shutil.which("node"):
    raise SystemExit("FAIL: node is required for dashboard_flow_test.py")

tree = ast.parse(open(SW, encoding="utf-8").read(), filename=SW)
def constant(name):
    return next(ast.literal_eval(node.value) for node in tree.body
                if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name
                                                        for t in node.targets))


dashboard = constant("DASHBOARD").replace("__STACKWATCH_VERSION__", constant("VERSION"))
page_js = dashboard.split("<script>", 1)[1].split("</script>", 1)[0]

HARNESS = r'''
const vm = require("vm");
const assert = require("assert");
const {source, worker, version} = JSON.parse(require("fs").readFileSync(0, "utf8"));
const ids = ["#chips", "#upd", "#main", "#logs", "#logt", "#logb", "#msg", "#msgh", "#msgw",
             "#msgt", "#msgtool", "#msgtoolswhy", "#msgdir", "#msgname", "#msgr", "#msgn", "#msgb", "#msgx", "#azureRetry"];
const nodes = Object.fromEntries(ids.map(id => [id, {style:{}, dataset:{}, value:"", textContent:"", innerHTML:"", disabled:false,
                                                  focus:()=>{}}]));
const clicks = [];
const document = {hidden:false, querySelector:s => nodes[s], addEventListener:(n,fn) => {if(n === "click") clicks.push(fn)}};
const session = {pid:41, start:"pstart", session_id:"session-41", cwd:"/home/me/project", name:"work",
                 tmux:{session:"work", where:"0.0"}, secs:40, last:Date.now()/1000, status:"idle"};
const codex = {...session,tool:"codex",pid:43,session_id:"",tmux:{session:"codex",where:"0.0"}};
let time = Date.parse("2026-12-20T12:00:00Z");
class FakeDate extends Date {
  constructor(...args) { super(...args.length ? args : [time]); }
  static now() {return time}
}
const t = time/1000;
const snapshot = {demo:false, ts:t, version, configured:true,
  azure:{enabled:true, retry_at:t+60, ts:t},
  events:[{kind:"warn", ts:t, resets_at:t+3600, title:"Limit warning", body:"hub clock text"}],
  claude:{sessions:[], has_events:false},
  clusters:{box:{ok:true, scheduler:"none", user:"me", host:"box", jobs:[], recent:[], hostinfo:{},
    disk:[{path:"/scratch", pct:8, free_gb:2048}],
    tools:{claude:true,codex:true,shell:false}, start_ready:{python3:true,tmux:true},
    warnings:[], claude_sessions:[session, {...session,pid:42,why:"<permission prompt>"}],
    ai_sessions:[session,{...session,pid:42,why:"<permission prompt>"},codex,{...codex,pid:44,kind:"exec"}]}}};
const calls = [];
let status = snapshot, failStatus = false, offline = false;
async function fetch(url, options={}) {
  if (url.startsWith("api/status")) {
    assert.strictEqual(options.cache, "no-store");
    return {ok:!failStatus, headers:new Headers(offline?{"X-Stackwatch-Offline":"1"}:{}), json:async()=>status};
  }
  assert.strictEqual(url, "api/message");
  const q = JSON.parse(options.body); calls.push(q);
  if (q.token === "remote-review") return {json:async()=>({ok:true, note:"", session, name:"", dir:""})};
  if (q.token === "start-review") return {json:async()=>({ok:true, note:"", name:"project-start", dir:"/srv/project"})};
  if (q.token === "message-review") return {json:async()=>({ok:true})};
  if (q.action === "remote") return {json:async()=>({ok:true, token:"remote-review", action:"remote", cluster:"box",
    session, text:"/remote-control", preview:"/remote-control"})};
  if (q.action === "start") return {json:async()=>({ok:true, token:"start-review", action:"start", cluster:"box",
    name:q.name, dir:q.dir, preview:`Start Codex in ${q.dir} as detached tmux session ${q.name} on box.`})};
  if (q.text) return {json:async()=>({ok:true, token:"message-review", cluster:"box", session:q.pid===43?codex:session, text:q.text})};
  throw new Error("unexpected API request: " + JSON.stringify(q));
}
async function click(selector, button) {
  const event = {target:{closest:s => s === selector ? button : null}};
  for (const fn of clicks) await fn(event);
}
let reloads = 0, retryTimeout;
const store = new Map();
const context = {document, navigator:{}, location:{hostname:"127.0.0.1", protocol:"http:", reload:()=>reloads++}, fetch,
                 sessionStorage:{getItem:k=>store.get(k), setItem:(k,v)=>store.set(k,v)},
                 snapshot, setInterval:()=>0, setTimeout:(fn)=>{retryTimeout=fn}, clearTimeout:()=>{}, console,
                 Date:FakeDate, Math, Intl, URL, encodeURIComponent};
vm.createContext(context);
vm.runInContext(source, context);
(async()=>{
  vm.runInContext("render(snapshot)", context);
  assert.match(nodes["#main"].innerHTML, /server · me@box/);
  assert.match(nodes["#main"].innerHTML, /2\.0 TB free/);
  assert.match(nodes["#main"].innerHTML, /disabled aria-describedby="why-box-42"/);
  assert.match(nodes["#main"].innerHTML, /id="why-box-42">&lt;permission prompt&gt;/);
  const codexRows = nodes["#main"].innerHTML.split('data-tool="codex"').slice(1);
  assert.strictEqual(codexRows.length, 2);
  assert.match(codexRows[0], /class="msg"/);
  assert.doesNotMatch(codexRows[0], /class="remote"/);
  assert.match(codexRows[1], /running a task/);
  assert.doesNotMatch(codexRows[1], /class="(remote|msg)"/);
  assert.doesNotMatch(nodes["#main"].innerHTML, /Add the session hooks|hub clock text/);
  const viewerTime = new Date((t+3600)*1000).toLocaleTimeString([], {hour:"2-digit",minute:"2-digit"});
  assert.ok(nodes["#main"].innerHTML.includes("("+viewerTime+")"));
  assert.strictEqual(new Date((t+3600)*1000).getHours(), 18); // viewer in India, fixture times are UTC
  assert.match(nodes["#azureRetry"].textContent, /retrying at/);
  time += 60001; retryTimeout();
  assert.match(nodes["#azureRetry"].textContent, /retrying now/);

  await click("button.remote", {dataset:{c:"box", p:"41"}});
  assert.strictEqual(calls.length, 1); // checked immediately, and only a review request
  assert.strictEqual(nodes["#msgr"].textContent, "/remote-control");
  assert.match(nodes["#msgn"].textContent, /tmux work:0\.0 on box/);
  assert.strictEqual(nodes["#msgb"].textContent, "Turn on remote control");
  await vm.runInContext("msgNext()", context);
  assert.match(nodes["#msgn"].textContent, /Claude may ask you once .*session.s own terminal/);

  await click("button.start", {dataset:{c:"box"}});
  assert.strictEqual(nodes["#msgtool"].value, "claude");
  assert.match(nodes["#msgtool"].innerHTML, /value="shell" disabled>Login shell — No executable login shell/);
  assert.match(nodes["#msgtoolswhy"].textContent, /No executable login shell/);
  nodes["#msgtool"].value = "codex";
  nodes["#msgdir"].value = "/srv/project";
  nodes["#msgname"].value = "project-start";
  await vm.runInContext("msgNext()", context);
  assert.strictEqual(calls.at(-1).tool, "codex");
  assert.match(nodes["#msgr"].textContent, /Start Codex in \/srv\/project/);
  assert.strictEqual(nodes["#msgb"].textContent, "Start Codex");
  await vm.runInContext("msgNext()", context);
  assert.strictEqual(nodes["#msgn"].textContent, "Codex started in tmux project-start.");

  await click("button.msg", {dataset:{c:"box", p:"43"}});
  assert.strictEqual(nodes["#msgh"].textContent, "Message Codex on box");
  nodes["#msgt"].value = "hello";
  status = {...snapshot, version:"next"};
  await vm.runInContext("load()", context);
  assert.strictEqual(reloads, 0, "don't reload while a dialog is open");
  assert.strictEqual(nodes["#msgt"].value, "hello");
  await vm.runInContext("msgNext()", context);
  assert.strictEqual(calls.at(-1).pid, 43);
  assert.strictEqual(nodes["#msgr"].textContent, "hello");
  assert.strictEqual(nodes["#msgb"].textContent, "Send");
  await vm.runInContext("msgNext()", context);
  assert.strictEqual(nodes["#msgn"].textContent, "Sent.");
  vm.runInContext("msgBack()", context);
  document.activeElement = {matches:()=>true};
  await vm.runInContext("load()", context);
  assert.strictEqual(reloads, 0, "don't reload while typing");
  document.activeElement = null;
  nodes["#logs"].style.display = "flex";
  await vm.runInContext("load()", context);
  assert.strictEqual(reloads, 0, "don't reload while logs are open");
  nodes["#logs"].style.display = "none";
  offline = true;
  await vm.runInContext("load()", context);
  assert.strictEqual(reloads, 0, "don't reload to the version of an offline snapshot");
  assert.match(nodes["#upd"].textContent, /Data is old · snapshot from .* · refresh failed/);
  offline = false;
  await vm.runInContext("load()", context);
  await vm.runInContext("load()", context);
  assert.strictEqual(reloads, 1, "reload only once for a given version mismatch");

  status = {...snapshot, ts:t-180};
  await vm.runInContext("load()", context);
  assert.match(nodes["#upd"].textContent, /Data is old · snapshot from .*4m ago/);
  status = snapshot;
  await vm.runInContext("load()", context);
  assert.match(nodes["#upd"].textContent, /^updated /);
  failStatus = true;
  await vm.runInContext("load()", context);
  assert.match(nodes["#upd"].textContent, /Data is old · snapshot from .* · refresh failed/);
  vm.runInContext("SNAP={}", context);
  await vm.runInContext("load()", context);
  assert.match(nodes["#upd"].textContent, /no snapshot available/);

  assert.deepStrictEqual(calls, [
    {cluster:"box", action:"remote", pid:41, start:"pstart", session_id:"session-41"},
    {token:"remote-review"},
    {cluster:"box", action:"start", dir:"/srv/project", name:"project-start", tool:"codex"},
    {token:"start-review"},
    {cluster:"box", pid:43, start:"pstart", session_id:"", text:"hello"},
    {token:"message-review"}
  ]);

  vm.runInContext(`render({...snapshot,clusters:{box:{...snapshot.clusters.box,ai_sessions:undefined,tools:undefined}}})`, context);
  assert.match(nodes["#main"].innerHTML, /AI sessions/);
  assert.doesNotMatch(nodes["#main"].innerHTML, /data-tool="codex"/);
  await click("button.start", {dataset:{c:"box"}});
  assert.strictEqual(nodes["#msgb"].disabled, true);
  assert.match(nodes["#msgtoolswhy"].textContent, /fresh probe/);

  const listeners = {}, cache = new Map();
  let network = new Response("live");
  vm.runInNewContext(worker, {
    self:{addEventListener:(n,fn)=>listeners[n]=fn}, location:{origin:"https://test.invalid"},
    caches:{open:async()=>({put:async(k,r)=>cache.set(k,r),match:async k=>cache.get(k)?.clone()})},
    fetch:async(req,opts)=>{assert.strictEqual(opts.cache,"no-store"); if (!network) throw Error("offline"); return network.clone()},
    Headers, Response, URL
  });
  async function swFetch(path){
    let response, wait;
    listeners.fetch({request:{url:"https://test.invalid"+path,method:"GET"},
      respondWith:p=>response=p, waitUntil:p=>wait=p});
    const r=await response; await wait; return r;
  }
  cache.set("/",new Response("previous version"));
  assert.strictEqual(await (await swFetch("/index.html")).text(),"live");
  assert.strictEqual(await (await swFetch("/api/status?refresh=1")).text(),"live");
  network = new Response("server error",{status:503});
  assert.strictEqual((await swFetch("/api/status")).status,503);
  network = null;
  assert.strictEqual(await (await swFetch("/")).text(),"live");
  const cached=await swFetch("/api/status");
  assert.strictEqual(cached.headers.get("X-Stackwatch-Offline"),"1");
  assert.strictEqual(await cached.text(),"live");
  process.stdout.write("dashboard dialog, sizing labels, stale data, version and service worker checks passed\n");
})().catch(e => { console.error(e); process.exitCode = 1; });
'''

result = subprocess.run(["node", "-e", HARNESS],
                        input=json.dumps(dict(source=page_js, worker=constant("SERVICE_WORKER"), version=constant("VERSION"))),
                        env=dict(os.environ, TZ="Asia/Kolkata"), capture_output=True, text=True, timeout=15)
if result.returncode:
    sys.stderr.write(result.stdout + result.stderr)
    raise SystemExit(result.returncode)
print(result.stdout.strip())

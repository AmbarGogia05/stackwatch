# runwatch: integrate into stackwatch (for Codex)

runwatch watches training runs from the hub and reports what happens to them as stackwatch events.

**Which runs it watches:**
- Runs you register: a tmux session or pane, a log file, or a PBS job.
- Long-running python/torchrun processes that use a GPU. It finds these on its own.
- Your running PBS jobs on PBS hosts. It finds these on its own too.

**What it reports, checked once per stackwatch poll:**

| event | kind | when |
|---|---|---|
| `🏁 NAME finished on HOST after 3.2 h` | done | the process is gone and no error is in the tail; the body holds the last metric lines |
| `❌ NAME crashed on HOST: REASON` | fail | the process is gone and the tail has a traceback, CUDA OOM, NCCL error, CUDA error, Killed or segfault, or the PBS exit status is not zero; the body holds the lines around the error |
| `⚠️ NaN loss in NAME on HOST` | warn | a metric line shows nan or inf |
| `⏸ NAME stalled on HOST: no output for 34 min, GPU 1: 0%` | warn | no new output for `stall_min` minutes while the run's GPUs are idle; if there's no GPU info, the wait is twice as long |
| `⏳ NAME on HOST: 8 min of walltime left` | warn | a PBS job is within `walltime_warn_min` of its walltime |
| `⚠️ NAME on HOST logged a NCCL error (still running)` | warn | an OOM, NCCL or CUDA error appears in a run that is still alive, which often means it's hung |

Each event fires once per run. A stall is reported again only after the run prints something new and then goes quiet again. Auto-detected runs are dropped once their end has been reported. Registered runs stay in the list as `ended` until `runwatch rm`.

**Version:** 0.1.0. Uses only the standard library. The host-side probe (`_probe`) works on Python 3.6 and later, and is piped over SSH like revive's. It only reads: it never kills, restarts or writes anything on a server.

## Ground rules

- Work in `~/dev/stackwatch`. This is the VM work copy, which already has revive and the notify-batching change. Don't edit `/opt/stackwatch`.
- This is additive. Don't change existing collectors, events or notify behaviour, except for wiring in runwatch's events.
- List any paused hosts in `[runwatch] skip`, as shown with `oldbox` below. The skip list is empty by default.
- No kill or restart actions. The only ntfy action is a view-dashboard button.
- Run the tests before and after: `python3 tests/test_runwatch.py` must report `0 failed`. They start real processes and tmux sessions on private sockets under a temp folder, use fake `ssh`, `nvidia-smi`, `qselect` and `qstat`, and touch nothing real.

## Files

| file | where it goes |
|---|---|
| `runwatch` | `~/dev/stackwatch/runwatch`, installed as `/opt/stackwatch/runwatch` (mode 755) |
| `test_runwatch.py` | `~/dev/stackwatch/tests/test_runwatch.py` (finds `../runwatch` itself, or set `RUNWATCH_BIN`) |
| this file | `~/dev/stackwatch/docs/runwatch.md` |

Keep `runwatch` as its own file, like `revive`. The remote probe pipes the file's own source over SSH.

## Wire-up in stackwatch

1. **Events.** In the poll loop, right where the other events are collected and before the per-poll batching and notify step, run `/opt/stackwatch/runwatch --config <config path> poll --json`. It prints a JSON list of events. Append them to the poll's event list.
   - Each event has stackwatch's usual fields: `ts`, `kind` (done/fail/warn), `cluster` (the host), `job`, `title` and `body`.
   - It also has `source: "runwatch"`, `run` (the run's name) and, optionally, `actions`.
   - Put a timeout on the subprocess, for example 120 s. On failure, log it and carry on.
2. **ntfy action.** When an event has `actions`, map `[{"action":"view","label":"Dashboard","url":U}]` to the ntfy header `Actions: view, Dashboard, U`. The URL comes from `[runwatch] dashboard_url`, or falls back to `[stackwatch] public_url`. Keep the batching change's behaviour: if several events go out in one push, one Dashboard button is enough.
3. **Dashboard (optional).** `runwatch status --json` returns `{host: [{name, type, target, state (running|waiting|stalled|ended), auto, quiet_s, gpu, last}]}`. Show it as a "Runs" card per server, next to the existing jobs and GPU view.
4. **CLI passthrough.** Add `stackwatch runs ...`, which execs `/opt/stackwatch/runwatch --config <path> ...`, so that `stackwatch runs add gpu1 sweep` works.
5. **SSH.** Set `[runwatch] ssh` to the same options stackwatch uses for your cluster servers, including ControlMaster, so the probe shares its connection. The `RUNWATCH_SSH` environment variable overrides it.
6. **Don't double-report.** stackwatch already emits `done` and `fail` for PBS jobs, and `done` for tracked GPU processes. When runwatch watches the same job or process (same host and the same PBS id or pid), drop stackwatch's generic event for it and keep runwatch's richer one. The `job` field is `HOST:pbs:ID` or `HOST:pid:PID` (registered logs use `HOST:log:PATH`).

## Config: new `[runwatch]` section

```ini
[runwatch]
# state_dir = /var/lib/stackwatch/runwatch   ; default if writable, else ~/.local/state/stackwatch/runwatch
hosts = gpu1, cluster2, cluster1 ; probed every poll (auto-detection + registered runs)
pbs_hosts = cluster1, cluster2  ; also pick up the user's running PBS jobs
skip = oldbox                  ; never probed (paused)
auto = yes                     ; auto-detect GPU python/torchrun processes
auto_min_age_min = 10          ; ignore processes younger than this
stall_min = 30
gpu_idle_pct = 5
walltime_warn_min = 10
lines = 60                     ; tail length per run
# metric_regex = ...           ; default matches loss/val_loss/acc/f1/ndcg@k/mrr/recall@k/bleu/wer/ppl/reward
# dashboard_url = https://sw-hub.<tailnet>.ts.net:8443/
# ssh = ssh -o BatchMode=yes -o ConnectTimeout=10
```

## Commands

```
runwatch add HOST TARGET [--name N] [--metric-regex R]
    TARGET: tmux session or pane (sweep, sweep:0.1), log file (~/runs/x.log), PBS job (pbs:12345)
runwatch rm NAME
runwatch list [--json]
runwatch poll [--json]
runwatch status --json
```

## How it decides

- **Alive:**
  - A tmux target is alive while a non-shell process runs under its pane.
  - A log target is alive while the process writing it is alive. runwatch pins the writer's pid the first time it sees one.
  - An auto-detected process is alive while its pid has the same command line.
  - A PBS job is alive while it's in `qselect -s R`.
- **Ended:** the run was seen alive and now isn't. For PBS jobs, the exit status comes from `qstat -x -f -F json` (job history).
- **Auto-detection** picks a process only if all of these hold:
  - It's owned by the SSH user, older than `auto_min_age_min`, and is a python or launcher process running a script or module. It is not Jupyter, TensorBoard, pip or stackwatch's own tools.
  - It, or one of its children, shows up in `nvidia-smi --query-compute-apps`.
  - It isn't already covered by a watched run. Only the topmost process of a torchrun tree counts.
  - Its log is its stdout or stderr file if that's a file. Otherwise it's the tmux pane it runs in.

## Test on the VM after deploying (safe order)

1. `runwatch list`, then `runwatch poll`, with `hosts = gpu1` only. Check which runs it auto-detects and that the names look right.
2. Register a real tmux run with `runwatch add gpu1 <session>`, then run `runwatch status --json`.
3. Add cluster1 and cluster2 and check the PBS jobs it picks up. Watch that `qstat -x` works there; if job history is off, finished jobs show no exit status.
4. Wire up the events and push one test event through the batching path. Use the existing notify-test if there is one.

## Not tested for real (only with fakes)

- Real `nvidia-smi` output on gpu1, including that the processes there show up in compute-apps, which needs the same user or root.
- Real PBS Pro JSON from `qstat -f -F json` and `qstat -x` on cluster1 and cluster2, the `Output_Path` format, and whether output files are readable while a job runs. PBS often spools output until the job ends, so walltime and exit checks work but live tails may be empty.
- Whether `/proc/<pid>/fd` is readable for the user's own processes on the cluster nodes, which writer detection for log files needs.
- The ntfy Actions header and how it combines with the batching change.
- Load: one SSH call per host per poll, with a tail of 60 lines per run.

## Workspace integration

The poller runs on notification polls when the config contains a `[runwatch]`
section. See [the proposed hub config](runwatch-config.ini) for the SSH
multiplexing options. The dashboard URL also falls back to the hub's existing
`[hub] public_url`. `runwatch add` refuses hosts listed in `skip`.
The dashboard shows runwatch events in Recent events; use
`stackwatch runs status --json` for the current run list.

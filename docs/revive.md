# revive: integrate into stackwatch (for Codex)

**What it does:** brings tmux sessions back after a reboot, on the VM and on opt-in servers. That includes the Claude Code and Codex sessions running inside them.
- Every 5 minutes it saves a snapshot of every tmux session: windows, panes, folders and layout. For each pane it records what runs there:
  - Claude, with its session id
  - Codex, with its session id
  - a shell
  - any other command
- After a reboot it recreates the missing sessions:
  - Claude comes back with `claude --resume <id>`, or with `--continue` when only one Claude ran in that folder.
  - Codex comes back with `codex resume <id>`.

**Version:** 0.1.0. Uses only the standard library. The parts that run on the servers (`_probe`, `_apply`) work on Python 3.6 and later.

## Ground rules for this integration

- Work in `~/dev/stackwatch`. Never edit `/opt/stackwatch/stackwatch` directly. Deploy the way stackwatch is normally deployed.
- This is additive. Don't change how the existing `start`, `remote`, session listing or tmux handling behave.
- Restore never touches a tmux session that already exists.
- Restore never reruns:
  - a plain command, such as a training job: it only reopens a shell in that folder and puts `was: <cmd>` in the pane title
  - `claude -p`
  - `codex exec` or `codex review`
- List any paused hosts in `[revive] skip`, as shown with `oldbox` below. The skip list is empty by default.
- Run the tests before and after: `python3 test_revive.py` must report `60 passed, 0 failed`. The tests use private tmux sockets and fake `claude`, `codex` and `ssh`, and they touch nothing real.

## Files

| file | where it goes |
|---|---|
| `revive` | `~/dev/stackwatch/revive`, installed next to stackwatch as `/opt/stackwatch/revive` (mode 755) |
| `test_revive.py` | `~/dev/stackwatch/tests/test_revive.py` (finds `../revive` itself, or set `REVIVE_BIN`) |
| this file | `~/dev/stackwatch/docs/revive.md` |

Keep `revive` as its own file. Remote probes pipe the file's own source over SSH (`ssh HOST python3 - _probe <b64>`), so it has to stay a standalone script with no imports from stackwatch.

## Wire-up (small, in stackwatch)

1. **Subcommand passthrough.** Add `stackwatch revive ...`, which execs `/opt/stackwatch/revive --config <stackwatch's config path> ...` with the same arguments.
2. **SSH.** revive uses `[revive] ssh` (default `ssh -o BatchMode=yes -o ConnectTimeout=10`), or the `REVIVE_SSH` environment variable. Point it at the same SSH options stackwatch already uses for your cluster servers, including ControlMaster and the OpenVPN routing, so both tools reach hosts the same way. If stackwatch has an `ssh_base(host)` helper, put its options into `[revive] ssh` rather than duplicating host logic.
3. **tmux socket.** If stackwatch's `start` uses a named socket (`tmux -L NAME`), set `[revive] socket = NAME`. If it uses the default socket, leave it empty.
4. **Dashboard (optional).** `revive status --json` prints `{host: {snapshot_age_s, node, sessions, claude, codex, last_restore}}`. Show it on the existing server view, for example as "sessions saved 3 min ago, restored after reboot at 09:12". Read it with a subprocess call. Don't import revive.
5. **Alerts (optional).** `revive tick` prints one line per event, for example `local rebooted: restored 4 tmux session(s)` or `gpu1 rebooted: run "revive restore gpu1" ...`. If stackwatch runs the tick, send those lines through the existing ntfy path. If systemd runs it (step 6), stackwatch can tail `<state_dir>/revive.log` instead.
6. **systemd on the VM.** `revive units --user <tmux user> --bin /opt/stackwatch/revive` prints `revive.service` and `revive.timer`. Install both, then run `systemctl daemon-reload` and `systemctl enable --now revive.timer`.
   - The service must run as the user who owns the tmux sessions, not as root or the stackwatch service user.
   - `KillMode=process` is required. Without it, systemd kills any tmux server that the oneshot started.
   - Keep `After=network-online.target`. If the OpenVPN unit has a name, add `After=` and `Wants=` for it too. Remote probes that fail before the VPN is up just retry on the next tick.
7. **Claude session ids (recommended).** stackwatch already installs Claude hooks. In its SessionStart handler, also run `revive hook-record` with the same hook JSON on stdin. Or call the equivalent logic: walk up from the hook process to the `claude` ancestor and write `{"session_id": ..., "cwd": ...}` to `~/.local/state/revive/claude/<claude pid>.json`. That makes resume exact. Without it, revive matches sessions by folder: it uses the newest transcript in `~/.claude/projects/<folder>/` modified since the process started. That match is labelled `guess` when several Claudes share one folder.

## Config: new `[revive]` section in /etc/stackwatch/config.ini

```ini
[revive]
# state_dir = /var/lib/stackwatch/revive   ; default if writable, else ~/.local/state/stackwatch/revive
local = yes                ; snapshot this VM
hosts = gpu1, cluster1, cluster2 ; opt-in servers to snapshot over SSH
auto_restore = local       ; hosts restored without asking after a reboot; others just get an alert
skip = oldbox              ; example of a paused host
keep = 12                  ; snapshots kept per host, plus the newest from each of the last 3 boots
# socket =                 ; tmux -L name, if stackwatch uses one
# ssh = ssh -o BatchMode=yes -o ConnectTimeout=10
# exclude_sessions =       ; tmux session names to ignore
# remote_control = no      ; after resuming a Claude, also type /remote-control into it
# rc_delay = 8             ; seconds to wait before that
# claude_bin = claude
# codex_bin = codex
```

The state dir must be writable by the user that `revive.service` runs as.

## Commands

```
revive snapshot [HOST...]      save now ("local" = this VM)
revive list [HOST]             saved snapshots, newest first (numbered)
revive show [HOST] [--from N]  what a restore would type into each pane
revive restore [HOST] [--from N|FILE] [--only a,b] [--dry-run] [--any-node]
revive tick                    timer entry point
revive status [--json]
revive units [--user U] [--bin PATH]
revive hook-record             Claude SessionStart hook (reads hook JSON on stdin)
```

**How a reboot is detected:** `/proc/sys/kernel/random/boot_id` differs from the newest snapshot's boot id. A marker file `restored-<boot_id>` stops a second restore. After a restore, the tick skips one snapshot so the resumed programs have time to start.

**Which snapshot `restore` uses by default:** the last snapshot from before the reboot, if there was a reboot and nothing has been restored yet. Otherwise it uses the newest snapshot that holds sessions. Use `--from N` to pick any snapshot from `revive list`.

**Cluster login nodes:** each snapshot records the node's hostname. If SSH now lands on a different login node, for example behind a round-robin name like `cluster2.example.edu`, restore refuses to run unless you pass `--any-node`.

## Test on the VM after deploying (safe order)

1. `revive snapshot local`, then `revive show local`. Check that every Claude and Codex pane has a sensible resume command.
2. Make a throwaway tmux session with a Claude in it. Kill only that session with `tmux kill-session -t <name>`. Then run `revive restore local --only <name> --dry-run`, then run it again without `--dry-run`. Claude should come back on the same conversation.
3. `revive snapshot gpu1`, then `revive show gpu1`. This is read-only on the server.
4. Install the timer, check `systemctl list-timers revive.timer`, and wait for one tick. `revive status` should show fresh snapshots.
5. A real reboot test can wait for a moment that suits you. Rebooting the VM ends every session on it, so plan it.

## Not tested for real (only with fakes)

- The real `claude --resume <id>` and `--continue`, and `claude remote-control` being started again.
- `codex resume <id>`, and whether Codex accepts flags like `-p sol` after `resume`.
- The Codex rollout file layout (`~/.codex/sessions/YYYY/MM/DD/rollout-*-<uuid>.jsonl`, with `cwd` in the first line) in Codex 0.179.0.
- The Claude transcript folder naming (`~/.claude/projects/<cwd with non-alphanumerics replaced by ->`) in the version on the VM.
- Whether `KillMode=process` keeps a tmux server started by the oneshot unit alive.
- Remote tmux surviving after the SSH call ends on servers where logind kills user processes at logout.
- Whether the hook process's ancestor walk finds `claude` under the VM's Claude build.

## Notes for the installed bundle snapshot

Use [revive-config.ini](revive-config.ini) when merging the proposed section into
the live config. Revive reads inline comments as values, so keep comments on
separate lines. The SSH options match `ssh_base` on the hub; the SSH aliases use
the existing OpenVPN kernel routes. If the tmux user cannot write the StackWatch
state directory, give that user a private writable directory for the SSH
control socket and adjust `ControlPath` before enabling the timer.

When preparing the units for deployment, add `After=stackwatch-openvpn.service`
and `Wants=stackwatch-openvpn.service` to the service's `[Unit]` section on a
hub that uses that VPN. Merge the new SessionStart entry from `stackwatch hooks`
into Claude's settings on machines with `/opt/stackwatch/revive` installed.

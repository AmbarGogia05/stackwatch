# Changelog

## 0.10.2 (2026-12-20)
- Recognize Codex composers with status rows and verify drafts that wrap across terminal rows. When Stackwatch cannot verify a paste, it leaves the text in the input box without submitting it.

## 0.10.1 (2026-12-20)
- Message Codex sessions on servers with tmux older than 3.5 (single-line messages only there).

## 0.10.0 (2026-12-20)
- Start Claude Code, Codex CLI or a login shell in detached tmux from one dashboard dialog or with `stackwatch start SERVER DIR --tool …`. The last probe shows which tools are available.
- Show Claude Code and Codex together in **AI sessions**, including the working directory, tmux pane, run time and last activity when available. `codex exec` runs show as tasks without controls. Older agent reports and the `claude_sessions` JSON field still work.
- Message Codex through the same review and confirmation flow. Stackwatch checks the live composer on the server and leaves approval prompts, drafts and unrecognized screens for you to handle in the terminal. Remote Control stays with Claude Code.

## 0.9.0 (2026-12-20)
- Reproduce the Azure/Tailscale hub with `hub.ini`, optional Codex deployments, and the end-to-end guide in `SETUP.md`. Existing runtime configs still work.
- Install a split VPN, enroll servers with verified SSH host keys, or opt into key-only public SSH and a laptop tunnel. Generate `CLAUDE.md`, check the deployment, and print a removal checklist.
- Use neutral demo and configuration examples.

## 0.8.3 (2026-12-20)
- Keep session cards and action dialogs within the screen on phones. Show why session actions are disabled and open remote control directly in the checked review step.
- Reload the dashboard once after a hub upgrade when no dialog or text entry is active. Mark old snapshots and prefer the network when opening the app.
- Show Claude reset times in the viewer's time zone, name the zone in terminal and notification text, and alert once per threshold per window even when readings drop out or round differently.
- Stop showing past Azure retry times, show large disks in TB, label CPU-only hosts as servers, and hide the session hook hint when sessions are already listed.

## 0.8.2 (2026-12-20)
- The hub reads official Claude Code 5-hour and weekly percentages via `/usage` and keeps the last good readings until their windows reset.

## 0.8.1 (2026-12-20)
- Start Claude when tmux has left a stale socket; still refuse if a server is listening but cannot be inspected.
- Identify Cost Management queries as `stackwatch` so they avoid the shared throttle pool for requests without a client type.

## 0.8.0 (2026-12-20)
- Start Claude in a detached tmux session with `stackwatch start` or the dashboard. `stackwatch remote` and the dashboard's **Remote control** button use the same checks and confirmation as sending a message.
- The dashboard allows session actions on loopback and for explicitly listed Tailscale logins on a hub. It refuses Funnel requests.
- The Ubuntu hub joins Tailscale through a browser login link. By default, both the dashboard and signed agent ingest stay on the tailnet. Public ingest requires `--public-ingest`.
- The hub runs as `swadmin`, monitors the VM itself, and keeps its tmux sessions alive across service restarts. Its own SSH key stays on the VM; direct SSH to clusters requires an approved route.
- The VM installs Claude Code and Codex CLI. Claude sign-in is manual; Codex uses the VM's managed identity for a configured Azure OpenAI Responses API.

## 0.7.0 (2026-12-19)
- Claude Code sessions on each server: folder, tmux session, how long it has run, last activity, and whether it waits for input. Shown in the terminal, on the dashboard and by `stackwatch sessions`.
- Send a session a message with `stackwatch send` or the dashboard's Message button. Both show exactly what will be typed and where, and need a confirmation. It refuses when a permission prompt, menu, unsent draft or copy mode is in the way.
- Azure: results are now really kept for `refresh_minutes` (before, `serve` and `watch` asked every 90 seconds, which caused the "too many requests" errors). A 429 is honoured with its Retry-After time and shown as "Azure: rate-limited, retrying at HH:MM", next to the last good numbers.
- Azure discovery continues past empty account pages, and `doctor` reports disabled clusters as paused without probing them.
- `stackwatch hooks --install` sets up the official 5-hour and weekly percentages, keeps your status line and backs up the settings. `doctor` prints the percentages.
- An idle Claude session no longer pulls the limits back to an old value.
- SSH: repeated `Host` entries are listed once, and the state folder is created (mode 700) before the first connection.
- tmux sessions show up even when the server runs a different tmux build from the one on PATH.
- macOS: GPU process owners and PATH order fixed in the local probe.

## 0.6.0 (2026-12-19)
- Plain GPU servers are the main path. Each GPU shows its use, memory and temperature, and who holds it (you or another user, and which process). Your long-running processes show up as jobs, along with tmux sessions, load, RAM and disk. With `scheduler = auto`, a machine with no scheduler quietly falls back to this mode.
- New alerts: one of your processes finished, and a GPU freed up on a full server.
- `stackwatch hub setup`: guided setup that needs only an Azure login and a Tailscale key. It ends with the iPhone address and a terminal QR code, checked with a decoder.
- `stackwatch hub add NAME` prints a one-time install line for any server. The line installs, sends a first report and keeps reporting (systemd user service, cron or background). `hub remove NAME` revokes a server and `hub upgrade` updates the VM.
- The hub picks up added servers without a restart.
- The cloud-init shrank to 2 KB; stackwatch is now copied onto the VM over Tailscale.
- The demo includes GPU and PBS servers.

## 0.5.0 (2026-12-19)
- Always-on hub: `stackwatch hub init` writes cloud-init and an az script for a small Ubuntu VM. It opens no inbound ports, Tailscale serves the dashboard only on your tailnet, and Funnel exposes only the ingest endpoint.
- `stackwatch agent`: machines push signed reports (HMAC-SHA256, replay and age checks) to the hub. Clusters report on themselves, and the Mac can relay clusters over SSH when it's awake.
- The hub marks a silent agent as stale and keeps its last known jobs.
- Azure usage works through the VM's managed identity, with no az CLI on the VM.
- iPhone: a phone layout, a web app manifest, a Home Screen icon and an offline cache. Tapping an ntfy alert opens the dashboard.

## 0.4.0 (2026-12-18)
- Claude session hooks (`stackwatch hooks`): get an alert when any Claude Code session, on the Mac or a cluster, needs your permission or an answer, or finishes a long turn.
- Live session list on the dashboard, in the terminal and in the menu bar: working, waiting or idle.
- `stackwatch logs CLUSTER JOB [-n N] [-f]`, plus click-to-view logs on the dashboard (Slurm and PBS).
- The dashboard refuses requests whose Host header isn't localhost, which blocks DNS-rebinding pages.
- Hook commands avoid Python 3.7+ features, so cluster logins with an old python3 should run them (only checked against 3.6 syntax).
- 33 end-to-end checks pass on Python 3.9 and 3.13.

## 0.3.0 (2026-12-18)
- First version: Slurm and PBS jobs over SSH, Claude limits and tokens across machines, Azure AI tokens and spend, a terminal view, `watch`, a dashboard, a SwiftBar plugin, macOS and ntfy notifications, a demo mode, `init`, `doctor`, `connect` and `launchd`.

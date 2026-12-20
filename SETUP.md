# Set up your own stackwatch hub

This guide is for ARIES at IIT Delhi and anyone with their own Azure subscription, Tailscale account, and servers. The hub is an Ubuntu 24.04 VM that can monitor jobs, collect Claude Code usage, and keep sessions available while your laptop sleeps. Start with a new, dedicated resource group and a private tailnet. Add VPN or public SSH only if you need them.

## 1. Get the accounts and tools

- **Laptop:** macOS or Linux, Python 3.9+, Bash, OpenSSH (`ssh` and `ssh-keygen`), `curl`, and `tar`. Download or clone this repo and run the commands below from the checkout. `./stackwatch --version` should print `0.9.0`. You can put `stackwatch` on your PATH if you prefer.
- **Azure (browser):** sign up or sign in at [Azure Portal](https://portal.azure.com), open **Subscriptions**, and select your own subscription. You must be able to create VM/network resources and assign Azure roles. The subscription Owner role has both permissions; Contributor alone cannot assign roles. Check region availability, vCPU quota, and spending limits under the subscription before creating anything.
- **Cost:** check the [Azure Pricing Calculator](https://azure.microsoft.com/pricing/calculator/) for an Ubuntu VM, 30 GiB Standard SSD OS disk, and Standard public IPv4. Prices vary by region, size, offer and date. A running VM accrues compute charges; deallocating it stops compute billing but can leave disk and public IP charges. Data transfer and optional model usage can add costs. Set a Cost Management budget alert in the portal; a budget does not stop resources automatically. The example size has 2 vCPUs and 4 GiB RAM; choose an available size with at least 4 GiB for this setup.
- **Azure CLI (laptop):** install from [Microsoft's Azure CLI guide](https://learn.microsoft.com/cli/azure/install-azure-cli). On a Mac with Homebrew: `brew install azure-cli`. Run:

  ```bash
  az login
  az account list -o table
  az account set --subscription 'YOUR_SUBSCRIPTION_NAME_OR_ID'
  az account show --query '{subscription:name,id:id}' -o table
  ```

  `az login` opens a browser; `az login --use-device-code` provides a browser code if needed. Expect the final table to identify the subscription you intend to pay for.
- **Tailscale (browser and laptop):** create your own tailnet, then install [Tailscale](https://tailscale.com/download) and sign in on your laptop. On macOS ensure the Tailscale CLI is available; you can also run `/Applications/Tailscale.app/Contents/MacOS/Tailscale`. In the [Tailscale admin console](https://login.tailscale.com/admin), go to **DNS**, enable **MagicDNS** and **HTTPS Certificates**, and copy the DNS suffix (shown here as `your-tailnet.ts.net`). In **Access Controls**, ensure your account and devices can reach the hub over TCP 22, 443 and 8443 and that a Tailscale SSH policy permits you to log in as `swadmin`. If your personal tailnet still has the default `autogroup:self` SSH policy for non-root users on their own devices, it covers `swadmin`; a `check` rule can require browser approval. Avoid joining a shared tailnet: other members may be able to reach your dashboard and server. Approve new devices if device approval is enabled.
- **Claude Code:** have a Claude account with access to Claude Code. Sign in on the VM after provisioning. For direct monitoring of external servers, have an existing working SSH login, a verified host key, Python 3.8+ and permission to edit your `authorized_keys`. If VPN access is needed, get an OpenVPN profile and check your institution's VPN policy, including whether automated access from a cloud VM and stored credentials are allowed.
- **Optional Codex with Azure (browser):** create or select an Azure OpenAI account in the same subscription, with Responses API deployments for the supported models you plan to use. In the portal or Azure AI Foundry, copy the account name, its `openai.azure.com` endpoint, and the deployment names. Configure only the deployments you have; the first one listed in the example order is the default. Availability and deployment quotas vary. Stackwatch installs the Codex CLI even if you leave this out; it does not create an OpenAI account or deploy models.

## 2. Fill one settings file and review the bundle

```bash
mkdir -p "$HOME/.config/stackwatch"
install -m 600 hub.ini.example "$HOME/.config/stackwatch/hub.ini"
${EDITOR:-vi} "$HOME/.config/stackwatch/hub.ini"
./stackwatch hub init --settings "$HOME/.config/stackwatch/hub.ini" --out ./stackwatch-hub
```

Replace the Tailscale suffix and login placeholders. Leave `allowed_logins` blank if you only want dashboard reads from the tailnet. Use a unique VM name for the tailnet, a dedicated Azure resource group, and your desired region and VM size. Add one `[server:NAME]` block per external machine. `host` and `port` are the SSH endpoint and port the laptop's SSH config resolves to; an optional `laptop_alias` can use a laptop jump host. The hub must itself be able to reach the server directly or over the VPN. Use `vpn_address` for a VPN server with a DNS name; this is the IPv4 address the hub should connect to when on the VPN. Leave unused sections commented or remove them. The tool refuses active placeholder values and unknown settings.

Expect `Wrote private hub bundle` followed by the dashboard URL. Review `stackwatch-hub/create-hub.sh` and the generated `hub-config.ini`; `init` makes no cloud or SSH calls. The bundle must be private (0700), and any generated agent configs are 0600. Keep it, settings, VPN profiles, and one-time agent links out of Git. Set a long random `[alerts] ntfy_topic` now to turn on phone alerts or leave it blank.

## 3. Create the hub and join the tailnet

```bash
./stackwatch hub setup --settings "$HOME/.config/stackwatch/hub.ini" --out ./stackwatch-hub
```

Review the subscription, VM and tailnet. Type `yes` to create a billable VM. Wait for cloud-init; the first run can take several minutes. **In a browser**, open the Tailscale link it prints and approve the new device and SSH access when asked. Leave setup waiting in the terminal. Expect `Hub installed`, the HTTPS dashboard URL, and a `CLAUDE.md` message. Setup records the hub address in the laptop's `[hubctl]` section of its Stackwatch config; it will also install the optional VPN files if `[vpn] profile` is set. You can also run `bash ./stackwatch-hub/create-hub.sh` after review to provision only. Use full `hub setup` to write `[hubctl]`, install `CLAUDE.md` and apply the optional VPN profile.

Provisioning reuses the marked VM in the same subscription and checks for existing role assignments. If it stops halfway through, fix the reported issue and rerun with the same settings and bundle path. The service uses the VM's managed identity. It receives Monitoring Reader and Cost Management Reader at subscription scope; with `[codex]`, Cognitive Services OpenAI User is scoped to the configured account. When configured, setup verifies the deployment names and underlying models with Azure before creating the VM. Codex obtains a bearer token from instance metadata; no API key is stored. The public IP provides outbound networking. The generated NSG opens no public inbound ports by default. Both web listeners bind to VM loopback. Tailscale **Serve** provides the dashboard on HTTPS 8443 and agent ingest on HTTPS 443. If you explicitly set `public_ingest = true` and your tailnet permits Funnel, only signed ingest and one-time bootstrap links are exposed on 443. The dashboard stays private.

Use the address printed by setup. The following commands use a shell variable so you do not repeat the hostname placeholder:

```bash
HUB='sw-hub.your-tailnet.ts.net'  # replace with the hostname printed by setup
curl -fsS "https://$HUB:8443/api/status"
tailscale ssh "swadmin@$HUB"
```

Expect JSON with a `hub` cluster, then an Ubuntu shell. Commands marked “on the hub” below go in that shell. Commands beginning `./stackwatch hub` go in the laptop checkout; they use `~/.config/stackwatch/hub.ini` by default (or `--settings FILE`).

## 4. Set up Claude Code and Codex, and connect servers

On the hub:

```bash
~/.local/bin/claude
```

Follow Claude Code's sign-in prompts. Open the link in your laptop's browser; complete any authorization and return to the terminal. A fresh Claude session asks you to **trust the folder** before it will accept commands. Trust only directories you own and inspect. Exit the initial session after signing in.

In the dashboard, use **Start…** on the hub card. Choose Claude Code, Codex or a login shell, enter an existing absolute directory on the server, then review and confirm. The dashboard enables tools found by the last probe. If you install one, refresh the dashboard. From the CLI, use `stackwatch start SERVER DIR --tool codex` or choose `claude` (the default) or `shell`. Stackwatch runs interactive `codex` with the server's normal approvals and sandbox settings. Check `tmux ls` and attach to handle sign-in or trust prompts. Restarting the Stackwatch service leaves detached sessions running; a server reboot ends them.

**AI sessions** and `stackwatch sessions` show Claude Code and Codex side by side. Use **Message** or `stackwatch send` for an interactive session in tmux. For Codex, the composer must be visible and empty. Handle approvals, pickers, drafts and unrecognized screens in the terminal. Stackwatch checks the pasted draft before pressing Enter. If the text wraps, is collapsed or cannot be verified, review it in the terminal. Screen text stays on the server, and Stackwatch only uses the modification time of any Codex rollout it can match to the process. `codex exec` runs are shown as tasks without message controls. Reports from older agents still show their Claude Code sessions; update the agent to see Codex.

For an idle, trusted Claude Code session, choose **Remote control** in the dashboard and confirm the reviewed `/remote-control` action. The first time, Claude Code asks for **one-time Remote Control consent in the Claude terminal**. Attach to that tmux session on the hub and handle Claude's prompt yourself. Claude then shows its connection URL. Open it in a supported Claude browser or mobile app signed in to the same Claude account. Treat the connection link as private.

If you configured Codex, check the deployment name in your settings. On the hub, this optional smoke test makes a **billable Azure model request** and should reply `OK`:

```bash
~/.local/bin/codex exec --skip-git-repo-check -m gpt-6.2-sol 'Reply with OK.'
```

Use your deployment name if different. Without `[codex]`, skip the request; the CLI is installed but has no generated provider config.

For VPN servers, either allow `setup` to install `[vpn] profile` or run this on the laptop:

```bash
./stackwatch hub vpn /path/to/profile.ovpn
```

Use a self-contained routed OpenVPN client profile with inline `<ca>` (and any needed inline client certificate/key). Stackwatch discards Windows-only and obsolete options, ignores pushed routes and DNS, and adds only the configured VPN server IPv4 host routes. Unsupported options produce a line number. It does not run scripts from the profile. Compression is off by default. An explicit `allow-compression yes` or `asym` preserves the VPN provider's settings; enable real compression only when required because it can weaken encryption. OpenVPN 2.6 can negotiate the server's `stub-v2` framing from an `lz4-v2` profile without compressing traffic once the stub is negotiated. Expect `VPN files installed`. On the hub, from an **interactive** Tailscale SSH terminal, run:

```bash
sudo stackwatch-vpn-login
```

Enter VPN credentials at the prompts. The password is hidden and stays on the hub in a root-only 0600 login file, beside the 0600 profile. The helper enables the service for reboot and waits up to 45 seconds for the connection. If the network, DNS or VPN gateway is unavailable, the login stays saved and the service keeps trying with pauses of 30 to 60 seconds. `hub check` distinguishes this from a rejected login. Stackwatch watches the current OpenVPN process's log for a server `AUTH_FAILED` followed by OpenVPN's fatal authentication signal. That rejection removes the login and stops retries; a temporary server rejection or an expired session token can still reconnect. Check the institution's lockout policy before entering credentials again. The helper accepts submissions at least two minutes apart. Profile changes stop the old connection and require a fresh login; reapplying an unchanged profile keeps it running. To rotate credentials, run `sudo systemctl stop stackwatch-openvpn` on the hub first. If you use MFA or an interactive web sign-in, ask the VPN administrator which supported profile to use.

On the laptop, first verify each SSH host key against a fingerprint from the server owner or console over a separate trusted channel. Connect normally once and confirm only the matching key. `connect-servers` carries over existing OpenSSH pins, including hashed entries, and refuses unknown or mismatched hosts. It does not scan or accept new host keys. Then run:

```bash
./stackwatch hub connect-servers
./stackwatch hub claude-md
./stackwatch hub check
```

Expect `OK` for servers that pass a fresh pinned SSH login **from the hub** with Python and, for an explicit Slurm or PBS scheduler, its command on the remote PATH. A failed server stays disabled, with a reason and a fix. The hub's private SSH key never leaves the VM. Only its public key is added to each server. Rerun after fixing connectivity or changing a server; a server removed from settings stops being monitored after a rerun, but remove the old authorization yourself using the marker from `hub destroy`. `hub claude-md` creates the instructions and server table only if `~/CLAUDE.md` is missing. Edit **Owner's rules** on the hub. `hub check` is read-only: it reports fixes, skips unconfigured features, and returns a nonzero status if checks fail. It does not send alerts or make a model request.

For another machine that can reach ingest, an agent is an alternative to granting hub SSH access:

```bash
./stackwatch hub add reporting-box
```

Run the one-time install line on that machine within an hour. It needs outbound HTTPS and Python; check the machine's policy before installing a persistent process. Put `PERSIST=none` before `sh` in the printed install line to skip persistence. Expect a first report and a fresh machine card on the dashboard. An agent report alone does not enable remote session actions. For a pre-created agent INI, merge it into that machine's Stackwatch config and run `stackwatch agent --once` to test, then `stackwatch agent` under your approved service manager for continuous reporting.

## 5. Open on your iPhone and set up alerts

Install Tailscale on the iPhone and join the same private tailnet. Open the dashboard URL in **Safari**, then use **Share → Add to Home Screen**. Install ntfy on the phone and subscribe to your chosen topic on `ntfy.sh`. To test, run on the hub:

```bash
STACKWATCH_CONFIG=/etc/stackwatch/config.ini STACKWATCH_STATE=/var/lib/stackwatch /opt/stackwatch/stackwatch notify-test
```

Expect a test alert. Anyone who learns the topic can read alerts, including job or session details. If you add or rotate the topic later, update `[general] ntfy_topic` in the VM's runtime config and restart `stackwatch`; update the subscription on your phone. For prompts and long-turn completion alerts from Claude sessions, run `/opt/stackwatch/stackwatch hooks` on the hub and merge what it prints into your Claude Code settings. If desired, `hooks --install` adds the usage status line and backs up existing Claude settings. Use `STACKWATCH_CONFIG` and `STACKWATCH_STATE` as above for hub CLI operations.

## 6. Optional: public SSH and a laptop tunnel

Most installations need only Tailscale. If you require a fallback, make an Ed25519 key if you do not already have one (`ssh-keygen -t ed25519`) and protect it with a passphrase. In `[public_ssh]`, set `enabled = true`, the matching `.pub` path, and `source_cidr`. Your laptop's **public egress IPv4 with `/32`** is the safer choice. If it changes, rerun the public SSH step with the new `/32`. You can use a wider IPv4 CIDR or set `source_cidr = any` to allow the entire IPv4 internet. **Anyone in the allowed range can reach SSH; authentication relies on your authorized keys alone.** From the laptop:

```bash
./stackwatch hub ssh --public
./stackwatch hub tunnel --install
```

The first command describes the risk and waits for `yes`. It validates the OpenSSH config and its effective key-only settings on the VM, reloads sshd, and installs the laptop public key before adding an Azure rule for port 22 from the configured range. If there is a validation failure, the command leaves the Azure rule untouched. The second command obtains the public OpenSSH host key **over trusted Tailscale SSH**, pins it on your laptop, and verifies public key login before installing a launchd agent (macOS) or systemd user unit (Linux). Run it from your logged-in graphical macOS or systemd Linux user session. The background service needs the key available noninteractively. On macOS, run `/usr/bin/ssh-add --apple-use-keychain ~/.ssh/id_ed25519` (use your private key path) before installing the tunnel. This saves the passphrase in your login Keychain, and the generated tunnel SSH config sets `UseKeychain yes` so Apple's SSH can retrieve it. On Linux, make the unlocked key available through an SSH agent that the user service can access. Expect a loopback URL (default `http://127.0.0.1:18765`). The local port must be free. The tunnel makes that local endpoint equivalent to VM loopback: other processes and users on your laptop can reach it, including dashboard actions. Use it only on a trusted laptop.

`./stackwatch hub tunnel --remove` removes the laptop unit, its SSH include and its host pin. To close public SSH, also remove the `stackwatch-…-ssh` inbound rule in the VM's NSG in Azure Portal and remove its marked laptop key line from `~/.ssh/authorized_keys` on the hub. Set `enabled = false` in settings. Removing the laptop tunnel alone does not close the Azure port.

## What this can access

The hub holds an SSH key to your configured servers, with the permissions of the accounts you authorize. Anyone with your Claude account or Tailscale login could use your sessions or control your hub. Keep your accounts, devices and tailnet private, grant only the access you need, and verify server host keys before letting the hub connect. Dashboard reads are available to devices allowed to reach it; browser actions require an allowlisted Tailscale login or access to the loopback endpoint. Do not grant shell access to untrusted users on the VM. Check server and VPN policy before collecting job names, usage or output, or granting a cloud VM access.

## Update, troubleshoot, or remove

- **Update:** get the desired release in your laptop checkout and run `./stackwatch hub upgrade`, then `./stackwatch hub check`. Upgrade replaces the executable and restarts the service only if it changed. Existing hub runtime config, keys, agent secrets and existing `CLAUDE.md` stay in place. An existing install can upgrade without creating `hub.ini`; its existing `[hubctl]` keeps its normal SSH transport. Use the new settings commands for settings-managed deployments. If setup settings change later, follow the relevant step (`vpn`, `connect-servers`, etc.) again. To change dashboard allowlists or alerts, edit the VM runtime config and run `sudo systemctl restart stackwatch`. VM size/region and Codex bootstrap settings are provisioned at creation; treat moving regions or changing OpenAI accounts as a separately reviewed migration.
- **No DNS on the laptop with its VPN on:** Tailscale DNS and a VPN that sets DNS can conflict. Try `tailscale set --accept-dns=false` on the laptop to let the other VPN manage DNS. That can disable MagicDNS on the laptop; disconnect the other VPN and run `tailscale set --accept-dns=true` again when you need MagicDNS, or use the separately configured SSH tunnel. Keep the hub's split VPN from installing DNS or default routes.
- **Setup stopped:** check `az account show`, VM region/quota, role assignment permissions, and Azure Portal → VM → **Run command**; on the VM use `cloud-init status --long` and `sudo journalctl -u cloud-final`. Check that the device appeared in the right tailnet under the exact configured name (a duplicate can get a suffix). Check MagicDNS/HTTPS, the SSH grant and browser approval. On the hub, `sudo tailscale serve status` should show 8443 for dashboard and 443 for ingest.
- **Azure Cost Management 429:** rate limits can occur even on a working setup. Stackwatch keeps the last good data and follows the retry time. Wait until the shown time; repeated refreshes do not clear the upstream limit. For new roles allow time to propagate. For Codex `401` or `403`, check the account scope, managed identity and role propagation; for `404`, check the endpoint and actual deployment name.
- **SSH or VPN server not enabled:** from the laptop check `ssh -G YOUR_ALIAS` for `hostname`, `port`, and host key files, then test login after verifying the host fingerprint. From the hub check `ip route get YOUR_SERVER_IPV4`, `sudo systemctl status stackwatch-openvpn`, and `sudo journalctl -u stackwatch-openvpn`. Do not keep retrying incorrect credentials. A changed host key needs independent verification before updating the laptop's known host file and rerunning enrollment.
- **A tool isn't starting:** check the availability and reason in **Start…**. Check `tmux ls` and attach to a Claude Code or Codex session for any folder trust or sign-in prompt. Check that the dashboard sees the exact configured Tailscale login and that you are using its HTTPS address; tagged devices do not carry a Tailscale user login. Run `sudo journalctl -u stackwatch -n 50` on the hub for service errors.
- **Remove one reporting agent:** run `./stackwatch hub remove reporting-box`; stop the agent's systemd user unit, cron job or background process on that machine.
- **Remove the whole setup:** `./stackwatch hub destroy` prints the steps and deletes nothing. Follow the checklist: stop the laptop unit, remove marked keys on every server, revoke the identity's cross-scope roles, back up any data, review the dedicated Azure resource group and confirm deletion in the portal, and remove the device in Tailscale. Check Azure Portal for orphaned disks or IPs and retain the OpenAI account if it is used elsewhere.

For laptop-only operation, `./stackwatch init` creates a runtime config from your SSH aliases, and `./stackwatch doctor` checks it. Edit it using [examples/config.ini](examples/config.ini) as a reference, then run `./stackwatch watch` or `./stackwatch serve`. The local dashboard defaults to `http://127.0.0.1:8765`. `./stackwatch connect NAME` opens an SSH master connection if a server needs an interactive password or OTP. Use `./stackwatch --help` for sessions, logs, hooks, and the SwiftBar view.

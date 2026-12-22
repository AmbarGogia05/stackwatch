#!/usr/bin/env bash
set -euo pipefail

die() { printf 'Error: %s\n' "$*" >&2; exit 1; }

dry_run=0
assume_yes=0
with_timer=0
for arg in "$@"; do
    case "$arg" in
        --dry-run) dry_run=1 ;;
        --yes) assume_yes=1 ;;
        --with-revive-timer) with_timer=1 ;;
        *) die "Unknown option: $arg. Usage: $0 [--dry-run] [--yes] [--with-revive-timer]" ;;
    esac
done

printf '%s\n' 'WARNING: Restarting stackwatch may end tmux sessions started by stackwatch.' \
    'The stackwatch unit says KillMode=process, which should leave those tmux sessions running.'
(( EUID == 0 || dry_run )) || die 'Run as root (use sudo), or use --dry-run.'
if (( !dry_run && !assume_yes )); then
    read -r -p 'Type yes to deploy: ' answer || die 'Confirmation not received.'
    [[ $answer == yes ]] || die 'Deployment cancelled.'
fi

repo=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
target=/opt/stackwatch
config=/etc/stackwatch/config.ini
units=/etc/systemd/system
url=http://127.0.0.1:8765/
stamp=$(date -u +%Y%m%dT%H%M%S.%NZ)
target_backup=$target.bak-$stamp
config_backup=$config.bak-$stamp
bins=(stackwatch revive runwatch)
stage='<temporary directory>'
backed_up=0
timer_changed=0

run() {
    printf '+'
    printf ' %q' "$@"
    printf '\n'
    if (( !dry_run )); then "$@"; fi
}

rollback() {
    printf '\nRollback (run as root):\n'
    if (( timer_changed || (dry_run && with_timer) )); then
        printf '%s\n' '  systemctl disable --now revive.timer' \
            '  rm -f /etc/systemd/system/revive.timer /etc/systemd/system/revive.service' \
            '  systemctl daemon-reload'
    fi
    printf '  systemctl stop stackwatch\n'
    printf '  mv -T -- %q %q\n' "$target" "$target.failed-$stamp"
    printf '  cp -a -- %q %q\n' "$target_backup" "$target"
    printf '  cp -a -- %q %q\n' "$config_backup" "$config"
    printf '  systemctl start stackwatch\n'
}

cleanup() {
    local status=$?
    if (( !dry_run )); then rm -rf -- "$stage" || true; fi
    if (( status != 0 && backed_up )); then rollback >&2; fi
}
if (( dry_run )); then
    printf '+ mktemp -d (private staging directory)\n'
else
    stage=$(mktemp -d)
fi
trap cleanup EXIT

for bin in "${bins[@]}"; do
    run cp -- "$repo/$bin" "$stage/$bin"
done
run python3 -m py_compile "$stage/stackwatch" "$stage/revive" "$stage/runwatch"

if (( !dry_run )); then
    [[ -d $target && ! -L $target ]] || die "Expected a directory at $target."
    [[ -f $config && ! -L $config ]] || die "Expected a regular file at $config."
    for section in revive runwatch; do
        [[ -r $repo/docs/$section-config.ini ]] || die "Cannot read docs/$section-config.ini."
    done
    for backup in "$target_backup" "$config_backup"; do
        [[ ! -e $backup && ! -L $backup ]] || die "Backup already exists: $backup"
    done
    if (( with_timer )); then
        for unit in revive.service revive.timer; do
            [[ ! -e $units/$unit && ! -L $units/$unit ]] ||
                die "$units/$unit already exists; review the existing revive units first."
        done
    fi
fi

run cp -aT -- "$target" "$target_backup"
run cp -aT -- "$config" "$config_backup"
backed_up=1

for bin in "${bins[@]}"; do
    run install -o root -g root -m 755 -T -- "$stage/$bin" "$target/$bin"
done

for section in revive runwatch; do
    snippet=$repo/docs/$section-config.ini
    if (( dry_run )); then
        printf '+ If [%s] is absent, append %q to %q\n' "$section" "$snippet" "$config"
    else
        # Match section headers as ConfigParser does, including leading whitespace.
        present=$(awk -v header="[$section]" '
            { sub(/^[[:space:]]+/, "") }
            index($0, header) == 1 { found = 1 }
            END { print found + 0 }
        ' "$config")
        if [[ $present == 0 ]]; then
            printf 'Appending [%s] to %s\n' "$section" "$config"
            { printf '\n'; cat -- "$snippet"; } >> "$config"
        else
            printf 'Keeping existing [%s] section\n' "$section"
        fi
    fi
done
run chown swadmin -- "$config"
run chmod 600 -- "$config"

run systemctl restart stackwatch
run systemctl is-active stackwatch
if (( dry_run )); then
    printf '+ Check for HTTP 200 (retry for startup): curl --noproxy %q --max-time 2 -sS -o /dev/null -w %q %q\n' \
        '*' '%{http_code}' "$url"
else
    status=
    healthy=0
    for ((attempt=1; attempt<=15; attempt++)); do
        if status=$(curl --noproxy '*' --max-time 2 -s -o /dev/null -w '%{http_code}' "$url") &&
            [[ $status == 200 ]]; then
            healthy=1
            break
        fi
        sleep 1
    done
    (( healthy )) || die "Dashboard did not return HTTP 200 (last status: ${status:-none})."
    printf 'Dashboard returned HTTP 200.\n'
    run systemctl is-active stackwatch
fi
run sudo -u swadmin env STACKWATCH_CONFIG="$config" STACKWATCH_STATE=/var/lib/stackwatch \
    "$target/stackwatch" notify-test

if (( with_timer )); then
    if (( dry_run )); then
        run "$target/revive" units --user swadmin --bin "$target/revive"
        printf '+ Split output into revive.service and revive.timer; add the hub VPN dependency if present\n'
    else
        "$target/revive" units --user swadmin --bin "$target/revive" > "$stage/revive.units"
        vpn=
        for unit in stackwatch-openvpn.service $(systemctl list-units --all --no-legend --plain 'openvpn-client@*.service' 2>/dev/null | awk '{print $1}'); do
            if systemctl cat "$unit" >/dev/null 2>&1; then
                vpn=$unit
                break
            fi
        done
        awk -v dir="$stage" -v vpn="$vpn" '
            /^# \/etc\/systemd\/system\/revive[.]service$/ { out = dir "/revive.service"; next }
            /^# \/etc\/systemd\/system\/revive[.]timer$/ { out = dir "/revive.timer"; next }
            out != "" {
                print > out
                if (out == dir "/revive.service" && $0 == "[Unit]" && vpn != "") {
                    print "Wants=" vpn > out
                    print "After=" vpn > out
                }
            }
        ' "$stage/revive.units"
        [[ -s $stage/revive.service && -s $stage/revive.timer ]] ||
            die 'revive did not generate both unit files.'
        timer_changed=1
    fi
    for unit in revive.service revive.timer; do
        run install -o root -g root -m 644 -T -- "$stage/$unit" "$units/$unit"
    done
    run systemctl daemon-reload
    run systemctl enable --now revive.timer
else
    printf '\nRevive timer is opt-in. To deploy with it enabled: sudo bash %q --with-revive-timer\n' \
        "$repo/deploy/install-hub.sh"
fi

if (( dry_run )); then
    printf '+ Remove private staging directory\n'
fi
rollback

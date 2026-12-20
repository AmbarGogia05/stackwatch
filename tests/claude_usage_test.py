#!/usr/bin/env python3
"""Official usage polling with a fake Claude binary and isolated config and state."""
import datetime as dt
import json
import os
import stat
import sys
import tempfile
from contextlib import redirect_stdout
from importlib.machinery import SourceFileLoader
from io import StringIO
from pathlib import Path
from unittest.mock import patch

SW = Path(__file__).resolve().parent.parent / "stackwatch"


def utc(month, day, hour, minute=0, year=2026):
    return dt.datetime(year, month, day, hour, minute, tzinfo=dt.timezone.utc).timestamp()


with tempfile.TemporaryDirectory(prefix="sw-usage-") as tmp:
    root = Path(tmp)
    home, state, config, calls, reply = (root / name for name in ("home", "state", "config", "calls", "reply"))
    bin_dir = home / ".local/bin"
    bin_dir.mkdir(parents=True)
    os.environ.update(HOME=str(home), PATH=str(root), STACKWATCH_CONFIG=str(config), STACKWATCH_STATE=str(state),
                      CLAUDE_CONFIG_DIR=str(root / "claude-config"))
    sw = SourceFileLoader("sw_usage", str(SW)).load_module()
    fake = bin_dir / "claude"
    fake.write_text(f"#!{sys.executable}\n" + f'''\
import pathlib, stat, sys
assert sys.argv[1:] == ["-p", "/usage", "--output-format", "json", "--no-session-persistence"]
assert sys.stdin.read() == ""
cwd = pathlib.Path.cwd()
assert cwd.parent == pathlib.Path({str(state.resolve())!r})
assert stat.S_IMODE(cwd.stat().st_mode) == 0o700
with open({str(calls)!r}, "a") as out:
    out.write("called\\n")
sys.stdout.write(pathlib.Path({str(reply)!r}).read_text())
''')
    fake.chmod(stat.S_IRWXU)

    session = "Current session: 18% used · 38m of 5h · resets Dec 20, 4pm (UTC)"
    week = "  Current week (all models): 92.5 % used · day 6 of 7 · resets Dec 21, 4:30 PM (Asia/Calcutta)  "
    valid = "You are currently using your subscription to power your Claude Code usage\n\n" + session + "\n" + week
    t = utc(12, 20, 13)
    rates = sw.parse_claude_usage(valid, t)
    assert rates["five_hour"]["used_percentage"] == 18 and rates["five_hour"]["resets_at"] == utc(12, 20, 16)
    assert rates["seven_day"]["used_percentage"] == 92.5 and rates["seven_day"]["resets_at"] == utc(12, 21, 11)
    time_only = session.replace("Dec 20, ", "")
    assert sw.parse_claude_usage(time_only, t)["five_hour"]["resets_at"] == utc(12, 20, 16)
    assert sw.parse_claude_usage(time_only, utc(12, 31, 17))["five_hour"]["resets_at"] == utc(1, 1, 16, year=2027)
    jan = week.replace("Dec 21", "Jan 1")
    assert sw.parse_claude_usage(jan, utc(12, 31, 17))["seven_day"]["resets_at"] == utc(1, 1, 11, year=2027)
    assert not sw.parse_claude_usage(session.replace("UTC", "Not/AZone"), t)
    assert not sw.parse_claude_usage(session.replace("Dec 20", "Dec 32"), t)
    assert set(sw.parse_claude_usage(valid.replace("4pm (UTC)", "4pm"), t)) == {"seven_day"}
    print("  ok parses hours, minutes, time zones and New Year; skips malformed lines")

    def configure(usage=""):
        config.write_text("[claude]\nlogs =\n" + usage + "\n[azure]\nenabled = false\n")
        return sw.Config(str(config))

    def respond(result, **meta):
        reply.write_text(json.dumps(dict(result=result, num_turns=0, total_cost_usd=0, **meta)))

    def forced(cfg):
        return sw.collect(cfg, force=True)["claude"]

    respond(valid)
    with patch.object(sw, "now", side_effect=lambda: t), patch.object(sw.socket, "gethostname", return_value="hub.example"):
        assert not forced(configure())["limits"] and not calls.exists()
        assert not forced(configure("usage = true\nusage_minutes = 0"))["limits"] and not calls.exists()
        cfg = configure("usage = true")
        polled = forced(cfg)
        assert polled["limits"]["five_hour"]["host"] == "hub" and polled["limits"]["seven_day"]["pct"] == 92.5
        assert not polled["sessions"] and not polled["has_events"] and not polled["has_hook"]
        t += 299
        assert forced(sw.Config(str(config))) == polled and calls.read_text().splitlines() == ["called"]
        cache = json.loads((state / "claude-usage.json").read_text())
        assert cache["retry_at"] == t + 1
        print("  ok polling is opt-in, respects the five-minute disk cache on forced refreshes, and adds no session")

        t += 1
        respond("Claude not signed in. Please run /login", is_error=True)
        assert forced(cfg)["limits"] == polled["limits"]
        out = StringIO()
        with redirect_stdout(out):
            sw.cmd_doctor(cfg)
        assert "Claude not signed in" in out.getvalue() and "Claude limits:" in out.getvalue()
        assert calls.read_text().splitlines() == ["called"] * 2
        t = utc(12, 20, 16)
        assert set(forced(cfg)["limits"]) == {"seven_day"}
        assert len(calls.read_text().splitlines()) == 3
        t += 1
        assert set(forced(cfg)["limits"]) == {"seven_day"}
        assert len(calls.read_text().splitlines()) == 3
        print("  ok failures back off, preserve unexpired numbers, and explain sign-in in doctor")

        def hook(window, pct, reset):
            return {"host": "hook", "ts": t, "rate_limits": {window: {"used_percentage": pct, "resets_at": reset}}}

        def merge(*snaps):
            return sw.collect_claude(cfg, {"hook": {"ok": True, "claude_snaps": snaps}})["limits"]

        # Poll just before an exact reset earlier than the displayed hour. The weekly reset rounds to a minute.
        (state / "claude-usage.json").unlink()
        cfg = configure("usage = true\nusage_minutes = 3")
        t = utc(12, 20, 15, 40)
        respond(valid)
        early = hook("five_hour", 9, utc(12, 20, 15, 41))
        expired = hook("five_hour", 99, utc(12, 20, 15, 39))
        minute = hook("seven_day", 95, utc(12, 21, 11) + 42)
        limits = merge(expired, early, minute)
        assert json.loads((state / "claude-usage.json").read_text())["retry_at"] == t + 180
        assert limits["five_hour"]["pct"] == 18 and limits["five_hour"]["resets_at"] == utc(12, 20, 15, 41)
        assert limits["seven_day"]["pct"] == 95 and limits["seven_day"]["resets_at"] == utc(12, 21, 11) + 42
        t += 120
        assert "five_hour" not in merge(early, minute)
        late = hook("five_hour", 2, utc(12, 20, 20, 41))
        assert merge(early, late)["five_hour"]["pct"] == 2

        (state / "claude-usage.json").unlink()
        t = utc(12, 20, 15)
        later = hook("five_hour", 11, utc(12, 20, 16, 35))
        assert merge(later)["five_hour"]["pct"] == 18
        respond("Claude not signed in", is_error=True)
        t = utc(12, 20, 16, 10)
        assert merge(later)["five_hour"]["pct"] == 18  # Exact reset keeps the cached value alive past 4pm.
        print("  ok reconciles rounded resets with exact hooks and drops old percentages at the exact reset")

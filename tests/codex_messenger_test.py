#!/usr/bin/env python3
"""Check the server-side paste/submit gate without starting an AI process or tmux."""
import runpy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

app = runpy.run_path(str(Path(__file__).resolve().parents[1] / "stackwatch"))
remote = {"__name__": "codex_messenger_test"}
exec(compile(app["CLAUDE_SESSIONS"], "<sessions>", "exec"), remote)


def check(value, text):
    if not value:
        raise SystemExit("FAIL: " + text)
    print("  ok " + text)


pane = {"cmd": ["tmux", "-S", "/fixture/socket"], "id": "%3"}
row = {"pid": 41, "start": "42", "session_id": "", "tool": "codex", "kind": "interactive",
       "tmux": {"pane": "%3"}, "away": False, "status": "idle", "why": ""}
req = app["message_request"](row, "hello; $(literal) ♥\nsecond line", "send")
flags = (0, 0, 1, 2, 22, 1)
ready = ("ready", "", flags)
draft = ("matching_draft", "", flags)
approval = ("approval", "answer the Codex prompt in its terminal", flags)


def simulate(screens, live=None, initial=None, guarded=(True, True)):
    actions = []
    states = iter(screens)
    snapshots = iter([([initial or row], {41: pane}), ([live or row], {41: pane})])

    def tmux_cmd(p, f, command):
        assert p == pane and f == flags
        actions.append(command)
        return next(guards)

    def load(command, **kwargs):
        assert command[:3] == pane["cmd"] and command[3:5] == ["load-buffer", "-b"]
        assert kwargs["input"].decode() == req["text"]
        return SimpleNamespace(returncode=0)

    def screen(p, expected_draft=None):
        current = next(states)
        if current[0] == "matching_draft":
            assert expected_draft == req["text"]
        return current

    guards = iter(guarded)
    with patch.dict(remote, {"scan": lambda: next(snapshots), "codex_pane_state": screen,
                             "codex_guarded_tmux": tmux_cmd, "run": lambda _: (0, "")}), \
            patch.object(remote["subprocess"], "run", load), patch.object(remote["time"], "sleep"):
        return remote["message"](req), actions


r, actions = simulate([ready, draft])
check(r["sent"] and actions[0].startswith("paste-buffer -dpr") and actions[1] == "send-keys -t %3 Enter",
      "only the exact reviewed draft gets Enter after a bracketed paste")
r, actions = simulate([approval])
check(not r["sent"] and not actions, "an approval that appears before paste receives no input")
r, actions = simulate([ready, approval])
check(not r["sent"] and len(actions) == 1, "an approval that replaces the draft receives no Enter")
r, actions = simulate([ready], live=dict(row, start="new-process"))
check(not r["sent"] and len(actions) == 1, "a reused pid cannot receive Enter")
r, actions = simulate([ready], guarded=(False,))
check(not r["sent"] and len(actions) == 1, "changed tmux mode or cursor prevents paste")
r, actions = simulate([], initial=dict(row, why="the pane is in scroll/copy mode"))
check(not r["sent"] and not actions, "copy mode prevents even a paste attempt")

with patch.dict(remote, {"scan": lambda: ([row], {41: pane})}):
    rejected = remote["message"](dict(req, action="check", remote=True))
    check(not rejected["ok"] and "only available for Claude" in rejected["note"], "Remote Control refuses Codex")

check("Codex command" in app["message_notes"]("/status", row)[0]
      and "shell command in Codex" in app["message_notes"]("!pwd", row)[0], "special Codex prefixes are warned about")

old = app["parse_probe"]('@@META\nsched=slurm\n@@CLAUDE_SESSIONS\n[{"pid":12}]\n')
new = app["parse_probe"]('@@META\nsched=pbs\n@@AI_SESSIONS\n[{"pid":12,"tool":"claude"},{"pid":41,"tool":"codex"}]\n')
check(old["scheduler"] == "slurm" and old["ai_sessions"] == old["claude_sessions"] == [{"pid": 12}]
      and new["scheduler"] == "pbs" and len(new["ai_sessions"]) == 2 and len(new["claude_sessions"]) == 1,
      "new and legacy probes preserve the scheduler and Claude-only compatibility field")

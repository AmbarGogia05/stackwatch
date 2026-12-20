#!/usr/bin/env python3
"""Classifier checks over isolated, synthetic Codex tmux screen captures."""
import os
import re
import sys
from importlib.machinery import SourceFileLoader

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.argv = ["stackwatch"]
sw = SourceFileLoader("sw_codex_tui_test", os.path.join(ROOT, "stackwatch")).load_module()
source = open(os.path.join(ROOT, "stackwatch"), encoding="utf-8").read()
match = re.search(r"CLAUDE_SESSIONS = r'''(.*?)\n'''", source, re.S)
if not match:
    raise SystemExit("FAIL: embedded server session helper not found")
ns = {"__name__": "codex_tui_test"}
exec(compile(match.group(1), "stackwatch:CLAUDE_SESSIONS", "exec"), ns)
codex_composer_state = ns["codex_composer_state"]
FIXTURES = os.path.join(HERE, "fixtures", "codex_tui")


def capture(name):
    with open(os.path.join(FIXTURES, name + ".ansi"), encoding="utf-8") as fh:
        return fh.read().replace("\\x1b", "\x1b")


def check(ok, what):
    if not ok:
        raise SystemExit("FAIL: " + what)
    print("  ok", what)


check(codex_composer_state(capture("empty"), (2, 2)) == ("ready", ""),
      "visible empty composer with dim placeholder and aligned cursor")
check(codex_composer_state(capture("empty"))[0] == "unknown",
      "empty composer fails closed when cursor metadata is unavailable")
check(codex_composer_state(capture("empty"), (4, 2))[0] == "unknown",
      "empty composer rejects a cursor outside its prompt")
check(codex_composer_state(capture("placeholder_not_dim"), (2, 2))[0] == "unknown",
      "placeholder without dim styling is not treated as ready")
check(codex_composer_state(capture("empty").replace("\x1b[2mAsk", "\x1b[38;5;2mAsk"), (2, 2))[0] == "unknown",
      "a palette color index of 2 is not mistaken for dim styling")
check(codex_composer_state(capture("no_footer"), (2, 2))[0] == "unknown",
      "a placeholder without the observed composer footer fails closed")
check(codex_composer_state(capture("busy"), (2, 2))[0] == "busy",
      "busy status takes priority over the visible placeholder")
check(codex_composer_state(capture("approval"))[0] == "approval",
      "approval prompt is classified")
check(codex_composer_state(capture("picker"))[0] == "picker",
      "model picker is classified")
check(codex_composer_state(capture("trust"))[0] == "trust",
      "folder trust prompt is classified")
check(codex_composer_state(capture("draft"))[0] == "draft",
      "visible unsent text is classified as a draft")
check(codex_composer_state(capture("draft"), (13, 2), "hello codex")[0] == "matching_draft",
      "single-line expected draft is exact and cursor-verified")
check(codex_composer_state(capture("trailing_space_draft"), (8, 2), "hello ")[0] == "matching_draft",
      "trailing whitespace is preserved and verified by the cursor")
check(codex_composer_state(capture("draft"), (13, 2), "different")[0] == "draft",
      "different visible text cannot match the expected draft")
check(codex_composer_state(capture("draft"), None, "hello codex")[0] == "unknown",
      "draft cannot be submitted without cursor confirmation")
check(codex_composer_state(capture("multiline"), (13, 3), "first line\nsecond line")[0] == "matching_draft",
      "unwrapped nonblank multiline paste is matched across rows")
check(codex_composer_state(capture("multiline"), (12, 3), "first line\nsecond line")[0] == "unknown",
      "multiline draft rejects a cursor away from its exact end")
check(codex_composer_state(capture("multiline"), (13, 3), "first line\n\nsecond line")[0] == "unknown",
      "ambiguous blank lines fail closed")
check(codex_composer_state(capture("multiline"), (13, 3), "first line\tsecond line")[0] == "unknown",
      "tab expansion fails closed")
check(codex_composer_state(capture("unknown"))[0] == "unknown",
      "unrecognized screens fail closed")

print("all Codex TUI classifier checks passed")

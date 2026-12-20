#!/bin/bash
# <swiftbar.title>stackwatch</swiftbar.title>
# <swiftbar.desc>HPC jobs, Claude Code and Codex sessions, Claude limits and Azure AI usage in the menu bar</swiftbar.desc>
# <swiftbar.hideRunInTerminal>true</swiftbar.hideRunInTerminal>
# <swiftbar.hideLastUpdated>true</swiftbar.hideLastUpdated>
# Runs every minute; stackwatch only re-checks the clusters when its cache is older than `interval`.
export PATH="/opt/homebrew/bin:/usr/local/bin:$HOME/bin:$PATH"
exec /usr/bin/python3 "$HOME/bin/stackwatch" swiftbar

# stackwatch

See GPU and scheduler jobs, Claude Code and Codex sessions, Claude usage, and Azure AI spend in one place. Stackwatch is a single Python script for macOS and Linux, with a terminal view, a dashboard, alerts, and an optional always-on Azure hub.

```bash
./stackwatch demo                 # terminal view with sample data
./stackwatch demo serve --port 18765  # open http://127.0.0.1:18765
./stackwatch --help
```

[Preview the dashboard](dashboard-preview.html) or follow [SETUP.md](SETUP.md) to build a hub in your own Azure subscription and tailnet. The guide also covers using Stackwatch locally without Azure.

Use `stackwatch sessions` to list AI sessions and `stackwatch send` to message an interactive session in tmux. Use the dashboard’s **Start…** button or `stackwatch start SERVER DIR --tool codex` to launch a session after review. The other choices are `claude` (the default) and `shell`.

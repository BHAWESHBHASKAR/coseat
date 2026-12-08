# mac-computer (working name), alpha

A computer-use MCP server that **shares the desktop with you** instead of taking it over.
It works with any MCP client (Claude Code, Codex, Antigravity, Gemini CLI, Cursor, …).

> **Alpha, macOS only.** Phase 0 of [PLAN.md](PLAN.md). The safety fixes below are unit-tested, but
> they have not yet been benchmarked against other tools. Do not rely on it for anything you
> can't undo.

## What it does differently
- Tells **your** input apart from the agent's (and from other agent sessions) and reports
  "since last step" in every result.
- Refuses to act when it can't see you: input monitor down, password field focused, screen locked.
- Refuses stale actions: clicks need a fresh screenshot; keys/typing need a fresh look at the front window.
- Stops mid-typing or mid-drag the moment you touch the mouse/keyboard or the front app changes,
  and never leaves a button or modifier held.
- No `force` override. Park the mouse in the top-left corner for ~1 s to pause/resume.
- Private by default: no log unless `MAC_COMPUTER_LOG=1`; window titles are redacted unless
  `MAC_COMPUTER_LOG_TITLES=1`.

## Install
Requires macOS, [uv](https://docs.astral.sh/uv/), and Screen Recording + Accessibility permission for
the app that runs your agent.

```bash
claude mcp add mac-computer -- uv run --script /path/to/server.py
```

```bash
codex mcp add mac-computer -- uv run --script /path/to/server.py
```

```bash
agy mcp add mac-computer -- uv run --script /path/to/server.py
```

Gemini CLI: add `{"mcpServers": {"mac-computer": {"command": "uv", "args": ["run", "--script", "/path/to/server.py"]}}}` to `~/.gemini/settings.json`.

## Tools
`screenshot`, `zoom`, `click`, `move_mouse`, `drag`, `scroll`, `key`, `type_text`, `open_app`,
`get_context`, `wait_for_user`, `wait`.

## Develop
```bash
uv run --python 3.12 pytest -q
```

<p align="center"><img src="assets/logo.svg" alt="coseat logo" width="128"></p>

# coseat, alpha

A computer-use MCP server that **shares the desktop with you** instead of taking it over: the
agent takes the seat beside you, not your seat. (It was called `mac-computer` until it ran on
Windows and Linux too.)
It works with any MCP client (Claude Code, Codex, Antigravity, Gemini CLI, Cursor, …) on
macOS, Windows and Linux (X11).

> **Alpha.** See [PLAN.md](PLAN.md) for the roadmap and [what is not done](#honest-limits).
> Do not rely on it for anything you can't undo.

**New: the coseat app (macOS).** A menu-bar voice tutor built on this server: ask out loud, and
Seat, its mascot, circles where to click and talks you through it. See [docs/app.md](docs/app.md).

## What it does differently
- **Knows who did what.** It tells your input apart from the agent's, and from other agent
  sessions, and every result ends with "Since last step".
- **Refuses to act blind.** It won't act if the input monitor is down, a password field is
  focused (or it can't tell), or the screen is locked.
- **Refuses stale actions.**
  - A click needs a screenshot newer than your last click/scroll/keypress and newer than
    another agent's click.
  - Keys and typing need a fresh look at the front window.
- **Stops mid-action.** If you touch the mouse or keyboard, or the front app changes,
  typing/drag/batches stop between events. It never leaves a button or modifier held.
- **Hands the pointer back.** After a click or scroll it returns the pointer to where you left it,
  unless you moved it in the meantime.
- **Stop means stop.** There is no `force` override.
  - To pause or resume, press Ctrl+Alt+Cmd+P (macOS) or park the mouse top-left for about 1 s.
  - After a pause the agent does not move the pointer again.
- **Prefers accessibility.** `see` returns a ref list of UI elements (macOS AX), and `act` batches
  up to 32 steps under one guard, with diffs and `until` waits. It falls back to pixels when the
  tree is thin.
- **Masks password fields** in screenshots (macOS: secure text fields in the front app).
- **Private by default.** No log unless `COSEAT_LOG=1`. Window titles are redacted unless
  `COSEAT_LOG_TITLES=1`.

## Platform support

| | macOS | Windows | Linux X11 | Linux Wayland |
|---|---|---|---|---|
| Input injection | CGEvent, private source, tagged | SendInput, tagged `dwExtraInfo` | XTEST + injection ledger | not yet |
| User vs agent vs other agent | yes (event tap) | yes (LL hooks + Raw Input) | yes (XInput2 raw + ledger) | — |
| Secure-input detection | `IsSecureEventInputEnabled` + focused AX field | secure desktop, UIPI, `ES_PASSWORD`; **browser password fields not yet** | keyboard grab + AT-SPI | — |
| Element tree (`see`/`act` refs) | AX | not yet (pixels) | not yet (pixels) | — |
| Tested on | real Mac, live | CI runner desktop, live | Xvfb in Docker, 28/28 | — |

## Install
You need [uv](https://docs.astral.sh/uv/). On macOS, give the app that runs your agent
Screen Recording, Accessibility and Input Monitoring permission. On Linux, use an X11 session.

**Claude Code** installs it as a plugin, which brings the MCP server and the `shared-desktop` skill:

```text
/plugin marketplace add BHAWESHBHASKAR/coseat
/plugin install coseat@coseat
```

**Any other MCP client:** install the `coseat` command once, then add it to each client.

```bash
uv tool install git+https://github.com/BHAWESHBHASKAR/coseat
```

```bash
codex mcp add coseat -- coseat
```

```bash
agy mcp add coseat -- coseat
```

```bash
gemini mcp add -s user coseat coseat
```

```bash
claude mcp add coseat -- coseat
```

Any other client: a stdio server whose command is `coseat`, no arguments. If the client can't find it,
give the full path (`which coseat`, usually `~/.local/bin/coseat`). Update with
`uv tool upgrade coseat`. Working from a clone instead: `uv run --script /path/to/coseat/server.py`.

**Skill for other agents:** copy `skills/shared-desktop` into the agent's skills folder.
- Codex and Antigravity read `.agents/skills/` in a project, or `~/.agents/skills/` for every project.
- Gemini CLI: `~/.gemini/skills/` (not verified yet).

The repo is also a Python package: `uv build`, then the `coseat` command.

Notes:
- **Linux:** if the server says `DISPLAY is not set`, your client is not passing it on. Add
  `"env": {"DISPLAY": ":0"}` to the server entry.
- **Codex headless:** `codex exec` refuses MCP tool calls unless approvals allow them.

### Tested installs

| Install route | Result |
|---|---|
| macOS, fresh clone, `uv run --script server.py` | 15 tools, `status` and `screenshot` work |
| macOS, built wheel in a clean venv, `coseat` command | same |
| macOS, `uv tool install`, then `coseat` in Claude Code, Codex and Antigravity (2026-12-18) | all three agents called `status` and got `backend: macos` |
| Claude Code plugin from the marketplace | installs; server "✔ Connected"; skill listed |
| Claude Code `claude mcp add` | "✔ Connected" |
| Codex `exec` with the server | agent called `status` and got the result |
| Antigravity `agy mcp add` (exact command above) | agent called `status` and got the result |
| Codex and Antigravity reading `.agents/skills/shared-desktop` | skill found |
| Gemini CLI `gemini mcp add` | config written; **not verified**, no Gemini login on the test machine |
| Linux, clean `python:3.12-slim` + Xvfb, `uv run --script server.py` | 15 tools, X11 backend, input monitor alive, screenshot works |
| Windows (GitHub Actions runner desktop) | unit tests 115 passed; live tests pass: screen capture, typing into Notepad, own input recognized as the agent's. Not yet installed into an agent on Windows |

## Tools
- `see`: element refs, plus an image when the tree is thin.
- `act`: a batch of click / type / key / set_value / press / scroll / wait steps.
- `status`: capabilities and monitor health.
- Pixel and compatibility tools:
  - `screenshot`, `zoom`;
  - `click`, `move_mouse`, `drag`, `scroll`;
  - `key`, `type_text`;
  - `open_app`, `get_context`, `wait_for_user`, `wait`.

Pass `expect_app` for anything that closes, deletes, sends or submits.

## Measured (this Mac, 1920×1080)

| | before (v0) | now |
|---|---|---|
| Screenshot round trip | 159 ms capture | ~64 ms (ScreenCaptureKit helper) |
| `see` (AX tree, TextEdit) | — | 60 ms |
| Fixed post-action sleep | 350 ms | adaptive settle, ~160–200 ms |
| Background subprocess spawns | ~20/s | 0 (only at decision points) |
| Typing text into a field | key events | 15–30 ms, via accessibility in the background |

Against five other computer-use servers on the same Mac, see [bench/compare/RESULTS.md](bench/compare/RESULTS.md).

On macOS, screenshots go through a small ScreenCaptureKit helper that is compiled from
`cu/backends/macos_capture.swift` on first use and cached in `~/Library/Caches/coseat`. It needs
the Xcode command line tools (`xcode-select --install`). Without them, screenshots still work, but
more slowly, through Quartz or the `screencapture` tool.

**SharedDesk** is the co-presence benchmark in [bench/sharedesk](bench/sharedesk): 12 scripted
scenarios on a virtual clock, using the fake backend. Over seeds 0–4 it recorded 0 interference
events, focus steals, wrong-target actions, edits to the user's text and stuck keys. Stop latency
was 39 ms in total.

```bash
uv run python -m bench.sharedesk --backend fake --seed 0
```

## Honest limits
- **Windows:**
  - Live-tested only on a CI runner desktop, not yet on a personal PC with an agent attached.
  - Browser and Electron password fields are not detected; this needs UIA `IsPassword`.
- **Linux:**
  - No Wayland.
  - Only tested under Xvfb + openbox.
- **Element trees:** macOS only. Windows (UIA) and Linux (AT-SPI) use pixels.
- **SharedDesk:** runs on the fake backend only. There are no VM runs yet, and no head-to-head
  results against other computer-use tools yet.
- **Packaging:**
  - Python, not a signed daemon.
  - macOS permissions belong to whatever app launches it.

## Develop
```bash
uv sync && uv run pytest -q
```

Linux tests in Docker:

```bash
docker build -t cu-linux-x11 -f docker/linux-x11/Dockerfile . && docker run --rm cu-linux-x11
```

Layout:
- `cu/core`: OS-agnostic guards, state, report, settle, batch, redaction.
- `cu/backends`: one file per OS behind [base.py](cu/backends/base.py), plus a fake.
- `bench/sharedesk`: the co-presence benchmark.

## License
Apache-2.0

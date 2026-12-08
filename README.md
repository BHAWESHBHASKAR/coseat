# mac-computer (working name), alpha

A computer-use MCP server that **shares the desktop with you** instead of taking it over.
It works with any MCP client (Claude Code, Codex, Antigravity, Gemini CLI, Cursor, …) on
macOS, Windows and Linux (X11).

> **Alpha.** See [PLAN.md](PLAN.md) for the roadmap and [what is not done](#honest-limits).
> Do not rely on it for anything you can't undo.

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
- **Private by default.** No log unless `MAC_COMPUTER_LOG=1`. Window titles are redacted unless
  `MAC_COMPUTER_LOG_TITLES=1`.

## Platform support

| | macOS | Windows | Linux X11 | Linux Wayland |
|---|---|---|---|---|
| Input injection | CGEvent, private source, tagged | SendInput, tagged `dwExtraInfo` | XTEST + injection ledger | not yet |
| User vs agent vs other agent | yes (event tap) | yes (LL hooks + Raw Input) | yes (XInput2 raw + ledger) | — |
| Secure-input detection | `IsSecureEventInputEnabled` + focused AX field | secure desktop, UIPI, `ES_PASSWORD`; **browser password fields not yet** | keyboard grab + AT-SPI | — |
| Element tree (`see`/`act` refs) | AX | not yet (pixels) | not yet (pixels) | — |
| Tested on | real Mac, live | unit tests (+ CI live job) | Xvfb in Docker, 28/28 | — |

## Install
You need [uv](https://docs.astral.sh/uv/). On macOS, give the app that runs your agent
Screen Recording, Accessibility and Input Monitoring permission.

```bash
git clone https://github.com/BHAWESHBHASKAR/computer-use && cd computer-use
```

```bash
claude mcp add mac-computer -- uv run --script "$PWD/server.py"
```

```bash
codex mcp add mac-computer -- uv run --script "$PWD/server.py"
```

```bash
agy mcp add mac-computer -- uv run --script "$PWD/server.py"
```

For Gemini CLI, add `{"mcpServers": {"mac-computer": {"command": "uv", "args": ["run", "--script", "/abs/path/server.py"]}}}`
to `~/.gemini/settings.json`.

The repo is also a package (`uv build` → `mac-computer` console script).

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
| Screenshot round trip | 159 ms capture | 44–70 ms |
| `see` (AX tree, TextEdit) | — | 60 ms |
| Fixed post-action sleep | 350 ms | adaptive settle, ~160–200 ms |
| Background subprocess spawns | ~20/s | 0 (only at decision points) |

**SharedDesk** is the co-presence benchmark in [bench/sharedesk](bench/sharedesk): 12 scripted
scenarios on a virtual clock, using the fake backend. Over seeds 0–4 it recorded 0 interference
events, focus steals, wrong-target actions, edits to the user's text and stuck keys. Stop latency
was 39 ms in total.

```bash
uv run python -m bench.sharedesk --backend fake --seed 0
```

## Honest limits
- **Windows:**
  - Not yet run on a real Windows desktop; it has unit tests only.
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

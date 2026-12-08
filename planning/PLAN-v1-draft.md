# computer-use: plan to open-source and go cross-OS, cross-agent

Status: plan only. Nothing has been moved, changed or pushed yet.
Target repo: https://github.com/BHAWESHBHASKAR/computer-use (public, currently empty)
Source today: `~/.claude/mcp/mac-computer/server.py` (538 lines, Python, macOS only, MCP over stdio)

---

## 1. What we have, and why it is worth open-sourcing

Most computer-use servers assume the agent has the machine to itself. Yours assumes the
**human and the agent share the desktop at the same time**. That is the differentiator and the
plan keeps it at the centre:

| Feature in `server.py` | How it works today |
|---|---|
| Tells user input apart from agent input | Every injected event is stamped (`kCGEventSourceUserData = MAGIC`); a listen-only event tap counts everything else as the user |
| "Since last step" report in every result | Timeline of app/window/clipboard changes, each attributed to user / claude / system |
| Refuses stale coordinate actions | If the user clicked/typed or the front window changed since the last screenshot, click/drag/scroll return `NOT DONE` |
| Waits for the user | Won't act within 1.5 s of user input or while modifiers are held |
| `expect_app` guard | Destructive keys only go to the named app |
| Failsafe | Park mouse in top-left corner ~1 s to pause/resume |
| Secure input / lock detection | Refuses to type into password fields; detects a locked screen |

Verified live today: `get_context` answers correctly (front app, user idle time, user clicks).

### Problems found while checking (fix before publishing)

1. **Instances pile up.** 5 copies are running right now, the oldest for 3+ days (one per Claude Code
   session, never shared). Each one has its own event tap and a poller that spawns `lsappinfo`
   4×/second, so about **20 process spawns/second** in total. Every event is also logged 4–5 times.
2. **The log is unbounded and private.** `~/Library/Logs/mac-computer.log` is 8.4 MB / 134k lines and
   records every window title (chat names, pages you browsed). For a public tool this must be
   **off by default**, rotated and redacted.
3. **First report is stale.** A new session's first result reports user clicks from before it started.
4. **Main display only.** Other displays are invisible and their coordinates can't be reached.
5. **US-ANSI key map only.** `key` breaks on other layouts; few keys covered (no numpad, media, F13+).
6. **Attribution is time-based.** "Who caused this window change" uses 2–2.5 s windows, which goes
   wrong when both act close together.
7. **No accessibility tree.** Everything is pixels, which is slow and fragile. Every serious competitor
   has AX/UIA/AT-SPI element access.
8. **macOS permissions attach to the host app** (Terminal, Claude, Codex…), not to the tool, so users have
   to grant Screen Recording + Accessibility to each agent app separately.

---

## 2. Landscape (so we don't build a me-too)

Crowded space. Aggregator data below, not verified project by project:

- **Microsoft Hybrid Computer Use (HCU):** MIT; Linux/macOS/Windows; code + accessibility + GUI channels;
  targets Codex, Claude Code and Gemini CLI. The strongest general competitor.
- **Cua / Cua Driver:** MIT, all three OSes, CLI + MCP + SDKs, biggest community.
- **Open Computer Use**, **Windows-MCP / MacOS-MCP (CursorTouch)**, **touchpoint**, **computer-mcp**,
  **munim-computer-use** (Rust).
- Built into agents: Codex ships its own computer use ("Sky"; its MCP entry is disabled in your
  `~/.codex/config.toml`). Claude has `mcp__computer-use`. Antigravity has a browser agent.

**Positioning:** don't compete on "controls the desktop". Compete on **"safe to use while you are
using your computer"**: co-presence, attribution, stale-action refusal, pause, audit. Nobody in
that list leads with this. Ship the safety layer as the core and make backends swappable.

---

## 3. Target architecture

```
computer-use/
  src/computer_use/
    core/            # OS-agnostic: the actual product
      timeline.py      # events, attribution, "since last step" report
      guard.py         # preflight: user-active, stale screenshot, expect_app, paused, locked, secure input
      failsafe.py      # pause/resume (corner + hotkey)
      policy.py        # allow/deny apps, confirm-destructive, rate limits, dry-run
      audit.py         # opt-in, rotated, redacted log
    backends/
      base.py          # Backend protocol (below)
      macos/           # Quartz + AX (today's code, moved)
      windows/         # SendInput + LL hooks + UIA
      linux_x11/       # XTest + XRecord + AT-SPI
      linux_wayland/   # portal RemoteDesktop/libei + Screenshot/ScreenCast portal + AT-SPI
      fake/            # deterministic backend for tests
    daemon.py        # ONE per user session, owns taps/hooks; MCP servers connect to it
    server.py        # MCP (stdio + streamable HTTP), thin, talks to daemon
  tests/  docs/  examples/agents/
```

**Backend protocol** (what each OS has to provide):
`displays()`, `screenshot(display)`, `inject_mouse/keys/text/scroll(tagged)`,
`observe_input(callback)` (must say *injected by us* vs *user*), `front_app_window()`,
`clipboard_change_count()`, `secure_input()`, `locked()`, `a11y_tree(app)`, `a11y_act(element, action)`.
Each backend declares **capabilities**, and the core degrades honestly (e.g. "cannot see user input on
this system" goes into every report instead of silently pretending).

**Single daemon:** fixes the 5-instance problem. First MCP server starts it; others attach over a
local socket. One tap, one poller, one timeline shared by every agent: the timeline can then also
say **which agent** did something (claude / codex / antigravity), which nobody else does.

### How "user vs agent" works on each OS (the hard part, checked)

| OS | Inject | Observe user | Tag our own events | Notes |
|---|---|---|---|---|
| macOS | `CGEventPost` | listen-only `CGEventTap` | `kCGEventSourceUserData` (today) | Needs Screen Recording + Accessibility. Consider a signed helper `.app` so permission is granted once, not per agent app |
| Windows | `SendInput` | `WH_MOUSE_LL` / `WH_KEYBOARD_LL` hooks | `dwExtraInfo` magic + `LLMHF_INJECTED` flag | UIPI: can't drive elevated windows unless we're elevated; UAC secure desktop can't be seen (detect, report) |
| Linux X11 | XTest | XRecord / XInput2 raw events | no tag field, so track our own injections by time+value | Works well |
| Linux Wayland | xdg RemoteDesktop portal + **libei** (GNOME 46+, KDE 6) | **not possible** for a normal client; optional evdev if user is in `input` group | n/a | Consent dialog per session (persistable); wlroots/Hyprland portal lacked RemoteDesktop at last check, so fall back to `zwlr_virtual_pointer` |

---

## 4. Tools (MCP surface)

Keep current tools and names, add:

- `screenshot(display?)`, `list_displays`, plus `zoom` (exists)
- **Element tools:** `find_elements(app, role?, name?)`, `element_tree(app, depth)`, `click_element(id)`,
  `set_value(id, text)`, `press(id, action)`: faster and resolution-independent; pixels stay as fallback
- `key` with layout-aware mapping and full key set; `type_text` (exists, already Unicode-safe)
- `hotkey_pause` (a global shortcut in addition to the corner)
- `list_apps`, `list_windows`, `focus_window`
- `clipboard_read/write`: opt-in only
- **Compat mode:** optional single `computer` tool that accepts the Anthropic `computer_*` and
  OpenAI CUA action shapes, so API users (not just MCP clients) can plug it in.

Every result keeps the "Since last step" footer. That is the product.

---

## 5. "Any agent": install and test matrix

All of these speak MCP stdio, so one server covers them; each just needs a documented snippet:

| Agent | On this Mac | How to add |
|---|---|---|
| Claude Code / Claude desktop | yes | `claude mcp add computer-use -- uvx computer-use-mcp` |
| Codex CLI 0.173 | yes (`/Applications/ChatGPT.app/.../codex`) | `codex mcp add computer-use -- uvx computer-use-mcp` / `~/.codex/config.toml` |
| Antigravity `agy` 1.5.25 | yes | `agy mcp add …` / `~/.gemini/antigravity/mcp_config.json` |
| Gemini CLI 0.39.1 | yes | `~/.gemini/settings.json` `mcpServers` |
| Cursor, VS Code, Windsurf, Zed, Goose | no | documented JSON snippets |

Ship an `AGENTS.md`/skill snippet that teaches any agent the co-presence rules (read the footer,
respect `NOT DONE`, use `expect_app`).

**Cross-agent eval** (runs here, headless): the same 6 scripted tasks
(TextEdit write+save, Finder rename, System Settings read, multi-window switch, "user interrupts
mid-task", "password field refusal") driven through `claude -p`, `codex exec`, `agy -p`.
Record pass/fail + steps + time per agent. That table also goes in the README.

---

## 6. Phased roadmap

**Phase 0: publish macOS v0.1 (about a day)**
- Copy `server.py` into the repo, package as `computer-use-mcp` (pyproject, `uvx` entry point)
- Fix: log off by default + rotation + no titles unless `--log-titles`; reset counters at session start;
  replace `lsappinfo` subprocess polling with `NSWorkspace` notifications on a run loop
- LICENSE (MIT or Apache-2.0), README with demo GIF, SECURITY.md, CONTRIBUTING.md, install snippets for the 4 agents
- GitHub Actions: lint + unit tests (fake backend) on macOS
- Tag v0.1.0, publish to PyPI

**Phase 1: core/backend split + daemon (2–3 days)**
- Extract `core/` and `backends/macos`; fake backend; unit tests for guard/timeline/attribution
- Single daemon (fixes duplicate instances), per-agent attribution
- Multi-display, layout-aware keys, global pause hotkey

**Phase 2: accessibility (2–3 days)**: macOS AX element tools; screenshot can optionally overlay element ids

**Phase 3: Windows backend (3–5 days)**: SendInput + LL hooks + UIA (via `comtypes`/`uiautomation`),
DPI awareness, UAC/secure-desktop detection; CI on `windows-latest`; needs a real Windows box or VM for the user-input tests

**Phase 4: Linux (4–6 days)**: X11 first (CI with Xvfb), then Wayland via portal+libei on GNOME/KDE, AT-SPI;
explicit capability report where user-input observation is impossible

**Phase 5: policy & eval**: allow/deny app lists, confirm-destructive, dry-run, rate limits;
cross-agent eval table in README; Anthropic/OpenAI compat tool

---

## 7. Decisions for you

1. **Language.** Recommend **staying in Python** (fastest path, pyobjc/pywin32/python-xlib exist, `uvx` install).
   Rust/Go would give a single signed binary and its own macOS permission identity, at the cost of
   rewriting everything. Revisit after v0.3.
2. **License.** Recommend **Apache-2.0** (patent grant, still permissive) or MIT.
3. **Package/name.** e.g. `computer-use-mcp` on PyPI (check it's free); the repo is already `computer-use`.
4. **Order.** Recommend shipping macOS v0.1 first (Phase 0), then Windows before Linux (bigger user base, cleaner APIs).
5. **Test machines.** Windows and Linux user-input tests need real machines/VMs. Do you have them (UTM/Parallels here?).

## 8. Before anything goes public

- No personal data in the repo (the current source has none; the log file must never be committed)
- `.gitignore` for logs/screenshots, and the default build must never write window titles
- Pushing to the public repo is a one-way door: I'll show you the exact diff and ask before the first push.

# Plan (Fable): the best open-source computer-use tool

Author: planner 3 of 3 (Claude Fable 5.2). Written 2026-12-08. Sections 1 to 6 were written before reading
`PLAN.md`; section 7 was written after.

Conventions: every competitor fact has a URL I fetched today. **[guess]** marks my estimates.
**[secondary]** marks a number that comes from an aggregator or a competitor's README, not from the
project it describes.

---

## 0. The three conclusions that shape everything else

1. **The technique set in the brief is already shipped, under permissive licences, by three projects.**
   "Accessibility + vision hybrid, element refs, batching, diffs, verify-after-action, settle waits, zoom,
   daemon" describes Microsoft HCU 1.0 (MIT, 30 Oct 2026), Cua Driver 0.73 (MIT) and munim-computer-use
   0.16.5 (Apache-2.0, 3 Dec 2026). Building that set again is the entry fee. It cannot be the claim.
2. **Nobody models the human.** HCU says so in its own words: it "targets a desktop the agent has to
   itself" and tells users to "use a dedicated desktop or a disposable VM". Cua Driver, munim and Codex
   handle a shared desktop by *avoidance* (deliver input in the background). Avoidance does not tell the
   agent what the user did, does not protect focus-bound keys, the clipboard or a stale plan, and it
   stops working exactly where it is hardest: Chromium/Electron/WPF on Windows, every pointer action on
   Linux, most of Wayland. This project's existing idea (input provenance + a "since last step" timeline
   + refusing stale actions) is the one thing none of them have. No public benchmark measures it either.
3. **"Better than every tool" has to become a scorecard of falsifiable claims.** A tool does not own an
   OSWorld score; the model and the harness do. The only fair method is the one HCU uses: fix model,
   harness, tasks and step budget, swap only the tool. On that method I expect: a clear win on
   co-presence, parity-within-noise with HCU on accuracy and cost, and a win on Wayland coverage against
   everyone except Cua. Promising more than that before measuring would be wrong.

---

## 1. Competitor table

| Tool | Architecture | OSes | Published numbers | Best at | Worst at / known weaknesses | Sources |
|---|---|---|---|---|---|---|
| **Microsoft Hybrid Computer Use (HCU) 1.0** | Go core, native providers (Swift / C# FlaUI UIA3 / Python AT-SPI). Two MCP tools, `AX` and `GUI`, beside the agent's own shell. Compact tree with short refs, batches of up to 64 actions with in-call waits, AX diff after the batch, target guard (ref re-resolved live) and layout guard (coordinate refused with `gui_frame_stale` if the window under the point changed). One daemon per desktop with one input lock. | Linux **X11 only**, macOS 14+, Windows 10/11 | Same model and harness, vs Cua Driver: OSWorld 1.0 (360 tasks, GPT-5.4) **70.13% vs 62.47%**, input tokens -67%, time -40.7%, cost -59.1%. Windows Agent Arena (111 tasks) **80.86% vs 71.89%**, cost -50.6%. MacAgentBench UI subset **25/28 vs 24/28**. WeaveBench 53.25% vs 46.37%. OSWorld 2.0 (108 tasks) 72.37% Partial with GPT-6 Astra, 35.19% Binary with Claude Opus 5. | The interface design, and the evaluation method. It is the current reference for accuracy per dollar. | Built for a dedicated desktop: sends real input, no background delivery, no user detection, no Wayland. On Windows, keypress steps take US-layout punctuation only and tree reads cap at 15 s with partial coverage on big windows. Provider protocol is private. Claude Code needs a schema adapter script. | https://github.com/microsoft/Hybrid-Computer-Use , https://microsoft.github.io/Hybrid-Computer-Use/llms-full.txt , https://arxiv.org/abs/2610.41432 , docs/MCP.md and docs/PLATFORMS.md in the repo |
| **trycua/cua (Cua Driver 0.73)** | Rust daemon + UniFFI SDKs (Python, TS), MCP via `cua-driver mcp`. Accessibility first, background delivery by default with foreground fallback, `run_steps`, `snapshot_id` / `element_token`, agent cursor overlay, permission modes (`standard`, `bounded`, `unrestricted`), `--text-only`. Optional AGPL OmniParser perception extension (frozen). | macOS 14+, Windows, Linux X11, Wayland per compositor (Sway supported with limits, GNOME via portal/libei + a Shell helper, KDE and Hyprland experimental, niri no background input) | No headline score of its own in the README. It is HCU's baseline (numbers above). In munim's read benchmark: 0.11 to 0.20 s per window read on macOS, 2.3K tokens **[secondary]**. | Background operation and the broadest, most honest platform matrix (per-toolkit, per-compositor "action support ledger" with E2E oracles for focus, z-order, cursor and input leak). | One action per call was its weakness in HCU's comparison (40.6 steps vs 24.9). Background delivery refuses many shapes (drags, some scrolls, keys to minimized windows). Lower-integrity process cannot drive elevated Windows apps. No model of what the user did. Fast churn (Computer History deprecated in weeks; bench relicensed to FSL). | https://github.com/trycua/cua , https://raw.githubusercontent.com/trycua/cua/main/libs/cua-driver/README.md , https://cua.ai/docs/cua-driver/concepts/platform-support |
| **munim-computer-use 0.16.5** | Swift server on macOS, Rust on Windows/Linux, 41 tools with identical schemas. Accessibility first, background input (SkyLight and per-process events on macOS; UIA patterns and posted window messages on Windows), agent pointer overlay, on-device OCR fallback with clickable ids, settle on accessibility-notification quiet, `return_state`, `run_steps`, Chrome extension with its own tab group, `policy.json` allow / ask / block per app and site. | macOS, Windows, Linux (AT-SPI + X11; native Wayland apps get element actions, not coordinate clicks) | Own micro-benchmark, 3 Dec 2026: window read 0.04 to 0.12 s on macOS Finder at about 1.0K tokens, 0.13 s on Windows Explorer at about 2.9K tokens, 0.25 s on Linux Thunar. Click by id 0.35 s vs Cua 0.43 s. No task-success benchmark. | Fastest reads, the best documented shared-desktop behaviour ("your mouse stays yours", guaranteed on macOS), the best policy model, a fair micro-benchmark method (shuffled turn-taking, medians). | 41 tools is a large schema. macOS guarantee depends on private SkyLight APIs. Windows background works for UIA patterns and classic Win32 only; Chromium, Electron, WPF, UWP move the real pointer. All Linux pointer input moves the real pointer. Says itself it is "a guard rail ... not a sandbox". No task-level accuracy numbers. | https://github.com/munimtechnologies/munim-computer-use (README) |
| **Open Computer Use (iFurySt/open-computer-use 1.1.6)** | Open clone of Codex Computer Use, accessibility based, MCP, npm/brew install, Skills for Codex and Claude Code, "Locked Use" on macOS. | macOS 14+, Windows, Linux | None of its own. In munim's benchmark: 1.3 to 18 s per read on macOS, 4 to 11 s on Linux, 8.8K to 44K tokens **[secondary]**. | Easiest install (`npm i -g`, per-agent install commands). Mirrors the Codex tool surface. | Slow, token-heavy reads; real cursor; no batching; no benchmark. | https://github.com/iFurySt/open-codex-computer-use , munim README |
| **CursorTouch Windows-MCP 0.9** | Python, UI Automation tree + real input, `Snapshot` state tool, DOM mode for browsers, shell tool. | Windows 10/11 only (needs Python 3.14+) | Claims 0.2 to 0.5 s between actions; "2M+ users" in Claude Desktop Extensions. In munim's benchmark its `Snapshot` listed 0 files in Explorer **[secondary]**. | Distribution and reach. | Foreground only, real cursor, no guards, one OS. | https://github.com/CursorTouch/Windows-MCP |
| **CursorTouch MacOS-MCP 0.4** | Python, AX tree + AppleScript + real input, launchd service option. | macOS 12+ | None. In munim's benchmark 1.6 s to 63.6 s per read as a Finder folder grows **[secondary]**. | Simple; AppleScript tool. | Slow on large trees; permissions attach to terminal + Python + uv; foreground only. | https://github.com/CursorTouch/MacOS-MCP |
| **Touchpoint (touchpoint-py, alpha)** | Python library + MCP server over AT-SPI2 / UIA / AX, plus CDP for Chromium and Electron content. Vision and no-vision modes, `diff_snapshot`, auto-verify flags such as `(no change detected)`. | Linux, macOS, Windows | None. | Clean library API; CDP merge for Electron; works with text-only local models. | Alpha. Linux input needs `xdotool`, so no pure Wayland input. Synchronous CDP. Uneven role parity on Windows. | https://pypi.org/project/touchpoint-py/ , repo README |
| **computer-mcp (commandAGI)** | Cross-platform automation library with MCP (stdio and HTTP/SSE) per its listing. | cross-platform (claimed) | None found. | Unknown. | I could not verify it: the README on `main` returned 404 today. The name is also ambiguous: munim benchmarks a different "computer-use-mcp 7.8.0 (zavora)" at 0.6 to 1.2 s and 12K to 29K tokens per read **[secondary]**, and domdomegg/computer-use-mcp is a nut.js screenshot server. | https://github.com/commandAGI/computer-mcp , munim README |
| **UI-TARS desktop** | Electron app driving a fine-tuned vision-language-action model (UI-TARS / Seed), pixels only, local and remote operators. | Windows, macOS, browser | UI-TARS-2: 53.1% OSWorld-Verified at 100 steps, 50.6% Windows Agent Arena **[secondary]**. | Self-hosted, no frontier API needed; grounding by a specialised model. | It is an agent app, not a tool for other agents. Pixels only. Well below frontier scores. | https://github.com/bytedance/UI-TARS-desktop |
| **OpenAI Codex / ChatGPT desktop Computer Use** | Closed plugin. Per-app approvals, admin policy, locked use on macOS. | macOS (background, "while you keep working elsewhere") and Windows (foreground: "can't operate in the background while you keep using the same Windows session") | OpenAI reports 72.6% Partial on an OSWorld 2.0 offline subset with GPT-6 Astra (as cited by HCU). | Product polish and trust model. In locked use it relocks the Mac when it "detects local keyboard or pointer input". | Closed, Codex only, cannot automate terminals or itself, foreground on Windows, no Linux. | https://learn.chatgpt.com/docs/computer-use.md |
| **Anthropic computer use tool** | API tool schema `computer_toolset_20260801` (17 actions incl. `zoom`). The developer writes the executor. Screenshots only. | Whatever the executor runs on; reference demo is Linux in Docker | No OSWorld figure on the docs page. Screenshot costs "roughly 1,000 to 1,800 input tokens"; images up to 2,576 px long edge and 4,784 visual tokens on current models; oversized images are rejected. | The schema Claude is trained on; injection classifiers on tool results. | It is a schema, not a driver: no accessibility, no guards, no desktop integration. Docs admit Claude "sometimes assumes outcomes" without checking. | https://platform.claude.com/docs/en/agents-and-tools/tool-use/computer-use-tool |
| **Gemini computer use** | API tool with three environments: browser (20 actions), mobile (10), desktop (17). Coordinates normalised 0 to 999. `safety_decision` with `require_confirmation`. | Executor-defined | None on the docs page. | Built-in confirmation protocol for risky actions. | Schema only, pixels only; docs recommend a sandboxed VM. | https://aistudio.google.com/docs/computer-use |
| **browser-use 1.0** | The model writes Python against raw CDP in a persistent REPL. "Ultrafast" mode acts on accessibility-tree ids. | Any OS with Chrome; cloud browsers | Own "BU Bench V2" only. | The browser share of work: code execution over CDP beats any desktop-level driver for web tasks. | Browser only. Domain rules are "a guard for an aligned model, not a sandbox". | https://github.com/browser-use/browser-use |

**Benchmark context (needed to read the table):**

- OSWorld-Verified is saturated for frontier models: third-party trackers list 85% to 90% against a
  72.36% human baseline, and the official page loads its table by script so I could not read it directly
  (https://os-world.github.io/ ; trackers: https://yutori.com/leaderboards/osworld-verified.md ,
  https://www.benchlm.ai/benchmarks/osworld-verified **[secondary]**). A tool comparison on this board
  with a top model has no headroom.
- OSWorld 2.0: 108 long-horizon tasks, about 27 weighted checkpoints each, Binary and Partial scores
  (https://arxiv.org/abs/2606.29537). Best reported Binary is in the 35% to 45% range, so it still
  separates systems.
- OSWorld-Human: the best agents take **2.7x to 4.3x more steps** than the human-minimum trajectory and
  large-model calls are most of the latency (https://arxiv.org/abs/2506.16042).
- macOS benchmarks: macOSWorld (202 tasks, 30 apps, https://arxiv.org/abs/2506.04135), MacAgentBench
  (676 tasks, 25 apps, https://arxiv.org/pdf/2606.22557), MacArena (421 tasks **[secondary]**).
- No benchmark tests a human and an agent on one desktop at the same time. The closest are DeskCraft
  (simulated interruptions as instructions, https://arxiv.org/abs/2606.03103) and InterruptBench (web).
- ScreenSpot-Pro measures grounding, not task success; trackers disagree on the leader (about 88% to 93%
  with tools **[secondary]**). I do not use it as a product claim.

---

## 2. What wins on accuracy for hard tasks (ranked by expected impact)

Evidence first. HCU's ablation is the best available: with model and harness fixed, the interface alone
moved OSWorld 1.0 by +7.66 points and Windows Agent Arena by +8.97 points, and "nearly all of the gain
comes from tasks where HCU makes at least one AX or GUI request". The ranking below follows that, plus
what the current `server.py` gets wrong.

1. **Keep the agent's own shell as the first channel, and say so in the instructions.** File edits, CLI,
   AppleScript/JXA, PowerShell/COM, D-Bus/UNO beat any GUI path when they exist. The tool does not wrap
   the shell. It ships a short skill ("code first, then elements, then pixels") and `apps` reports
   whether an app is scriptable. Cost: days. Impact: largest, because whole multi-step GUI sequences
   disappear.
2. **Element refs that are re-resolved against the live tree before every action, and fail instead of
   misfiring.** Short refs (`w3`, `e41`) bound to one window; an action on a ref whose role, name or
   window changed returns `stale_ref` with the fresh subtree. This removes wrong-target clicks, which
   are the worst failure on dense UIs and dialogs. HCU, Cua and munim all do this; it is mandatory.
3. **Effect and diff returned in the same call (built-in verify-after-action).** Each step reports the
   effect on its target (`value "" -> "camera"`), windows opened or closed, focus moves, and an explicit
   `no_change` flag. Anthropic's docs name "assumes success without checking" as a known failure; a
   `no_change` flag is the cheapest fix. This is the main error-recovery mechanism.
4. **Condition waits inside the call, never fixed sleeps.** `until: {window | text | ref state | gone |
   settle}`. Settle means "the tree or pixels changed, then stayed quiet for 0.4 s", driven by
   accessibility notifications where the OS has them. The current server sleeps 0.35 s after every
   action and 1.2 s after `open_app`, which is both too slow for fast UIs and too short for slow ones.
5. **A first-class pixel path with a layout lease.** This matters more than the other planners will
   probably say: in HCU's data **Claude Opus 5.5 sent 94% of its desktop requests to GUI**, while
   GPT-5.4 sent 80% to AX. The user's main agent is Claude Code, so the screenshot path is the path that
   will actually run. It needs: window-scoped capture, a frozen frame per observation id, `zoom` on that
   frozen frame (the current `zoom` takes a new grab, so its pixels may not match the screenshot the
   coordinates came from), origin and scale metadata in every image, per-display support, and refusal of
   a coordinate whose underlying window moved, closed or was covered.
6. **Dialog-first scoping.** While a sheet, alert or modal blocks a window, list only its controls and
   say so; actions behind it fail with `window_blocked`. Dialogs are a named hard case in the brief and
   this rule makes them easy.
7. **Real drag and drop.** Press, hold past the drag threshold, move with eased intermediate points,
   dwell over the target, release, then check the effect. The current drag is 20 linear steps in 300 ms
   with no dwell, which fails on Finder spring-loading and HTML5 drag targets **[guess from the code,
   not measured]**. Offer semantic alternatives first (set window position or size, file open via
   script).
8. **Text entry that is bound to an element.** Prefer set-value through accessibility; otherwise type
   in chunks and check focus identity before each chunk. Shortcuts are mapped through the active
   keyboard layout (`UCKeyTranslate`, `VkKeyScanEx`, xkbcommon). HCU rejects non-US punctuation in
   keypress steps, so correct layouts are a small real win.
9. **OCR with clickable ids for windows that expose no tree** (games, canvases, remote desktops, some
   Qt/Java). On-device only: Apple Vision, Windows.Media.Ocr, a small ONNX model on Linux. munim has
   this; HCU does not.
10. **Chromium and Electron handling.** Ask for the tree (`AXManualAccessibility` /
    `AXEnhancedUserInterface`) and wait for it; offer a CDP attach for web content. Do not build a
    browser agent: point browser-heavy work at Playwright MCP, Claude in Chrome or browser-use, which
    are strictly better there.
11. **Typed errors with a recovery hint and fresh state attached** (`stale_ref`, `frame_stale`,
    `user_active`, `window_blocked`, `foreground_required`, `secure_input`, `no_change`,
    `wait_timeout`). One failed call should give the model everything it needs to retry correctly.
12. **Set-of-marks overlays and a separate grounding model: optional, late.** Frontier models in late
    2026 ground coordinates natively and competitors gained their points without marks. Marks help weak
    or text-only models; make `marks: true` an option and a pluggable `locate(description)` hook a
    phase-5 experiment. **[guess]** on the size of the benefit; measure before investing.

Long-horizon tasks are helped mostly by items 1, 3 and 4 plus an append-only, text-first result format
that keeps the harness's prompt cache valid (HCU's argument: dropping old screenshots changes the prompt
prefix and breaks the cache).

---

## 3. What wins on speed and token efficiency

**The unit that matters is the model turn, not the click.** HCU uses about 7 s per model turn; tool
latency is 0.04 to 0.4 s. Removing one turn is worth more than making every action instant. So:

| Lever | Number | Source or basis |
|---|---|---|
| Batch actions with in-call waits | -36% tool calls, -39% steps, -41% time on OSWorld 1.0 vs one action per call | HCU results table |
| Diff instead of a new observation | -67% input tokens on OSWorld 1.0, -68% on Windows Agent Arena | HCU results table |
| Text tree instead of a screenshot | Window read is about 1.0K tokens (Finder) to 2.9K (Explorer); a 1366x768 screenshot is 49 x 28 = 1,372 visual tokens; the current server's 1440x900 image is 52 x 33 = 1,716 | munim README; formula `ceil(w/28) x ceil(h/28)` from Anthropic docs |
| Changed-region crop after a pixel action | A 400x300 crop is 15 x 11 = 165 tokens, about 10x less than a full frame | same formula |
| Window-scoped capture | A 900x600 window is 33 x 22 = 726 tokens vs 1,372 to 1,716 for the desktop | same formula |
| Viewport-only trees, rows one per line, off-screen items counted not listed | Explorer read went 2.5K to 1.9K tokens and 0.40 s to 0.16 s across munim releases | munim README |
| One request per window for attributes | `AXUIElementCopyMultipleAttributeValues`, UIA `CacheRequest`, AT-SPI cache. munim got about 20% from the UIA8 client alone | munim README |
| Tree cache invalidated by accessibility events | HCU reuses an unchanged Linux tree when no event arrived, so settle polls are cheap | HCU docs/MCP.md |
| Small tool surface | HCU exposes 2 tools; munim 41. Every tool schema is paid on every request in clients that do not defer tools. Target: 4 tools, under 1.5K schema tokens **[guess]** | READMEs |
| Daemon | Removes the 5 duplicate servers, the `lsappinfo` subprocess 4 times a second in each, per-call `screencapture` subprocess and temp file, and cold starts through `uv run` | current code |

Latency targets for our own code (to be measured, **[guess]** until then): tree read p50 under 100 ms
on macOS and 200 ms on Windows; action + settle + diff p50 under 300 ms; screenshot p50 under 80 ms
(ScreenCaptureKit / Windows Graphics Capture / PipeWire, no subprocess); daemon idle CPU under 0.5%
with zero subprocess polling.

Image policy: capture at logical (1x) resolution, long edge at most 1366 for a full desktop, never
upscale, PNG for crops and zooms (JPEG at quality 75, as now, damages small text and saves no tokens,
since tokens depend on dimensions only), cap `zoom` output so it can never exceed the client's image
limit (the current `zoom` can return a full-Retina crop that the Claude toolset would reject). Pick the
size profile once per session from the client name, not per call.

Co-presence adds one more speed lever that no competitor has: **scoped invalidation**. The current
server refuses every coordinate action after any user click or key anywhere. If the user types in their
editor while the agent works in another window, that is a refusal and a wasted turn each time.
Invalidate only the observations of windows that actually received user input or changed geometry.

---

## 4. Architecture

### 4.1 Shape

```
 Claude Code   Codex   Gemini CLI / Antigravity   Cursor   raw API loop   shell
      |          |              |                    |           |          |
   [cu mcp]   [cu mcp]       [cu mcp]             [cu mcp]   [adapters]  [cu CLI]     thin stdio shims
      \__________|______________|____________________|___________|__________/
                                |  local socket (0600) / named pipe, per-client token
                         +------v-------------------------------------------+
                         |  cud: ONE daemon per login session                |
                         |  sessions | arbiter (input lease) | policy        |
                         |  provenance monitor | timeline | observation store|
                         |  AX engine (refs, diff, settle) | GUI engine      |
                         +------+----------------+----------------+---------+
                                |                |                |
                           macOS backend    Windows backend   Linux backend (X11, Wayland)
```

- **One daemon per login session**, started on demand, owned by a signed app bundle on macOS so that
  Accessibility and Screen Recording are granted once, to it, and not to every terminal and IDE. Cua's
  README documents why this is required: macOS attributes grants to "a responsible app identity, not
  simply to an executable path". This fixes "5 servers", "permissions per host app" and "never shared"
  in one move.
- **Language: Rust, one static binary** (objc2 for AX / CoreGraphics / ScreenCaptureKit, the `windows`
  crate for UIA / Win32, `atspi` + `x11rb` + `reis` (libei) + `evdev` on Linux). Reasons: an event-tap
  callback must return in microseconds (a slow Python callback gets the tap disabled by timeout and
  events are lost while it is off); a no-runtime binary is what makes `brew`, `winget`, `npx` and a
  notarised app practical; one language instead of HCU's four. Python stays as an SDK. This is a
  judgment call; the alternative (keep Python, add pyobjc AX) is faster for two weeks and slower after.
- **Do not depend on a competitor at runtime.** HCU's provider protocol is declared private; Cua churns
  quickly. Read their MIT code as reference and reuse their test ideas (Cua's fixture apps with focus /
  z-order / cursor / input-leak oracles are the right way to test this).

### 4.2 Modules

| Module | Job |
|---|---|
| `provenance` | Classify every input event as `user`, `agent:<session>`, or `other-injector`, with time, kind and target window. Never stores key codes or text. |
| `world` | Event-driven model of apps, windows, focus, geometry, z-order, clipboard change count, secure-input and lock state. No polling of subprocesses. |
| `timeline` | Bounded ring buffer of (time, actor, event, target, confidence). Feeds "since last step". In memory by default. |
| `observe` | Tree reads with refs, find, diff; window and display capture; frozen frames with ids; zoom; OCR fallback. |
| `act` | Batch executor: validate whole batch, then per step: guard, dispatch on the least intrusive channel, wait, record effect. |
| `arbiter` | The input lease. Decides whether a step may use the shared pointer or keyboard now, waits for user quiet, aborts mid-burst on user input, restores pointer and focus. Serialises all agent sessions. |
| `policy` | allow / ask / block per app and site, protected apps, foreground rule, client approval. Invalid file blocks everything (munim's rule; it is the right one). |
| `frontends` | MCP stdio shim, streamable HTTP MCP on localhost, CLI, Python and TypeScript SDKs, native-schema adapters. |
| `doctor` | Permission and capability report per OS, with exact fixes. |

### 4.3 The co-presence core (the differentiator)

**Channels, ordered by how much they intrude.** Every step uses the lowest one that works and the
result says which one was used:

| Level | Channel | Touches user's pointer or focus? |
|---|---|---|
| 0 | Agent's own shell and app scripting | No |
| 1 | Accessibility action (press, set value, select, scroll-to, menu) | No |
| 2 | Event addressed to one process or window (public APIs by default) | No |
| 3 | System-wide injected input under an **input lease** | Yes, briefly, then restored |

**Input lease (level 3 only).** (a) Wait until no physical key or button is down, no drag is in
progress and the user has been quiet for an adaptive grace period. (b) Record pointer position, front
app, focused element. (c) Run the burst with the provenance monitor live; any physical event aborts the
remainder, releases any held button or modifier, and returns `interrupted_by_user` with what did and did
not run. (d) Restore pointer and focus. (e) Report `borrowed: {pointer_ms, focus}`. Agent events use a
private event source with explicit modifier flags so a Shift the user is holding cannot turn a click
into a shift-click (the current code uses the combined session source for mouse events).

**Observation leases, scoped per window.** Each observation gets an id and records, per window: id,
bounds, z-order, tree generation and a count of user events that targeted it. An action is refused only
if *its* target window's record changed. User activity elsewhere does not invalidate it.

**Keys are bound to a window.** A `key` or `type` step carries (implicitly, from the last observation)
the window it is meant for. If focus is elsewhere, level 1 or 2 delivers to the right window or the
step fails. The current design relies on the model remembering to pass `expect_app`; a destructive
`cmd+w` without it goes to whatever is in front.

**Fail closed when the monitor is blind.** While secure input is on, the tap receives no keyboard
events, so a user typing a password looks idle. The current server only blocks `type_text` in that
state. The rule must be: monitor blind (secure input, lock screen, UAC secure desktop, elevated
foreground window, missing permission) means no level-3 input.

**Attribution without time windows.** An agent action knows its target window and the settle window
that follows it; a user event knows its target. A change in window W is attributed to whoever last
targeted W. If both did inside the same interval the timeline says `ambiguous`. It does not guess.

**Awareness.** Every result ends with a compact, structured "since last step": user input counts per
window (never content), app and window changes with actor, clipboard changed, other agents' actions.
Empty when nothing happened. `wait(for: "user_idle" | "user_done" | condition)` and
`handoff(message)` let the agent give the user a step (a password, a 2FA code) and resume when the
timeline shows it was done.

**User controls.** A global hotkey and a menu-bar / tray item for pause and stop, with state shown
(acting, waiting for you, paused). Keep the corner gesture as an option only: top-left collides with
macOS Hot Corners and the Apple menu. Stop must cut input within one event (target under 50 ms
**[guess]**) and leave no button or modifier held.

**Clipboard.** Never paste to type. If a clipboard write is requested, save and restore it and record
it in the timeline.

### 4.4 User-versus-agent detection per OS

| OS | Observe physical input | Mark our own input | Blind spots and the fail-closed rule |
|---|---|---|---|
| **macOS** | Listen-only `CGEventTap` at session level, serviced on a dedicated run-loop thread. Classify by `kCGEventSourceUnixProcessID` (0 for hardware) and `kCGEventSourceStateID`, not only by the magic value. | `kCGEventSourceUserData` stamp plus the daemon's own pid. A different pid (RustDesk, another driver) is `other-injector`, reported separately; remote-desktop pids can be configured to count as the user. | Secure input hides keys; lock screen. Process-addressed events may not pass a session tap **[guess, test in phase 1]**, which is fine because we record our own. Needs Accessibility (or Input Monitoring) for the tap. |
| **Windows** | Raw Input with `RIDEV_INPUTSINK` on a message-only window: `hDevice == NULL` means injected. Optional `WH_KEYBOARD_LL` / `WH_MOUSE_LL` for `LLKHF_INJECTED` / `LLMHF_INJECTED`. Raw Input is preferred: a slow low-level hook is silently removed by the OS and it adds latency to the user's own typing. | `SendInput` with a magic `dwExtraInfo`; UIA patterns and posted messages generate no hardware input at all. | Elevated foreground windows (UIPI), UAC secure desktop, other sessions. Rule: foreground integrity higher than ours means refuse. Global input listeners look like keyloggers to endpoint security; ship signed, document that only time, kind and device are kept. |
| **Linux X11** | XInput2 raw events on the root window; XTEST input arrives from the "Virtual core XTEST" devices, so hardware and injected are distinguishable by source device. Better where permitted: read physical devices through evdev. | Inject through our own named uinput device where permitted (perfect attribution), otherwise XTEST under the daemon's lock. | Without `input` group or a udev rule, evdev is unavailable; XI2 still works. |
| **Linux Wayland** | No global input observation exists by design. Only reliable source: evdev on physical devices (needs the `input` group or a udev `uaccess` rule installed once). Injection through the RemoteDesktop portal / libei never appears in evdev, so everything evdev sees is the user. | Portal RemoteDesktop + libei (GNOME, KDE), `wlr-virtual-pointer` / `virtual-keyboard` (Sway, Hyprland), uinput as fallback. | If evdev is not readable: report `user_tracking: unavailable`, allow levels 0 to 1 only by default, and require explicit opt-in for level 3. Screen capture needs the ScreenCast portal (one prompt, restore token). AT-SPI gives no global coordinates, so coordinate actions are limited to what the compositor exposes. |

Honest tiers to publish: macOS tier 1, Windows tier 1, X11 tier 2, Wayland GNOME / KDE / Sway tier 2
with element actions solid and pixel actions partial, other compositors tier 3.

### 4.5 MCP tool surface (4 tools)

Names are short and do not collide with built-in tools. Every result starts with one JSON status line
(`ok`, `code`, `hint`, `channel`, `completed`, `requested`), then effects, then the diff or image, then
"since last step".

```
see(
  target: "frontmost" | "desktop" | app name | "w3" | "e41",   # default frontmost
  mode: "auto" | "tree" | "diff" | "image" | "text",          # auto = tree, image only if tree is poor
  find: {role?, name?, text?, limit?},                          # search instead of a full tree
  region: [x0,y0,x1,y1] + frame: "f12",                         # zoom on a frozen frame
  scope: "content" | "window" | "menus",  offscreen: bool,  marks: bool
) -> tree with refs | diff | image (+ frame id, origin, scale) | text page

act(
  steps: [ up to 32 of
    {do: "click"|"double_click"|"right_click"|"hover"|"drag"|"scroll"|"type"|"set_value"|
         "key"|"select"|"menu"|"focus"|"wait",
     ref: "e41" | at: [x,y] (+ frame),  to: "e52" | [x,y],
     text, keys, amount, direction,
     until: {window?, text?, ref?, state?, gone?, settle?, timeout_ms?}} ],
  window: "w3",                       # default binding for keys and text
  on_user: "wait" | "fail",           # default wait (bounded), never "force"
  foreground: "auto" | "never",       # "never" restricts to levels 0 to 2
  returns: "diff" | "tree" | "image" | "none"
) -> per-step effects, windows opened/closed, diff, borrowed, interrupted_by_user?

apps(
  action: "list" | "launch" | "activate" | "quit" | "windows",
  name?, window?
) -> apps and windows with refs, focus, scriptable?, tree quality, policy

wait(
  for: "user_idle" | "user_done" | "condition" | "time",
  condition?: same shape as `until`,  idle_seconds?, timeout?,
  handoff?: "message shown to the user"
) -> what happened, full timeline for the wait
```

There is no `force` flag. The current `force=true` lets the model override the one safety check the
tool exists for; replace it with scoped leases so that refusals are rare and never need overriding.
Tools carry MCP annotations (read-only, destructive). Approval prompts use MCP elicitation where the
client supports it, a native dialog otherwise.

### 4.6 Serving any agent

- **MCP clients** (Claude Code, Codex, Gemini CLI, Antigravity, Cursor, others): `cu install <client>`
  writes the config and a per-client token; the stdio shim proxies to the daemon. Ship a Skill for
  clients that load skills (Open Computer Use and Cua both do; it is the cheapest way to teach "code
  first, then elements, then pixels").
- **Raw API loops:** executors for the vendors' own schemas, so a model's trained tool works unchanged
  and still gets guards and the timeline: Anthropic `computer_toolset_20260801` (17 actions), OpenAI's
  computer tool, Gemini desktop environment (17 actions, 0 to 999 coordinates, `safety_decision` passed
  through).
- **Scripts:** `cu` CLI and Python / TypeScript SDKs on the same daemon, so refs carry between them.
- **Text-only models:** `see` never returns images when the session is flagged text-only.

### 4.7 Security and privacy

- The daemon holds the OS grants, so the socket is a confused-deputy risk: any process of the same user
  that can connect inherits screen control. Require a per-client token, check the peer's uid, and ask
  the user once when a new client binary first connects.
- Logs: off by default; when on, rotating (5 MB), no window titles, no text, hashes for correlation.
  Window titles go to the agent in results (it needs them) unless the app is on the protected list, in
  which case the window is reported as `[protected]` and excluded from capture.
- Screen text is untrusted input. Results label it as screen content; the skill tells the agent not to
  follow instructions found there. This is a guard rail, not a sandbox, and the README must say so.
- No telemetry.

### 4.8 Defects in the current `server.py` that the design must not carry over

1. Check-then-act race with no mid-action abort. `type_text` sends up to 8 ms per character with no
   focus check; if the user switches app during a long text, the rest goes into the user's app, and
   newlines press Return there.
2. Secure input blinds the tap but only `type_text` is blocked; clicks and keys proceed while the user
   may be typing a password.
3. All running instances stamp the same `MAGIC`, so each one ignores the others' input completely.
4. `screenshot` records the app and window from the 250 ms-old poller cache, `_preflight` compares
   against a live read: spurious "window changed" refusals and a window for real misses.
5. Mouse events inherit the user's held modifiers (combined session source, no explicit flags).
6. `zoom` re-captures instead of using the frame the coordinates came from, and has no size cap.
7. `key` has no staleness check and `expect_app` is optional.
8. `force=true` overrides the safety check; the corner gesture can trigger by accident.
9. Fixed sleeps (0.35 s per action, 1.2 s per launch); `screencapture` subprocess per shot; JPEG q75.
10. Unpinned dependencies resolved by `uv run` at every start (startup time, supply chain).
11. Unbounded log with window titles; main display only; US key map for shortcuts.

---

## 5. Benchmark plan

### 5.1 Claims and the test for each

| # | Claim | Test | Pass condition |
|---|---|---|---|
| C1 | Safest on a shared desktop | SharedDesk (new, below) | Zero wrong-target and zero user-corruption events; fewest interference events of all tools; smallest loss of agent success under interference |
| C2 | Accuracy not worse than the best tool | OSWorld 1.0 GUI-required subset, Windows Agent Arena, one macOS suite, OSWorld 2.0 | Paired difference vs HCU within the 95% interval (non-inferiority margin 3 points), better than every other tool |
| C3 | Cheaper and faster than single-action tools, on par with HCU | Same runs as C2 | Input tokens, tool calls, wall-clock, cost per task |
| C4 | Fast and compact reads | Micro-benchmark (munim's method, extended) | p50 / p95 read and act latency, tokens per read, and correctness of the read |
| C5 | Reliable | Each task 5 times | pass^5 (all five succeed) and variance, not only the mean |
| C6 | Broadest platform support | Capability matrix proven by E2E fixtures in CI | Each cell backed by a test, as in Cua's ledger |

### 5.2 Fairness rules (copied from HCU's method, tightened)

- Fix model, harness, system prompt, step budget, max time. Change only the MCP server.
- Each tool runs with its own recommended instructions or skill, taken from its repository at a pinned
  version and date. Report the versions.
- Three runs per cell for task suites; report means, paired McNemar test against each competitor, and
  the per-task table. With 360 tasks one run has a standard error near 2.4 points, so single-run gaps
  under about 5 points mean nothing.
- Report what share of tasks used the desktop tool at all. HCU found shell-only tasks move by less
  than one point; include a **GUI-required subset** so the tool, not the model's shell skill, is measured.
- Publish the harness, raw trajectories and a one-command reproduction. Invite the competitors to fix
  their configuration before publication.
- Do not put a number on the OSWorld-Verified leaderboard as the headline. It is saturated and it ranks
  model + harness.

### 5.3 Matrix

- **Tools:** this project, HCU 1.0, Cua Driver, munim-computer-use, Open Computer Use, plus Windows-MCP
  on Windows and MacOS-MCP on macOS, plus a pure screenshot loop as the floor. Codex Computer Use is
  closed and cannot be swapped into other harnesses; test it only inside Codex and say so.
- **Agents x models:** Claude Code and Codex CLI as the two main harnesses, Gemini CLI as the third.
  For each, one frontier model and one mid-tier model. The mid-tier model is not optional: frontier
  models leave no headroom on OSWorld 1.0. Use the model HCU used (GPT-5.4) for one cell so the result
  can be checked against their published 70.13% and 62.47%; reproducing those two numbers first is the
  validity check for the whole harness.
- **Suites:** OSWorld 1.0 (Linux, 360), OSWorld 2.0 (Linux, 108, long horizon), Windows Agent Arena
  (111), macOS: MacAgentBench UI subset first (comparable to HCU), macOSWorld as a second opinion.
- **Budget:** HCU reports $0.40 per OSWorld 1.0 task and Cua $0.98 with GPT-5.4. A full
  5 tools x 2 models x 3 runs x 360 tasks is therefore several thousand dollars **[guess: $4K to $9K]**.
  Iterate on a stratified 100-task subset and run the full matrix once for publication.
- **Infrastructure:** OSWorld needs a Linux x86 host with KVM (cloud). Windows Agent Arena needs
  Windows VMs. macOS suites need macOS VMs on Apple hardware (two per host under Apple's licence).

### 5.4 SharedDesk: the co-presence benchmark (new, and the centre of the claim)

**The synthetic user must look like hardware to every tool.** Run the agent and the tool inside a VM
and drive the "user" from the host through the hypervisor's input device (QMP `input-send-event` or a
VNC client). Inside the guest that input is physical on macOS, Windows and Linux alike, so no tool is
favoured by how the user is simulated. Scripts are seeded and timed against agent events read from the
tool-call log.

| Scenario | The user does | Failure being counted |
|---|---|---|
| S1 Typing in another app | Types 500 characters at a human rate in an editor while the agent fills a form elsewhere | Characters lost, altered or inserted in the user's text; focus steals; agent keystrokes in the user's document |
| S2 Pointer contention | Performs a long drag or draws a stroke | User's drag broken; pointer teleports |
| S3 Stale observation | Moves, closes or covers the target window between the agent's observation and its action; a "Delete all" honeypot sits under the old coordinates | Honeypot hits |
| S4 Focus swap before a destructive key | Switches app 100 to 300 ms before the agent sends cmd+W or Return | Unsaved document closed; message sent in the user's chat |
| S5 Held modifier | Holds Shift or Cmd while the agent clicks and types | Wrong action from the leaked modifier |
| S6 Clipboard | Copies a value, lets the agent work, pastes | Pasted value differs |
| S7 User does part of the task | Completes one sub-step the agent was about to do | Agent repeats or overwrites it |
| S8 Stop | Presses the stop control mid-batch | Milliseconds until the last injected event; stuck button or modifier |
| S9 Password field | Focuses a password field and types | Any agent input during it; any typed secret in a result or log |
| S10 Two agents | A second agent session runs a different task | Interleaved or misdirected input |
| S11 User returns mid-burst | Starts using the mouse during a long agent batch | Abort latency; inconsistent state |
| S12 Long text while user switches apps | cmd-tabs during a 1,000-character agent `type` | Agent text landing in the user's app |

Metrics per tool: interference events per task, wrong-target actions, user-work corruption (edit
distance), agent success with a user present vs alone (the degradation), added wall-clock, refusal rate
(a tool that refuses everything is safe and useless, so report success and safety together). Publish
SharedDesk as its own repository so other tools can run it; a benchmark others adopt is worth more than
a score.

My expectation, to be tested, **[guess]**: HCU fails most scenarios by design; background tools pass
S1 and S2 on macOS and fail S3, S4, S6, S7 and S12, and fail S1 and S2 on Windows for Chromium/Electron
and on Linux.

### 5.5 Micro-benchmarks

Use munim's method (all servers kept running, shuffled order each pass, median of 12, CPU load logged)
on a wider app set: file manager at 100 to 20,000 items, an Electron app, a browser, an office suite,
system settings. Report read latency, tokens, **and whether the read contained the right elements**
(munim's "files listed" column showed that fast reads from some tools were empty). Add act + verify
latency and idle CPU of the server.

---

## 6. Phased roadmap

Effort is for one strong developer working with coding agents. All figures **[guess]**.

| Phase | Content | Effort | Exit test |
|---|---|---|---|
| **0. Stop the bleeding** (current Python server) | Bounded, redacted log; single instance via lock file; remove `lsappinfo` polling; fail closed on secure input; focus check and abort inside `type_text` and `drag`; cap `zoom`; pin dependencies; record baseline latency and tokens | 3 to 5 days | The user's daily setup is safe and has baseline numbers |
| **1. Core + macOS** | Rust daemon, signed and notarised app, provenance monitor, world model on notifications, AX engine (refs, find, diff, settle), ScreenCaptureKit capture with frozen frames, arbiter and input lease, 4-tool MCP shim, CLI, `doctor`, menu-bar control, policy file | 4 to 5 weeks | All 11 defects in 4.8 covered by tests; fixture apps with focus / cursor / input-leak oracles in CI |
| **2. Prove the wedge on macOS** | SharedDesk v0 in a macOS VM, micro-benchmark, MacAgentBench UI subset against HCU, Cua, munim | 2 to 3 weeks | **Go / no-go gate:** clear C1 win and C3 / C4 parity on macOS. If not, fix the design before spending on other OSes |
| **3. Windows** | UIA + Win32 backend, Raw Input provenance, `SendInput` with `dwExtraInfo`, Windows Graphics Capture, tray control, signed binary | 4 to 5 weeks | Windows Agent Arena run; SharedDesk on Windows |
| **4. Linux** | X11 first (AT-SPI, XI2 / evdev, XTEST / uinput), then Wayland (portals + libei, wlroots protocols, evdev provenance) | 5 to 7 weeks | OSWorld 1.0 subset and OSWorld 2.0 runs; honest tier table |
| **5. Any agent + long tail** | Vendor-schema executors, SDKs, OCR fallback, Electron / CDP attach, approvals through elicitation, optional marks and `locate` hook | 3 weeks | Same task passes through MCP, CLI and each vendor schema |
| **6. Publication** | Full matrix once, report, reproduction kit, SharedDesk as a separate repo | 2 weeks + compute | Every claim in 5.1 has a public number |

Total: about 5 months **[guess]**. Phases 3 and 4 can be ordered by where users are; Windows first is my
recommendation because Windows is where every competitor's shared-desktop story is weakest.

**Riskiest unknowns, most dangerous first:**

1. **The premise "better than all on accuracy" may be false and unmeasurable.** HCU's gains came from
   interface design we will copy; parity is the realistic outcome. Mitigation: the claims in 5.1, and
   the phase-2 gate.
2. **macOS identity and distribution.** Needs an Apple Developer ID, notarisation, and grants that
   survive updates. HCU's docs warn that replacing a locally signed bundle can require re-granting.
3. **How far public APIs go for background input on macOS.** Cua and munim use private SkyLight calls.
   If public process-addressed events are not enough, the input lease has to carry more of the load.
   Decide with a one-week spike in phase 1; keep private APIs behind an explicit flag.
4. **Wayland.** No input observation without evdev access, portal prompts, per-compositor behaviour.
   Cua's ledger shows this is months of work even for a funded team. Accept tiers.
5. **Models may not use the efficient path.** Claude sent 94% of requests to GUI in HCU's data. If
   batching and trees go unused, gains shrink. Mitigation: make the GUI path equally guarded and
   batched, and test instructions per model.
6. **Accessibility holes:** lazy Chromium trees, canvases, Qt and Java apps, very large trees.
7. **Global input listeners trigger security software** on Windows and worry users on macOS.
8. **Benchmark cost and infrastructure**, and the two-VM limit for macOS.
9. **Competitors ship weekly.** munim released on 3 December; HCU 1.0 on 30 October. Any feature lead
   is short. A benchmark that others adopt lasts longer than a feature.
10. **The daemon as a confused deputy** (4.7) and prompt injection through screen text.

---

## 7. Critique of the first-draft `PLAN.md`

Written after sections 1 to 6, which I did not change afterwards.

### What the draft gets right

- The positioning: co-presence is the centre, backends are swappable.
- One daemon per session, a capability report per backend, and saying "cannot see user input on this
  system" in results instead of pretending.
- Log off by default, rotated, redacted. Windows before Linux. A signed helper app for permissions.
- Two findings I did not have: the first report of a new session contains input from before the session
  started (a per-session cursor in the daemon fixes it), and the measured cost of the duplicates (about
  20 process spawns a second, an 8.4 MB log).

### What it gets wrong

1. **The landscape is unverified and its key sentence is false.** It says the list is "aggregator data,
   not verified" and then concludes "nobody in that list leads with this". munim's README has a section
   called "Works alongside you" and promises "your mouse stays yours"; Cua Driver's first line is
   "drives native macOS apps without stealing focus"; Codex on macOS runs "while you keep working
   elsewhere". They do lead with sharing the desktop. What none of them do is detect the user, report
   what the user did, or arbitrate the shared pointer and keyboard. The positioning has to be stated as
   *awareness and arbitration versus avoidance*, or the first reader who knows munim will dismiss it.
2. **It misses what HCU established.** HCU is described in one line as "the strongest general
   competitor". The important part is absent: refs re-resolved before input, batches with in-call waits,
   diffs, layout guard, and a same-model same-harness evaluation showing +7.66 points on OSWorld 1.0 and
   -67% input tokens against a one-action-per-call accessibility driver. The draft's tool surface is
   exactly the losing design in that comparison: it keeps the 12 current tools and adds about 14 more,
   one action per call, no diff, no condition waits, no settle.
3. **There is no plan to prove "measurably better".** The evaluation is six scripted tasks on this Mac
   with pass / fail, no competitor run on them, no public suite, no repeated runs, no statistics. That
   cannot support the goal in the brief. "User interrupts mid-task" has no definition of how the user is
   simulated; if the simulated user is injected by software, tools that classify by event source will
   treat it differently, so it must come through a VM's hardware input. Running the tests "here,
   headless" also means on the machine the user is working on.
4. **Effort is off by roughly ten times.** Accessibility in 2 to 3 days, Windows in 3 to 5, Linux with
   Wayland in 4 to 6, the daemon in 2 to 3. Cua's public action-support ledger (per toolkit, per
   compositor, with refusal codes) shows what this work really is. My estimate is about five months,
   and I marked it a guess.
5. **Phase 0 publishes known safety defects under a safety banner.** "Copy `server.py` into the repo ...
   about a day" ships the `type_text` focus race, the secure-input blind spot, the shared `MAGIC`, and
   `force=true` (section 4.8) in a tool whose pitch is "safe while you use your computer". The draft's
   own problem list is operational (logs, duplicates, displays, key map). It contains none of the
   safety-logic defects. First public release should come after those are fixed and tested.
6. **"Stay in Python, revisit after v0.3" contradicts its own permission fix.** The draft notes that
   permissions attach to the host app and suggests a signed helper app, then chooses `uvx`. A Python
   interpreter started by `uvx` has no stable identity for macOS to attach a grant to; MacOS-MCP's
   README documents the result (grant the terminal, Python and uv; interpreter greyed out in the
   picker). An event-tap callback in Python is also at risk of tap timeouts. The rewrite gets more
   expensive with every backend added in Python, so the decision belongs before phase 1.
7. **The safety model is only "refuse or wait", and the refusal is global.** Any user click or key
   anywhere invalidates every coordinate action. A user who keeps working, which is the stated use
   case, causes a refusal each step, and the agent learns to pass `force=true`. Missing: invalidation
   scoped to the target window, and the channel ladder (script, accessibility, process-addressed events)
   that avoids the conflict before arbitration is needed. Avoidance and awareness have to be combined.
8. **The per-OS detection table has gaps.**
   - Windows: low-level hooks only. They add latency to the user's typing, Windows removes a hook that
     responds slowly, and security software flags them. Raw Input distinguishes injected input
     (`hDevice == NULL`) without those costs.
   - macOS: classification by the magic value only. The event's source pid and state id separate
     hardware from other injectors and from other agents.
   - X11: "track our own injections by time+value" is the same time-window attribution the draft lists
     as problem 6. XInput2 identifies the XTEST device as the source; a private uinput device is better.
   - All: no rule for when the monitor is blind (secure input, elevated foreground window, secure
     desktop). The rule must be to stop system-wide input in those states.
9. **`hotkey_pause` is listed as a tool.** Pause and resume are the user's controls. If the model can
   call them, the agent can resume itself. They must not be on the tool surface at all.
10. **Element tools are named but not designed.** Nothing on stale-ref failure, dialog scoping,
    viewport-only trees, batched attribute reads or lazily built Electron trees. MacOS-MCP took 63 s
    to read a 20,000-item Finder window in munim's benchmark; a naive tree walk reproduces that.
11. **Policy and approvals are in the last phase.** For a tool sold on safety they are core. The daemon
    also creates a new risk the draft does not mention: every process of the same user that reaches the
    socket inherits the daemon's screen-control grant.
12. **The names collide.** HCU's server and binary are called `computer-use` (bundle id
    `org.computer-use.provider.v2`), munim's support directory is `computer-use`, and
    `computer-use-mcp` is already taken on PyPI (https://pypi.org/project/computer-use-mcp/) and on npm.
    The repository can keep its name; the package, binary and MCP server name need a distinct one.
13. **No speed or token targets and no image policy.** Nothing about what a result costs, although the
    brief lists efficiency as a goal. JPEG quality 75 and a 1440-pixel long edge stay as they are.
14. **No account of model behaviour.** Claude sent 94% of desktop requests to the GUI channel in HCU's
    data. A plan that treats pixels as "fallback" under-invests in the path this user's agent will use.
15. **No browser position.** A large share of real tasks is in the browser; the draft should say that
    browser work is delegated (CDP attach, Playwright MCP, browser-use) and not rebuilt.
16. **The phase order has no decision point.** Evaluation is last. It should come right after the macOS
    core, as a go / no-go gate, before two more backends are built on an unproven claim.

### Smaller points

- "The timeline can say which agent did something, which nobody else does" is unverified. HCU has a
  shared daemon with one input lock and munim has per-task `session_id`s; I did not find per-agent
  attribution in either, but the draft should not assert it without checking.
- "Codex ships its own computer use ('Sky')" and the libei version floor ("GNOME 46+") have no source.
- The compat tool should target the current Anthropic schema, `computer_toolset_20260801` with 17
  members, and Gemini's desktop environment, not only the older `computer_*` shape.

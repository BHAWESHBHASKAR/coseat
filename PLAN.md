# computer-use: merged plan (v2)

Status (2026-12-08): Phase 0 done; Phase 1–4 partly built in Python (see table). Nothing pushed yet.

| Phase | Done | Not done |
|---|---|---|
| 0 | All §6 bugs fixed, baselines recorded | — |
| 1 | Backend contract, OS-agnostic core, macOS AX `see`/`act` with refs, diffs, `until`, settle, pointer hand-back, password-field masking, `status` | Rust daemon, signing, ScreenCaptureKit, menu-bar app, policy file, CLI/`doctor` |
| 2 | SharedDesk v0 (12 scenarios, fake backend), 4 bugs it found fixed | VM runs, head-to-head vs HCU / Cua / munim |
| 3 | Windows backend (SendInput tags, LL hooks + Raw Input, secure desktop/UIPI) with unit tests, CI job | Real-hardware run, UIA tree, browser password fields |
| 4 | Linux X11 backend, 28/28 in Xvfb Docker incl. end-to-end through the tool layer | Wayland, AT-SPI tree, OSWorld |
| 5–6 | — | all |
Repo: https://github.com/BHAWESHBHASKAR/computer-use (public, empty)
Source today: `~/.claude/mcp/mac-computer/server.py` (538 lines, Python, macOS only)

This plan merges three independent plans written from the same brief ([planning/BRIEF.md](planning/BRIEF.md)):

| Planner | File |
|---|---|
| Codex, `gpt-6.2-sol` (high effort, web search) | [planning/plan-codex-sol.md](planning/plan-codex-sol.md) |
| Antigravity, `gemini-4-neon-high` | [planning/plan-agy-neon.md](planning/plan-agy-neon.md) |
| Claude Fable (subagent, web research) | [planning/plan-fable.md](planning/plan-fable.md) |
| Measured baseline of the current server | [planning/baseline.md](planning/baseline.md) |
| First draft (superseded) | [planning/PLAN-v1-draft.md](planning/PLAN-v1-draft.md) |

Competitor numbers below come from the planners' research. Where two planners cite the same figure
from the same primary source, it is marked ✔✔. Everything else is single-source and should be
rechecked before any public claim.

---

## 1. What all three agree on (and where my first draft was wrong)

1. **The technique list is table stakes, not the product.** Accessibility + vision hybrid, element refs,
   batched actions, structural diffs, verify-after-action, settle waits, zoom and a shared daemon are
   already shipped, under permissive licences, by **Microsoft HCU 1.0 (MIT)**, **Cua Driver (MIT)** and
   **munim-computer-use (Apache-2.0)**. We must build them, but they can't be the pitch.
2. **"Nobody leads with co-presence" was false.** Cua, munim, @agent360/computer-mcp and Windows-MCP all
   market sharing the desktop. They do it by **avoidance**: background input that doesn't move your
   cursor. **None of them model the human:** none reports what you did, refuses a stale plan, binds keys
   to the right window, or protects your clipboard. HCU explicitly targets "a desktop the agent has to
   itself". The wedge is **awareness + arbitration on top of background-first delivery**.
3. **A tool doesn't own an OSWorld score; model + harness do.** The fair test (HCU's own method) fixes
   model, harness, tasks and step budget, then swaps only the tool. Realistic outcome: **parity with HCU
   on accuracy and cost, a clear win on co-presence**. Claims must be a scorecard of falsifiable numbers.
4. **One signed native daemon per login session** owns permissions, input monitoring, capture and
   arbitration. Thin MCP/CLI/SDK shims connect to it. That fixes the 5 duplicate instances and the
   macOS "grant permission to every agent app" problem. Staying on `uvx` Python doesn't fix permissions.
5. **The current server must not be published under a safety banner as-is** (bugs in §6).
6. **My estimates were ~10x too low.** A realistic total is **~5 months** for one strong developer working
   with coding agents (Fable), or 18–24 weeks for two engineers (Neon).

---

## 2. Who we're up against

| Tool | Approach | Best published result | Where it's weak (our opening) |
|---|---|---|---|
| **Microsoft HCU 1.0** | Code + AX/UIA/AT-SPI + pixels, 2 MCP tools, batching up to 64, diffs | OSWorld 2.0 **72.37%** partial (GPT-6 Astra) ✔✔; WAA 111 tasks **80.86%** ✔✔; MacAgentBench **25/28** ✔✔; −67% input tokens, −41% time vs pixel baseline | Assumes a dedicated desktop; no human model, no failsafe; no native Wayland |
| **Cua Driver** | AX-first + background delivery (private macOS SkyLight SPI), Rust, huge ecosystem | OSWorld 2.0 68.82%, WAA 71.89% in HCU's matched runs ✔✔; has a co-presence bench method | Private SPIs (fragile, dropped by Chromium/Electron); avoidance, no awareness |
| **munim-computer-use** | AX-first, Swift/Rust, background input, agent pointer, Chrome extension | Fastest warm reads: **0.10–0.23 s**, 1–2K tokens at 20k files | No end-to-end scores; private SPI; no arbitration |
| **@agent360/computer-mcp** | macOS AX + pixels | Best privacy: **redacts password fields in memory before the screenshot is encoded** | macOS only |
| **Windows-MCP / MacOS-MCP** | UIA / AX, Python | Popular, 0.2–0.5 s/action claim | No batching/diffs; slow dense reads |
| **Open Computer Use, Touchpoint** | AX(+CDP) MCP | none | Slow/heavy reads, alpha |
| **UI-TARS** | Pure vision model | OSWorld 42.5% (1.5), 47.5% (2) ✔✔ | Pixels only, takes over your mouse |
| **Codex / Claude / Gemini built-in** | Vendor-locked model + harness | Model-level OSWorld numbers | Locked to one vendor; no open co-presence protocol |
| **browser-use** | DOM + CDP, browser only | WebVoyager ~89% ✔✔ | Can't leave the browser |

Also add **Vercel agent-desktop** and **Agent S** to the comparison set (Codex).

---

## 3. Product definition

**One line:** the computer-use driver you can leave running while you keep working, and that proves it
with numbers.

**Headline metric (Codex):** *completed-and-undisturbed rate*. The task succeeded **and** the human's
focus, typing, pointer, clipboard and documents were untouched.

### Delivery levels (lowest that works wins; result says which was used)
| Level | Channel | Touches your pointer/focus? |
|---|---|---|
| 0 | App scripting / agent's own shell | No |
| 1 | Accessibility action (press, set value, select, menu) | No |
| 2 | Event addressed to one process/window (public APIs; private SPIs only behind an opt-in flag) | No |
| 3 | System-wide input under a short **input lease** | Briefly, then restored |

**Input lease (level 3):** wait for no held keys/buttons and user quiet → record pointer + focus → run the
burst with the monitor live → **any physical input aborts, releases held keys, returns
`interrupted_by_user` with what ran** → restore pointer/focus → report what was borrowed.

### Co-presence rules (the differentiator)
- **Observation leases scoped per window.** User activity in *another* window doesn't invalidate the
  agent's plan (today any click anywhere forces a re-screenshot, which wastes model turns).
- **Keys and text are bound to a window.** If focus moved, deliver to the right window via level 1/2, or fail.
- **Fail closed when blind.** Secure input, lock screen, UAC secure desktop, elevated window, missing
  permission, monitor dead: **no level-3 input at all**.
- **No `force` flag.** Scoped leases make refusals rare instead of overridable.
- **Only the human resumes.** The agent may pause itself, but resume is a hotkey or menu-bar/tray action.
- **Attribution without time windows.** A change in window W is attributed to whoever last targeted W;
  if both did, the timeline says `ambiguous`. Per-client cursors, so each agent gets its own "since last step".
- **Multi-agent:** one mutation lane per seat; leases bound to client + window + expiry; the timeline
  names which agent acted.
- **Privacy:** redact password/secure fields in memory before any image/OCR/tree leaves the daemon;
  nothing persisted by default (in-memory ring); no window titles, keystroke content or screenshots in logs.
- **Clipboard:** never paste to type; save/restore if written; record in the timeline.
- **Handoff:** `wait(handoff="Please enter your 2FA code")` shows a native prompt and resumes when done.

---

## 4. Accuracy and speed techniques (ranked)

**Accuracy** (all three agree on the top items):
1. **Verified actions.** Every result is `rejected` / `delivered` / `verified` / `outcome_unknown`;
   post-action AX diff + changed-region pixel diff; a `no_change` flag. Reconcile before retrying sends/deletes.
2. **Live re-resolution before dispatch.** Refs (`w3`, `e41`) are bound to an observation; on act, re-check
   role/name/bounds/occlusion/modal owner. Stale ref = typed error, never a guess.
3. **AX + pixels arbitration.** Compact tree first; native-res crop / OCR / numbered marks only for the
   ambiguous candidates. **Keep the pixel path first-class:** in HCU's data Claude Opus 5.5 sent **94%** of
   desktop requests to screenshots (GPT-5.4 sent 80% to AX).
4. **Event-driven settle waits** (`until: {window|text|ref|gone|settle}`) instead of fixed sleeps.
5. **Stateful dialogs, drags, text entry** (sheet/modal ownership, atomic drag with verify, layout-aware keys, IME).
6. **Checkpointed batches** (stop on unexpected modal/stale ref/user interrupt; return the verified prefix).
7. **Browser/Electron channel** via signed extension + native messaging (not a debug port). Phase 5.

**Speed/tokens.** The unit is the **model turn (~7 s)**, not the click (0.04–0.4 s):
| Lever | Expected effect | Source |
|---|---|---|
| Batch up to 32 steps with in-call waits | −39% steps, −41% time | HCU |
| Diffs instead of full observations | −67% input tokens | HCU |
| Text tree before screenshot | ~1–3K tokens vs ~1.4–1.7K per full image, and actionable | munim, Anthropic token formula |
| Changed-region / window-scoped images | 165–726 tokens vs ~1,555 now | formula |
| In-process capture (ScreenCaptureKit / WGC / PipeWire) | **159 ms → ~16 ms** measured here | [baseline](planning/baseline.md) |
| Event-driven state (no polling) | ~20 subprocess spawns/s → 0 | baseline |
| Small tool surface (4–5 tools, <1.5K schema tokens) | Paid on every request | HCU (2 tools) vs munim (41) |
| Scoped invalidation (above) | Fewer wasted turns while you work | unique to us |
| PNG for crops, logical 1x resolution, ≤1366 px long edge | Tokens depend on size, not quality | Fable |

---

## 5. Architecture

```
  Claude Code / Codex / Antigravity / Gemini CLI / Cursor / raw API loops / CLI
        │ MCP stdio shim  │ CLI  │ SDK (Anthropic / OpenAI / Gemini schema adapters)
        └──────── local socket 0600 / named pipe, per-client identity ────────┘
                                   │
        ┌───────────── daemon (one per login session, signed) ─────────────┐
        │ arbiter + leases │ provenance monitor │ world model (events)     │
        │ timeline/attrib  │ policy + redaction │ verify/settle engine     │
        │ backends: macos (AX, SCK, CGEvent) │ windows (UIA, WGC, SendInput)│
        │           linux-x11 (AT-SPI, XI2, XTEST/uinput) │ wayland (portals,│
        │           libei, AT-SPI, evdev) │ fake (tests)                    │
        └─ menu-bar / tray: acting · waiting for you · paused · STOP ───────┘
```

**Language:** Rust core daemon (Fable, Neon) with native helpers where needed (Swift on macOS, C#/Win32
on Windows), as Codex suggests. Keep the Python server as a compatibility shim and prototype in Phase 0.

### User-vs-agent input per OS (corrected)
| OS | Observe the human | Mark our input | Blind spots → rule |
|---|---|---|---|
| macOS | Listen-only `CGEventTap`; classify by **source pid + state id**, not only the magic stamp | Per-daemon nonce in `kCGEventSourceUserData` + private event source with explicit modifier flags | Secure input, lock → no level 3 |
| Windows | **Raw Input** (`RIDEV_INPUTSINK`, `hDevice==NULL` = injected); LL hooks optional (they slow your typing and get removed) | `SendInput` with `dwExtraInfo` nonce; UIA patterns generate no input | UIPI/elevated, UAC secure desktop → refuse |
| Linux X11 | XInput2 raw events; XTEST arrives from the "Virtual core XTEST" device → separable by `sourceid` | Own named uinput device (perfect) or XTEST under lock | Fine |
| Wayland | **No global observation by design.** Only evdev (needs `input` group/udev rule) | RemoteDesktop portal + libei (GNOME 46+, KDE 6); wlr virtual-pointer (Sway/Hyprland) | No evdev → `user_tracking: unavailable`, levels 0–1 only unless the user opts in |

Published support tiers: macOS 1, Windows 1, X11 2, Wayland GNOME/KDE/Sway 2, other compositors 3.

### MCP tool surface (5 tools)
Fable's 4-tool design plus a status tool from Codex. Every result starts with a one-line JSON status
(`ok`, `code`, `channel`, `completed/requested`), then effects/diff/image, then **Since last step**.

- `see(target, mode=auto|tree|diff|image|text, find?, region+frame?, marks?)`: observation with refs and frame id
- `act(steps[≤32], window?, on_user=wait|fail, foreground=auto|never, returns=diff|tree|image|none)`: batched, verified, interruptible
- `apps(action=list|launch|activate|quit|windows, name?, window?)`: launch also goes through the arbiter
- `wait(for=user_idle|user_done|condition|time, condition?, handoff?)`
- `status()`: capabilities, permission/monitor health, pause state, leases, this client's timeline

Compat profiles: the old 12 tool names (through the same guards), an Anthropic `computer_*` tool, an
OpenAI CUA schema, and a CLI (`cu see --json`, `cu act ...`). MCP annotations mark destructive tools;
approvals use MCP elicitation where the client supports it.

---

## 6. Bugs in today's server (Phase 0 fixes; combined from all three reviews)

| # | Bug | Found by |
|---|---|---|
| 1 | 5 instances running (oldest 3+ days); each polls `lsappinfo` 4×/s, ~20 spawns/s total | me (measured) |
| 2 | All instances share one `MAGIC`, so **each one ignores the others' input** | Fable |
| 3 | `_preflight` keeps going when the event tap failed (`tap_ok` False) | Codex |
| 4 | `type_text` has no mid-typing focus check: switch apps and the rest (and Return) lands in your app | Fable, Codex |
| 5 | Secure input blinds the tap but only `type_text` is blocked; clicks and keys still run | Fable |
| 6 | `open_app` skips the shared preflight; `key` has no staleness check | Codex, Fable |
| 7 | `force=true` overrides the one safety check; `expect_app` is optional, substring match | Codex, Fable |
| 8 | Mouse events use the combined session source, so a Shift you hold turns clicks into shift-clicks | Fable |
| 9 | `screenshot` stores app/window from the 250 ms-old cache while preflight reads live: false refusals/misses | Fable |
| 10 | `zoom` re-captures instead of using the frame the coordinates came from; no size cap | Fable |
| 11 | `_notify` builds AppleScript by string interpolation (escaping) | Neon |
| 12 | Log unbounded (8.4 MB), records all window titles | me (measured) |
| 13 | First report of a new session shows stale clicks; main display only; US key map | me |
| 14 | Fixed sleeps (350 ms/action, 1.2 s/launch); `screencapture` subprocess (159 ms vs 16 ms); JPEG for crops | me, Codex, Fable |
| 15 | Unpinned deps resolved by `uv run` at every start | Fable |
| 16 | Corner failsafe collides with macOS Hot Corners / Apple menu | Fable |

---

## 7. Proving "better than all of them"

**Claims we will test (and only publish if they hold):**
- **C1 Co-presence:** higher completed-and-undisturbed rate than every peer; zero critical interference
  in 3,000 automated contention trials per configuration; stop-to-last-event p99 < 150 ms.
- **C2 Accuracy:** within noise of HCU or better on matched model (GUI-only and hybrid tracks).
- **C3 Efficiency:** ≥25% fewer input tokens and ≥20% less wall time than the best eligible peer on shared tasks.
- **C4 Reliability:** higher pass^5 (all 5 seeds succeed) on the hard-task suite.
- **C5 Coverage:** operation-level support matrix incl. Wayland; honest tiers.

**Suites:**
- **SharedDesk** (new, published as its own repo so others can run it): 12 scenarios, human simulated
  **through the VM's hardware input** so every tool sees it as physical. Covers: typing in another app,
  pointer contention, stale observation with a "Delete all" honeypot, focus swap before cmd+W, held
  modifiers, clipboard, user does part of the task, stop mid-batch, password field, two agents, user
  returns mid-burst, long text while you switch apps.
- **Hard-task suite:** 48 workflows (multi-app, dense UI, dialog interruption, drag-drop, long-horizon
  recovery, display/locale/IME), each quiet, with background activity, and with contention.
- **Public:** OSWorld-Verified + OSWorld 2.x (Linux), Windows Agent Arena (HCU's 111 + full), MacAgentBench
  subset, ScreenSpot-Pro (grounding), WebArena/WebVoyager slice for the browser channel.
- **Micro:** munim's read-latency method on a wider app set, scored on **whether the read contained the
  right elements**, plus act+verify latency and idle CPU.

**Fairness:** same model snapshot, effort, prompt, harness, step/time budget and display; randomized arm
order; 5 seeds; paired confidence intervals; publish traces and manifests. Matched-driver arms (ours,
old server, HCU, Cua, munim, Windows-MCP...) plus native-product arms (Codex, Claude, Gemini, UI-TARS,
browser-use) reported as system comparisons.

**Agents × models:** raw API harness with GPT-6 Astra, Claude Sonnet/Opus 5.5, Gemini 4; client checks
for Codex×GPT-6.2-Sol, Claude Code×Claude, Antigravity×Gemini 4 Neon, Gemini CLI, Cursor. All three CLIs
are installed here, so client smoke tests can run on this Mac.

---

## 8. Roadmap

| Phase | Scope | Effort (1 dev + agents) | Exit gate |
|---|---|---|---|
| **0. Make today's tool safe** | Fix §6 bugs in Python: single instance (lock file), per-instance nonce, fail closed on blind monitor and secure input, focus-checked `type_text`/`drag`, no `force`, private event source, bounded redacted log, pinned deps, in-process capture. Record baselines. | 3–5 days | Your daily setup is safe; baseline numbers recorded |
| **1. Core + macOS** | Rust daemon, signed/notarized app, provenance monitor, event-driven world model, AX engine (refs/find/diff/settle), ScreenCaptureKit, arbiter + input lease, 5-tool shim, CLI, `doctor`, menu-bar control, redaction, policy file; spike: public-API background input vs SkyLight | 4–5 weeks | Every §6 bug has a regression test; fixture apps with focus/cursor/input-leak oracles in CI |
| **2. Prove the wedge on macOS** | SharedDesk v0 in a macOS VM, micro-benchmarks, MacAgentBench subset vs HCU / Cua / munim | 2–3 weeks | **Go/no-go:** clear C1 win and C2/C3 parity on macOS, or redesign before other OSes |
| **3. Windows** | UIA + Win32, Raw Input, SendInput nonce, WGC, tray, signed binary, UIPI/UAC refusals | 4–5 weeks | WAA run; SharedDesk on Windows |
| **4. Linux** | X11 first, then Wayland (portals + libei, wlr protocols, evdev) | 5–7 weeks | OSWorld runs; published tier table |
| **5. Any agent + long tail** | Vendor-schema adapters, SDKs, browser extension channel, OCR, approvals via elicitation | 3 weeks | Same task passes via MCP, CLI and each vendor schema |
| **6. Publish** | Full matrix, report, reproduction kit, SharedDesk repo | 2 weeks + compute | Every claim in §7 has a public number |

**Total ≈ 5 months.** Windows before Linux: it's where every competitor's shared-desktop story is weakest.

**Riskiest unknowns:** accuracy lead may not exist (plan for parity); macOS signing/notarization and
permission persistence; how far *public* macOS APIs go for background input; Wayland fragmentation;
models ignoring the efficient path; AX holes (Chromium, canvas, Qt/Java); input monitors flagged by
security software; benchmark compute cost; competitors shipping weekly (munim 3 Dec, HCU 30 Oct).

---

## 9. Where the planners disagreed (and my call)

| Question | Codex (Sol) | Neon | Fable | Call |
|---|---|---|---|---|
| When to go public | Signed macOS preview first | v0.1 in week 1 | After Phase 0 fixes; claim after the Phase 2 gate | Push Phase 0 code as an **"alpha, not yet safe"** preview; no safety claims until Phase 2 |
| Language | Python bridge → Rust broker + Swift/C# workers | Rust daemon | Rust daemon | Rust core, native helpers |
| Tool count | 7 | 9 | 4 | 5 |
| Browser channel | Later, scoped | First-class in Phase 2 | Phase 5 | Phase 5; the desktop core comes first |
| Windows input detection | dwExtraInfo + hooks + Raw Input | LL hooks | Raw Input first | Raw Input first |
| Accuracy target | Preregistered +5 pp | Beat HCU by 2 pp | Expect parity | Aim for parity, publish whatever we measure |
| Shell tool in MCP | n/a | Opt-in profile only | Level 0 channel | Opt-in only (agents already have shells) |

## 10. Decisions for you
1. **Name.** `computer-use` collides with HCU's binary, and `computer-use-mcp` is taken on PyPI and npm. Pick a new product name (repo can stay).
2. **Scope:** commit to the full ~5-month plan, or stop after Phase 0 + 1?
3. **Public timing:** push the Phase 0 alpha to the public repo, or keep it private until Phase 2?
4. **Apple Developer ID** (needed for a signed daemon) and **Windows/Linux test machines or VMs**.
5. **License:** Apache-2.0 recommended.

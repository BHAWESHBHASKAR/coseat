# Plan: Building the Best Open-Source Computer-Use Tool (`computer-use`)

> **Core Thesis & Strategic Disagreements with the Premise**
>
> Building on [server.py](~/.claude/mcp/mac-computer/server.py), the goal is to create an open-source computer-use platform (`github.com/BHAWESHBHASKAR/computer-use`) that measurably beats every existing tool across accuracy, speed, token efficiency, reliability, human co-presence safety, and cross-OS / cross-agent support.
>
> Based on verified 2025–2026 research and competitor analysis, **four key design choices diverge from conventional assumptions**:
> 1. **Co-presence alone is no longer an uncontested moat—*Tiered Non-Intrusive Execution + Arbitration* is.** Competitors (`trycua/cua`, `munim-computer-use`, `@agent360/computer-mcp`) already advertise background clicks and screenshot redaction. Waiting 1.5s–6.0s for the human to stop moving the mouse on every foreground click loses on speed *and* UX. Instead, **70–85% of actions should execute silently in the background via public semantic APIs** (AX/UIA/AT-SPI + Browser/Electron CDP) without touching the cursor or focus; only the remaining 15–30% (canvas, drag-drop, OS dialogs, custom widgets) acquire a **short foreground lease** protected by tagged event taps, staleness checks, and hardware failsafes.
> 2. **Do not build a primary macOS backend on private `SkyLight` SPIs.** Unlike `Cua Driver` and `munim-computer-use` (which invoke private `SLEventPostToPid`), private SPIs break across macOS updates, block notarization/distribution, and are still silently dropped by Chromium/Electron renderers. Use 100% public APIs (`AXUIElement`, `ScreenCaptureKit`, CDP/native-messaging browser bridge, and tagged `CGEvent` under foreground lease), keeping any private-SPI background coordinate click strictly opt-in behind an experimental flag with automatic verification and fallback.
> 3. **Do not ship a Python-only multi-process MCP server.** A single, local, code-signed OS daemon (Rust core + thin native OS shims for Swift/ObjC macOS, Win32/UIA Windows, X11/Wayland/AT-SPI Linux) with thin stateless MCP/CLI/SDK adapters solves macOS per-host TCC permission sprawl, eliminates the 5-instance polling storm found in [server.py](~/.claude/mcp/mac-computer/server.py#L145-L208), cuts capture latency ~10×, and enables multi-agent mutex arbitration.
> 4. **Keep shell/file execution out of the default MCP surface (make it an opt-in profile).** Microsoft HCU proves combining programmatic + semantic + visual channels dominates OSWorld, *but* Claude Code, Codex, Gemini CLI, and Cursor already have native sandboxed shell/file tools with user approval policies. Duplicating `bash` inside a computer-use MCP server creates a permission bypass and schema bloat. Provide an opt-in `--profile=standalone` (with shell/scripting) for raw API loops and benchmarks, while the default MCP profile focuses on Desktop (AX + CDP + Vision + Co-Presence).

---

## 1. Competitor Evaluation Table

All entries below were verified against primary GitHub repositories, official documentation, and published papers/benchmarks (distinguishing benchmarked numbers from vendor claims and unverified gaps).

| Tool / Framework | Architecture | OSes | Published Benchmarks | Speed / Efficiency Claims | What It Does Best | What It Does Worst | Primary Sources |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **Microsoft Hybrid Computer Use (HCU)** | **3-channel hybrid** (Programmatic Shell/Files + Semantic AX/UIA/AT-SPI with short refs `a1`/`w1`/`r1` + Visual GUI); MCP server | Linux, Windows, macOS | **OSWorld 1.0** (360 tasks, GPT-5.4): **70.13%** (+7.66 pp over pixel baseline); **OSWorld 2.0** (108 tasks): **72.37%** partial (GPT-6 Astra), **72.06%** partial / **35.19%** binary (Claude Opus 5); **WAA** (111 tasks): **80.86%** (+8.97 pp); **MacAgentBench** (28 tasks): **25/28 (89.3%)** | **30–59% lower cost** (59.1% on OSWorld 1.0, 50.6% on WAA) and **17% fewer steps** via compact AX trees, structural diffs, and up to **64 batched actions/call** | Highest proven cross-OS accuracy & token efficiency; live pre-action state validation + post-action AX diffs; unified 3-channel design | **Zero human co-presence safety** (no user-vs-agent tap, no failsafe, no background delivery, no capture-time password redaction); 1 MCP process = 1 session (cannot share across agents); volatile in-memory state; Windows `WM_CHAR` dropped by custom controls | [GitHub](https://github.com/microsoft/Hybrid-Computer-Use), [WindowsAgentArena](https://github.com/microsoft/WindowsAgentArena) |
| **trycua/cua (Cua Driver)** | **Hybrid AX-first + Visual fallback** with **background delivery** (AX + macOS `SkyLight` SPI + Win32 + X11/Wayland); Rust core + CLI + MCP + Python/TS SDKs | macOS, Windows, Linux | Evaluated via **Cua-Bench** (dynamic fixtures & RL tasks) and used as baseline in HCU paper (~62.47% OSWorld 1.0 / ~71.89% WAA with GPT-5.4 as CUA driver baseline) | Low-latency Rust driver; background execution avoids stealing focus | Best-in-class background delivery & action-to-`capture_id` binding; strong matrix fixture testing; huge ecosystem (Lume VMs, Cua-Bench) | Relies on private macOS **SkyLight** SPI (`SLEventPostToPid`)—fragile across OS updates and dropped by Chromium/Electron renderers; lacks tagged foreground co-presence arbitration when foreground fallback is needed; trails HCU by 7–9 pp on OSWorld/WAA without programmatic+batch AX diffs | [GitHub](https://github.com/trycua/cua), [cua.ai](https://cua.ai) |
| **Open Computer Use** (`QwenLM/open-computer-use` & `Clad3815/open-computer-use`) | **QwenLM**: Rust native `cua-driver` (AX/UIA/X11) + Playwright/Chrome extension + persistent Node JS REPL MCP. **Clad3815**: Docker Windows VM + OmniParser v2 + VLM | QwenLM: macOS, Windows, Linux. Clad3815: Dockerized Windows | Infrastructure/runtime layers (no standalone canonical OSWorld score published for the MCP server itself) | QwenLM: native Rust driver + JS REPL reduces round-trips on web/scriptable tasks | QwenLM cleanly unifies Rust desktop driver + Chrome extension native messaging + stateful JS REPL over MCP | **No human co-presence model** (no input tap/yield/failsafe/redaction); XWayland/X11-bound on Linux; Clad3815 requires heavy Docker VM + OmniParser GPU overhead | [QwenLM GitHub](https://github.com/QwenLM/open-computer-use), [Clad3815 GitHub](https://github.com/Clad3815/open-computer-use) |
| **CursorTouch (`Windows-MCP` & `MacOS-MCP`)** | **Accessibility-first** Python MCP servers (Windows UIA, macOS AX) with optional vision & browser DOM mode (`use_dom=True`) | Windows 10/11 (`Windows-MCP`), macOS (`MacOS-MCP`) — separate repos, no Linux | No canonical OSWorld/WAA leaderboard submission; widely adopted (>12k stars on `Windows-MCP`) | Claims **0.2–0.5s** per action (`Windows-MCP`); 0.7–1.7s in `Windows-Use` agent loop; works with text-only LLMs | Simple `uvx` setup; strong Windows UIA ergonomics & `use_dom` browser stripping; low barrier for non-vision models | Fragmented per-OS repos (no Linux); Python subprocess per client (no shared daemon); no action batching, no structural diffs, no high-res zoom grounding, **no human co-presence or redaction** | [Windows-MCP](https://github.com/CursorTouch/Windows-MCP), [MacOS-MCP](https://github.com/CursorTouch/MacOS-MCP) |
| **Touchpoint** (`Touchpoint-Labs/Touchpoint`) | **AX + Chrome DevTools Protocol (CDP)** unified Python library & MCP server ("Playwright for the OS"); optional vision mode | Linux (X11), macOS, Windows | No published OSWorld / WAA scores | Fast structured queries without screenshots when AX/CDP suffices | Cleanly merges native OS window controls with Chromium/Electron web DOM via CDP under one API | **Synchronous blocking CDP** causes deadlock risk (auto-dismisses JS `alert`/`confirm`/`prompt`!); no built-in URL navigation API; Linux input uses `xdotool` (broken on pure Wayland); CDP requires apps launched with debugging port; **no co-presence safety** | [GitHub](https://github.com/Touchpoint-Labs/Touchpoint) |
| **computer-mcp** (`@agent360/computer-mcp`) | **Accessibility-first + Visual** local MCP server with capture-time redaction & background window ops | macOS only | No published OSWorld / MacAgentBench scores | Fast AX `find`/`inspect`/`set_value` avoids screenshot loops | **Best capture-time privacy model**: queries `AXSecureTextField` & browser password rects and paints them solid black *in memory* before PNG encoding; `CMCP_MODE=readonly`; permission auditor | **macOS-only**; no cross-OS support; no tagged hardware input tap or failsafe corner/hotkey when foreground input occurs; no action batching or structural diffs; no published accuracy benchmarks | [computermcp.dev](https://computermcp.dev) |
| **munim-computer-use** (`munimtechnologies/munim-computer-use`) | **AX-first, pixels-second** MCP (`stdio`); native **Swift** (macOS AX + `SkyLight`), **Rust** (Win UIA + posted Win32 messages, Linux AT-SPI + X11 XTEST); optional Chrome extension | macOS, Windows, Linux (X11; partial Wayland) | No published OSWorld / WAA / MacAgentBench scores | Native Swift/Rust binaries; no vision model required for AX tasks; DPI-aware zoom metadata | Great UX polish: soft lavender "agent pointer" overlay, signed-in Chrome tab-group extension, background delivery without hijacking user cursor | Relies on private macOS **SkyLight** SPI; Linux Wayland lacks coordinate click support; single `stdio` server per client (no multi-agent lease daemon); no tagged foreground user-interrupt guard or capture-time password redaction | [GitHub](https://github.com/munimtechnologies/munim-computer-use), [munimtech.com](https://munimtech.com) |
| **UI-TARS / UI-TARS-desktop** (`bytedance/UI-TARS-desktop`) | **Pure-vision GUI VLM** (RL-trained end-to-end) + Electron desktop client; UI-TARS-2 adds hybrid GUI + terminal | macOS, Windows, Linux (via desktop app / remote) | **UI-TARS-1.5**: OSWorld **42.5%** (100-step; 7B open: 27.5%), WAA **42.1%**, AndroidWorld **64.2%**, ScreenSpot-Pro **61.6%**. **UI-TARS-2**: OSWorld **47.5%**, WAA **50.6%**, AndroidWorld **73.3%** | Single-model perception+action (no separate grounding call) | Strongest open-weights end-to-end GUI grounding/action model family; polished desktop UX; great **pluggable local grounder** | Trails frontier hybrid agents by 25–35 pp on OSWorld/WAA; pure-pixel paradigm is token-heavy and fragile on long-horizon tasks; hijacks foreground mouse/keyboard; no MCP co-presence daemon | [UI-TARS](https://github.com/bytedance/UI-TARS), [UI-TARS-desktop](https://github.com/bytedance/UI-TARS-desktop) |
| **OpenAI Codex Built-in Computer Use / CUA** | Proprietary CUA (`computer-use-preview` $\rightarrow$ native **GPT-5.4** computer use + Codex macOS desktop app); visual + code/worktree sandbox | macOS desktop app (Codex); cloud/API CUA for Linux/Web | **GPT-5.4** on **OSWorld-Verified**: **~75%–78.7%**; earlier `computer-use-preview`: ~38% OSWorld, ~87% WebVoyager | High inference/loop latency on pure screenshot loops; mitigated by GPT-5.4 Tool Search & Codex code execution | Tightly integrated coding + terminal + desktop loop; strong native visual grounding in GPT-5.4; Git worktree isolation | **Closed-source & OpenAI-locked**; macOS Codex desktop app cannot be used by Claude/Gemini/local models; pure-GUI loops remain slow/expensive vs AX+CDP; no open multi-agent co-presence protocol | [openai.com](https://openai.com) |
| **Anthropic Computer Use Tool** (`computer_20250124`, `computer_20251124`, `computer_toolset_20260801`) | **Pixels + `zoom` + Bash/Edit** API tool schema (reference impl uses X11/xdotool in Docker; Claude Desktop/Code native macOS MCP) | Model API (OS-agnostic schema; reference container Linux X11; Claude app macOS) | **Claude Opus 4.7/4.8**: **82.8%–83.5%** OSWorld-Verified; **Claude 5 family**: up to **~85.0%** OSWorld-Verified (max-effort adaptive thinking + zoom + bash) | High token/wall-clock cost at max effort (expanded to 128K output budget, multi-step visual loops) | Best native visual reasoning + `zoom` region inspection (fixing tiny-element clicks); clean minimal action schema | **Model-locked** API schema; **no AX tree or CDP channel** in the standard tool; reference Docker loop has zero co-presence or multi-monitor support; expensive per task without AX/diffing | [anthropic.com](https://www.anthropic.com) |
| **Gemini Computer Use** (`gemini-2.5-computer-use-preview`, Gemini 3/4 agents) | **Pixels-first** iterative loop (`click_at`, `scroll_document`, etc.) via Gemini API; Gemini 3+ pairs with code/browser harnesses | Web browser & mobile focus (2.5); broader OS via external harnesses (3+) | **Gemini 2.5 Computer Use**: **~88.9%** WebVoyager, **~69%** Online-Mind2Web; limited on full OSWorld out-of-the-box due to browser/mobile tuning | Low latency on browser loops relative to early competitors | Very strong web visual grounding and fast browser loop | **No native OS desktop driver/MCP**, no AX tree, weak out-of-the-box full-OS control without third-party scaffolding; closed model | [blog.google](https://blog.google) |
| **browser-use** | **Browser-only hybrid**: parallel DOM/AX extraction + screenshot + CDP/Playwright; v4/BrowserCode adds persistent Python/JS REPL | Cross-OS (Chromium / Playwright / Cloud browsers) | **WebVoyager**: **~89.1%–89.3%** SOTA | Parallel DOM+screenshot fetch; JS/CDP code blocks chain multiple actions per LLM turn | Unmatched reliability and speed on **pure web tasks** (handles dynamic popups, filters, shadow DOM, anti-bot stealth) | **Browser-only**—cannot touch Finder, Excel/LibreOffice, System Settings, native dialogs, or cross-app desktop workflows; no shared-desktop human co-presence arbitration | [GitHub](https://github.com/browser-use/browser-use) |

---

## 2. What Wins on Accuracy for Hard Tasks (Ranked by Expected Impact)

Hard tasks fail for four concrete reasons: **(a) mis-grounding tiny/dense targets** (ScreenSpot-Pro shows target controls average <0.1% of 4K screen area), **(b) acting on stale/unverified state** (popups, animations, window shifts, silent click drops), **(c) long-horizon step accumulation** (every unnecessary step compounds error probability $p^N$), and **(d) poor recovery when an action has no effect**.

Below are the concrete techniques ranked from highest to lowest expected accuracy gain on difficult multi-app tasks:

### Rank 1 (Highest Impact: +8 to +15 pp): Three-Channel Hybrid Execution (AX + Browser/Electron CDP + Visual GUI, Alongside Agent Shell)
* **Evidence:** Microsoft HCU adds **+7.66 pp** on OSWorld 1.0 and **+8.97 pp** on WAA over pure-GUI drivers using the exact same LLM backbone; CoAct-1 ([arXiv:2508.03923](https://arxiv.org/abs/2508.03923)) jumped to 60.8% while cutting steps from ~15 to 10.15 by pairing coding + GUI; `browser-use` hits ~89.1% on WebVoyager via DOM+CDP.
* **Concrete design:**
  * **Channel A — Native Accessibility (AX/UIA/AT-SPI):** Compact interactive tree with short session-scoped refs (`e1`, `e2`...) exposing role, name, value, enabled/focused/checked states, and bounding box. Supports semantic actions (`press`, `set_value`, `select`, `toggle`, `expand`, `scroll_into_view`) with zero coordinate error.
  * **Channel B — Browser & Electron CDP / Extension Bridge:** Browsers (Chrome, Edge, Arc, Brave, Zen/Firefox via WebExtension) and Electron apps (VS Code, Slack, Notion, Figma) account for a huge fraction of real desktop tasks yet expose sluggish or incomplete OS AX trees (macOS Electron requires `AXManualAccessibility=true`, which still misses virtualized web canvases). Attach via an optional **signed-in browser extension (Native Messaging)** or **async CDP** (never synchronous/blocking like Touchpoint, and never auto-dismissing JS dialogs—instead surfacing `alert`/`confirm`/`prompt` as structured state!).
  * **Channel C — Visual GUI Fallback:** Clean screenshots + pixel coordinates for canvases, PDFs, games, custom OpenGL/Metal/Qt widgets, and OS dialogs lacking AX coverage.
  * **Programmatic Channel Guidance:** Built-in MCP instructions explicitly steer agents to use their native shell/file tools for bulk file/data manipulation (and provide an opt-in `run_script` tool only in standalone/benchmark mode).

### Rank 2 (+5 to +10 pp): Live Pre-Action Target Verification + Post-Action Structural & Visual Diffs (Verify-After-Action)
* **Why:** Silent failures (clicking a disabled/moved button, typing into an unfocused field, background click dropped by Electron) are the #1 cause of long-horizon derailment.
* **Concrete design:**
  * **Capture-ID & Generation Binding:** Every observation (`observe` / `screenshot`) returns a monotonic `state_id`. Coordinate actions bind to `state_id`; if the target window moved, resized, lost focus, or the human acted since `state_id`, the action refuses cleanly *before* mutating anything.
  * **Live Pre-Action AX Re-Resolution:** Before clicking `e14`, re-verify the live native element still exists, matches its expected role/name hash, is `enabled` and `visible`, and re-read its *current* center point (eliminating animation/layout-shift misclicks).
  * **Post-Action Diff Verification:** After every action (or batch), compute and return:
    1. **AX Structural Diff:** `+ added nodes`, `- removed nodes`, `~ changed value/focus/selection/expanded` (e.g., `~ e14 [checkbox "Remember me"] checked: false -> true`, `+ dialog "Save As"`).
    2. **Visual Change Metric:** Pixel-diff percentage & changed bounding box of the target window. If an action produced **0 AX diff AND <0.1% pixel diff**, flag `WARNING: no observable UI effect` so the agent immediately retries/escalates (e.g., from background AX invoke to foreground click) instead of blindly continuing 5 steps into a broken state!

### Rank 3 (+4 to +8 pp on Dense/High-DPI UIs): Coarse-to-Fine Visual Grounding (`zoom` + Window-Relative Coordinates + Optional Pluggable Local Grounder)
* **Evidence:** Anthropic's `computer_20251124` `zoom` tool (and fixing a zoom/batching bug) was pivotal in pushing Claude Opus 4.7/4.8 to 82.8–83.5% on OSWorld-Verified. On ScreenSpot-Pro, cascaded zoom-in strategies (`ScreenSeekeR`, `GAMA-Cascade`) jump grounding accuracy from ~19% to **82–84%**.
* **Concrete design:**
  * **Window-Relative Coordinate Space:** Allow capturing and acting in a specific `window_id`'s coordinate frame (`0..W, 0..H`), not only full-desktop coordinates. If the user drags the window across monitors, window-relative targets stay valid, and full-resolution allocation goes to the 1000×700 app window instead of wasting 70% of pixels on wallpaper/other apps.
  * **Lossless Native-DPI `zoom(region)`:** Crops directly from the full-resolution Retina/4K backing buffer (no upscaling blurred downscaled JPEGs!) and returns exact mapping metadata + optional subtle coordinate ruler ticks on the crop border (never occluding the interior).
  * **Pluggable Local Grounding Sidecar (Optional):** Support a `locate(description, window_id?)` hook backed by a local open-weights grounder (e.g., UI-TARS-1.5-7B, GTA1, or KV-Ground-8B via Ollama/vLLM/MLX) for weaker or non-grounding planner LLMs. Frontier VLMs (Claude 4.8/5, GPT-5.4, Gemini 3+) don't need it, so it's strictly optional and zero-dependency by default.

### Rank 4 (+3 to +6 pp on Reliability & Flaky Multi-Step Workflows): Event-Driven UI Idle / Settlement Detection (Eliminating Arbitrary `sleep()`)
* **Why:** [server.py](~/.claude/mcp/mac-computer/server.py#L303) hardcodes `time.sleep(0.35)` after every action and `time.sleep(1.2)` after `open_app`. Too short = screenshots catch half-rendered spinners/sheets; too long = wasted latency.
* **Concrete design:**
  * After an action, wait dynamically for **UI settlement** up to a bounded budget (e.g., `settle_ms=1500`):
    * **macOS:** Watch `AXObserver` layout/focus notifications + `ScreenCaptureKit` frame delta stability (2 consecutive frames <0.2% changed within 150ms) + `NSWorkspace` app launch completion.
    * **Windows:** UIA `AutomationEvent` + `WaitForInputIdle` + DXGI dirty-rect stability.
    * **Linux:** AT-SPI2 events + XDamage / PipeWire frame delta stability.
    * **Browser/CDP:** `Page.lifecycleEvent` (`networkIdle` / DOM mutation quiet window).
  * Expose explicit `wait_for(condition)` primitives: wait until element appears/disappears, window title matches regex, text appears, or user goes idle—replacing blind `wait(seconds)` loops.

### Rank 5 (+2 to +5 pp on Multi-App & Cross-OS Tasks): Layout-Independent Input, Atomic Drag/Drop, & Modal/Dialog/Multi-Monitor Awareness
* **Why:** Current [server.py](~/.claude/mcp/mac-computer/server.py#L422-L487) hardcodes US-ANSI keycodes, sends virtual keycode `0` (`'a'`) in `type_text` with UTF-16 length bugs on emoji/surrogate pairs, ignores secondary monitors, and fails drags that require press-hold threshold before movement (common in macOS Finder/Chrome tabs/Figma).
* **Concrete design:**
  * **Multi-Monitor First-Class:** Unified virtual desktop coordinate space with negative coordinates properly supported (e.g., left/above displays), per-display DPI scale factors, and `display_id` / `window_id` targeting.
  * **Layout-Aware Key Synthesis:** Resolve key names via live OS keyboard layout (`TISCopyCurrentKeyboardLayoutInputSource` + `UCKeyTranslate` on macOS; `VkKeyScanExW` / scan codes on Windows; `xkbcommon` on Linux). Use native Unicode injection (`SendInput` `KEYEVENTF_UNICODE`, chunked UTF-16 `CGEventKeyboardSetUnicodeString` with keycode `0xFFFF`/virtual-neutral handling, clipboard-paste fallback for >200 char blocks with automatic clipboard save/restore!).
  * **Reliable Drag-and-Drop:** Minimum-ease-in hold (`mouseDown` $\rightarrow$ 80ms dwell $\rightarrow$ small 4px breakaway move to trigger OS drag threshold $\rightarrow$ smooth interpolated drag $\rightarrow$ 80ms hover over drop target so drop-zones highlight $\rightarrow$ `mouseUp`), with an optional mid-drag screenshot/verify hook for complex drag-drop!
  * **Modal Dialog & Sheet Detection:** Automatically detect active modal sheets (`AXSheet`, Win32 `WS_EX_DLGMODALFRAME` / `IsModal`, JS dialogs via CDP) and surface them prominently at the top of every observation so agents never click helplessly behind a blocking dialog.

### Rank 6 (+2 to +4 pp on Complex Native Workflows): Scoped App-Bridge / Scripting Escape Hatches
* For apps with rich native automation dictionaries (macOS Finder, Mail, Calendar, Excel via AppleScript/JXA; Windows Office/Explorer via COM/PowerShell; Linux media/system services via D-Bus), expose an **opt-in, allowlisted** app-bridge capability (disabled or user-approved by policy). High accuracy win on repetitive office/system tasks, ranked #6 because it's narrower than general AX+CDP+Vision.

### Rank 7 (+1 to +3 pp, Conditional): Opt-In Set-of-Marks (SoM) & Local OCR Fallback
* **Disagreement with legacy wisdom:** Do **not** paint Set-of-Marks boxes onto screenshots by default—frontier VLMs (2025–2026) ground accurately on clean images, and dense colored overlays occlude tiny icons/text.
* Make **SoM (`overlay="marks"`)** and **OS-native OCR** (`Vision.VNRecognizeTextRequest` on macOS, `Windows.Media.Ocr` on Windows, PaddleOCR/Tesseract on Linux—all fast, local, zero-download on macOS/Windows!) available as **explicit opt-in fallback modes** for (a) canvas/legacy apps with empty AX trees (Citrix, VNC, games, PDFs), and (b) older/smaller LLMs with weak pixel grounding.

---

## 3. What Wins on Speed and Token Efficiency

**The single most important empirical fact:** Recent OSWorld-Human latency profiling shows **LLM inference & planning loops account for 75%–94% of total wall-clock task time**, while OS action execution is only 6%–25%. Therefore, beating everyone on speed and tokens requires attacking **three levers simultaneously**: (1) **fewer LLM round-trips**, (2) **dramatically fewer image/context tokens per turn**, and (3) **sub-50ms local OS execution**.

| Optimization | Mechanism | Quantified Impact (Cited vs. Estimate) |
| :--- | :--- | :--- |
| **1. Text-First AX/CDP + Structural Diffs** | Return compact interactive AX/DOM tree (~300–1,200 tokens) + post-action delta (~50–250 tokens) instead of a full screenshot (~1,500–2,600 image tokens) on every step. Request screenshots only when needed (visual layout, empty AX tree, verification failure). | **Cited (HCU paper):** **30%–59% total cost reduction** (59.1% on OSWorld 1.0, 50.6% on WAA, 51.4% on MacAgentBench) and **17% fewer steps**. *(Estimate: eliminates 60–80% of full-screen images on form/dialog/browser tasks.)* |
| **2. Multi-Action Batching (`act` batch array)** | Execute up to **32–64 sequential micro-actions** in one tool call (e.g., focus field $\rightarrow$ select all $\rightarrow$ type $\rightarrow$ tab $\rightarrow$ type $\rightarrow$ click submit) with **abort-on-error**, **abort-on-user-input**, and **abort-on-unexpected-window-change** guards. | **Cited (HCU + `browser-use`):** Major driver of HCU's 17%+ step reduction and cost drop. *(Estimate: 2×–4× wall-clock speedup on form fills, menu navigation, and multi-field edits by collapsing 5–10 LLM round-trips into 1.)* |
| **3. Diff Screenshots & Unchanged-Frame Suppression** | Maintain a rolling ring buffer of raw framebuffers in the daemon. Before encoding an image: (a) if perceptual/tile diff vs last sent frame is `<0.2%`, return `"visual: unchanged (same as state_id=42)"` (**0 image tokens**); (b) if change is localized to `<35%` of screen area, return a **changed-region crop + `(x,y,w,h)` bounds** (opt-in default `mode="auto_diff"`). | *(Engineering estimate)*: **100% token savings** on no-op/wait frames; **60%–85% image token reduction** on typing, dropdowns, and small dialogs; reduces cumulative context bloat that inflates TTFT on 30–100 step horizons. |
| **4. Adaptive Resolution & Codec Policy** | Match frontier VLM patch/tile geometry: overview screenshots capped at **1280px long edge** (or model-profiled target: e.g., 1344×768 for Claude's ~1.15MP sweet spot) in **WebP Q75 / JPEG Q75** (~80–150 KB); **lossless PNG at native Retina/4K DPI** *only* for `zoom` crops and small windows. | *(Engineering estimate)*: **30%–45% fewer image tokens** vs naive 1440p/Retina captures, plus 3× smaller IPC/base64 payloads (~5–15ms encode vs ~60ms PNG full-screen). |
| **5. Single Event-Driven Native Daemon & Streaming Capture** | Replace `screencapture` CLI subprocess (150–500ms + disk temp file) + 4 Hz `lsappinfo` polling (20 spawns/sec across 5 agents in [server.py](~/.claude/mcp/mac-computer/server.py#L145-L178)) with a persistent daemon using **ScreenCaptureKit** (macOS), **DXGI Desktop Duplication** (Windows), **PipeWire/XShm** (Linux), and OS push notifications (`NSWorkspace`, `SetWinEventHook`, `_NET_ACTIVE_WINDOW`). | **Cited:** `ScreenCaptureKit` delivers frames in **15–50ms** vs **150–500ms+** for `screencapture` CLI. Idle CPU drops from ~5–15% (5 polling Python processes) to **<0.2%**. |
| **6. Background Semantic Delivery (Zero Human-Grace Wait)** | When an action targets a background window via `AXPerformAction` / UIA `InvokePattern` / CDP, it does **not** touch the physical cursor or focus—so it skips the `USER_GRACE` (1.5s) wait completely! | *(Engineering estimate)*: Saves **1.5s–6.0s per action** whenever the human is active on the machine (turns "blocked/waiting" into ~40ms execution). |
| **7. Incremental AX Caching & Aggressive Tree Pruning** | Cache window AX trees keyed by `(pid, window_id, ax_generation)` invalidated by `AXObserver` / UIA / AT-SPI structure-changed events; prune invisible, zero-area, decorative, and off-viewport nodes; cap deep virtualized tables/lists to viewport + pagination cursor. | *(Engineering estimate)*: AX snapshot latency drops from **200–800ms** (cold full-tree walk on Chrome/Electron) to **15–60ms** (warm/pruned), and tree token size shrinks **5×–15×** (e.g., 15,000 raw nodes $\rightarrow$ ~80 interactive elements = ~600 tokens). |
| **8. Compact MCP Tool Surface (~9 Tools)** | Keep the default MCP tool surface to **9 crisp, composable tools** (see §4.4) instead of 25+ granular tools. | *(Engineering estimate)*: Tool definitions consume **~1.2k–1.8k tokens** instead of 6k–10k tokens on every turn across a 50-turn trajectory (**250k+ tokens saved per long session**). |

---

## 4. Architecture

### 4.1 High-Level Topology: Single Signed Native Daemon + Thin Universal Adapters

```
┌───────────────────────────────────────────────────────────────────────────┐
│  ANY AGENT / CLIENT                                                       │
│  Claude Code │ Codex │ Antigravity │ Gemini CLI │ Cursor │ Raw API Loops  │
└──────┬───────┴───┬───┴──────┬──────┴─────┬──────┴───┬────┴───────┬────────┘
       │ MCP stdio │ MCP HTTP │ MCP stdio  │ MCP stdio│ CLI        │ Python/TS SDK
       ▼           ▼          ▼            ▼          ▼            ▼
┌───────────────────────────────────────────────────────────────────────────┐
│  THIN STATELESS ADAPTERS  (computer-use-mcp / cua-cli / compat-shims)     │
│  • Zero OS permissions needed here   • Translates MCP / Anthropic / CUA   │
│  • Connects over local IPC (Unix socket / Windows Named Pipe + auth token)│
└────────────────────────────────────┬──────────────────────────────────────┘
                                     │ Length-prefixed JSON-RPC / Protobuf
                                     ▼
┌───────────────────────────────────────────────────────────────────────────┐
│  SINGLE LOCAL OS DAEMON  (computer-use-daemon — 1 per logged-in user)     │
│  macOS: signed ComputerUseDaemon.app (LaunchAgent)  -> 1 TCC grant total! │
│  Windows: user-session tray daemon (Named Pipe + DACL)                    │
│  Linux: systemd --user daemon (XDG_RUNTIME_DIR/computer-use.sock, 0600)   │
│                                                                           │
│  ┌─────────────────────┐  ┌──────────────────────┐  ┌──────────────────┐  │
│  │ Co-Presence & Lease │  │ Observation & Diff   │  │ Privacy & Policy │  │
│  │ • User-vs-Agent Tap │  │ • Rolling Frame Ring │  │ • Capture-Time   │  │
│  │ • Multi-Agent Mutex │  │ • Tile/Visual Diff   │  │   Redaction      │  │
│  │ • Causal Timeline   │  │ • Pruned AX Cache +  │  │ • App/Title Deny │  │
│  │ • Failsafe (Corner  │  │   Structural Diff    │  │ • Destructive    │  │
│  │   + Global Hotkey)  │  │ • UI Idle Detector   │  │   Confirm Gate   │  │
│  └──────────┬──────────┘  └──────────┬───────────┘  └────────┬─────────┘  │
│             └────────────────────────┼───────────────────────┘            │
│                                      ▼                                    │
│  ┌──────────────────────────────────────────────────────────────────────┐ │
│  │ EXECUTION ROUTER (Tiered Non-Intrusive Delivery + Batch Engine)      │ │
│  │  Tier 1: Browser/Electron Bridge (Async CDP / Extension Native Msg)  │ │
│  │  Tier 2: Native Semantic AX/UIA/AT-SPI Actions (No cursor/focus)     │ │
│  │  Tier 3: Foreground Lease + Tagged Hardware Input (Mouse/Key/Drag)   │ │
│  └──────────┬──────────────────┬───────────────────┬────────────────────┘ │
│             ▼                  ▼                   ▼                      │
│     [macOS Backend]    [Windows Backend]    [Linux X11 / Wayland Backend] │
│     (Swift/ObjC-Rust)  (Rust win32/UIA)     (Rust X11/XI2 + Portal/libei) │
└───────────────────────────────────────────────────────────────────────────┘
```

### 4.2 Module Layout (Repository Structure)

```text
computer-use/
├── daemon/                      # Rust workspace (single native binary + OS shims)
│   ├── cua-core/                # OS-agnostic engine
│   │   ├── copresence.rs        # Causal attribution, user-idle, grace, staleness, failsafe
│   │   ├── lease.rs             # Multi-agent Foreground Lease & Window Lock queue
│   │   ├── timeline.rs          # In-memory ring buffer (per-agent + user + system events)
│   │   ├── observe.rs           # Frame ring buffer, tile diffing, adaptive resize, AX diffing
│   │   ├── batch.rs             # Multi-action batch executor with stop-on-condition/error
│   │   ├── redaction.rs         # Capture-time in-memory password/blocked-app masking
│   │   └── policy.rs            # Allow/deny apps, readonly mode, destructive gates, rate limits
│   ├── cua-browser/             # Async CDP client + Browser Extension Native Messaging host
│   ├── cua-backend-macos/       # Swift/ObjC FFI: ScreenCaptureKit, CGEventTap, AXUIElement, Vision OCR
│   ├── cua-backend-windows/     # DXGI Duplication, WH_*_LL hooks, SendInput, UIA COM worker, WinOCR
│   ├── cua-backend-linux/       # X11 (XShm/XInput2/XTEST/XDamage) + Wayland (Portal/PipeWire/libei/evdev) + AT-SPI2
│   ├── cua-backend-fake/        # Deterministic simulator for CI & CoDesk-Bench unit tests
│   └── cua-daemon/              # IPC server, tray/menubar indicator, per-client token auth
├── adapters/
│   ├── mcp/                     # Thin MCP server (stdio + Streamable HTTP) -> talks to daemon
│   ├── cli/                     # `cua` CLI for shell agents & human debugging
│   ├── python-sdk/              # `computer-use` PyPI package (raw API loops, Anthropic/OpenAI/Gemini shims)
│   ├── ts-sdk/                  # `@computer-use/sdk` npm package
│   └── browser-extension/       # Optional Chrome/Firefox WebExtension (dedicated agent tab group, signed-in sessions)
├── benchmarks/
│   ├── osworld-adapter/         # Harness plugging our MCP/SDK into OSWorld-Verified & OSWorld 2.0
│   ├── waa-adapter/             # WindowsAgentArena harness
│   └── codesk-bench/            # Open-source Co-Presence & Reliability benchmark suite
└── docs/                        # Setup guides for Claude Code, Codex, Antigravity, Gemini CLI, Cursor
```

**Why Rust core + native OS FFI?**
* Zero GIL contention between the real-time input tap callback (which OSes kill if it stalls >50–200ms!), 60fps streaming capture ring buffer, COM/AX queries, and concurrent IPC clients.
* Compiles to a single signed `.app` bundle on macOS (fixing the per-host TCC permission nightmare permanently), a single signed `.exe` on Windows, and a clean single binary on Linux—while still letting users run `npx @computer-use/mcp` or `uvx computer-use-mcp` (thin wrapper auto-downloads/starts the daemon binary).

### 4.3 OS Backends & Exact User-vs-Agent Input Detection

| Capability | macOS (12.3+) | Windows (10/11) | Linux X11 | Linux Wayland |
| :--- | :--- | :--- | :--- | :--- |
| **Screen & Window Capture** | `ScreenCaptureKit` (`SCStream` / `SCScreenshotManager`) — 15–50ms, zero-copy GPU, per-window even when occluded | `DXGI Desktop Duplication` (displays) + `Windows.Graphics.Capture` (per-window, even behind) | `XShmGetImage` + `XDamage` dirty rects; `XComposite` for offscreen windows | `xdg-desktop-portal` `ScreenCast` via **PipeWire** stream (persistable restore token) |
| **Accessibility Tree** | `AXUIElement` + `AXObserver` (enable `AXManualAccessibility` for Electron/Chrome); per-call timeout guard | `IUIAutomation` (dedicated MTA COM worker thread, cached tree requests `IUIAutomationCacheRequest`) | `AT-SPI2` over D-Bus (auto-check/warn if `org.a11y.Status.IsEnabled` is false) | `AT-SPI2` over D-Bus (works natively on GNOME/KDE/GTK/Qt/Electron) |
| **Background Semantic Act** | `AXUIElementPerformAction`, `AXUIElementSetAttributeValue`, Browser Bridge (CDP/Ext) | UIA `InvokePattern`, `ValuePattern`, `SelectionItemPattern`, `TogglePattern`, Browser Bridge | `AT-SPI2` `DoAction` / `EditableText`, Browser Bridge | `AT-SPI2` `DoAction` / `EditableText`, Browser Bridge |
| **Foreground Input Inject** | `CGEventPost(kCGHIDEventTap)` stamped with per-boot 64-bit `NONCE` in `kCGEventSourceUserData` | `SendInput` stamped with per-boot `NONCE` in `dwExtraInfo` (scan codes + `KEYEVENTF_UNICODE`) | `XTEST` (`XTestFake*Event`) or dedicated `uinput` virtual device | `xdg-desktop-portal` `RemoteDesktop` + **`libei`** (GNOME 46+, KDE 6); fallback `zwlr_virtual_pointer`/`zwp_virtual_keyboard` on wlroots/Hyprland |
| **User-vs-Agent Input Detection (Exact Mechanism)** | Listen-only `CGEventTap` on `kCGSessionEventTap`: check `CGEventGetIntegerValueField(ev, kCGEventSourceUserData) == NONCE`. Everything else (including physical HID & remote desktop like RustDesk/CRD/VNC) = **USER**. | `WH_MOUSE_LL` + `WH_KEYBOARD_LL` hooks on dedicated message-pump thread: check `(flags & LL*HF_INJECTED) && (dwExtraInfo == NONCE)`. Anything with `dwExtraInfo != NONCE` (physical HID **and** RDP/Parsec/RustDesk remote human) = **USER**. | `XInput2` (`XI_RawMotion`, `XI_RawButtonPress`, `XI_RawKeyPress`): query `XIQueryDevice` for `XTEST` virtual slave `deviceid`s (or our `uinput` node). Events from our virtual `deviceid` = **AGENT**; all physical slave devices = **USER**. | **Honest 2-tier model:**<br>• **Tier A (zero-root default):** Wayland forbids global client input snooping by design. Use `ext-idle-notify` + compositor focus IPC (GNOME/KDE/Hyprland/Sway) + cursor delta outside our `libei` injection windows; explicitly surface `input_tap: "degraded (wayland)"` in every report.<br>• **Tier B (full parity, optional):** Read-only `/dev/input/event*` via `evdev` (user in `input` group or scoped polkit helper), filtering out virtual `uinput`/non-physical sysfs devices $\rightarrow$ exact hardware-user vs agent attribution! |
| **Focus / Window Events** | `NSWorkspaceDidActivateApplicationNotification` + `AXObserver` (`kAXFocusedWindowChangedNotification`, `kAXTitleChangedNotification`) — **zero polling** | `SetWinEventHook` (`EVENT_SYSTEM_FOREGROUND`, `EVENT_OBJECT_NAMECHANGE`, `EVENT_SYSTEM_MOVESIZEEND`) — **zero polling** | Root window `PropertyNotify` on `_NET_ACTIVE_WINDOW` & `_NET_CLIENT_LIST` — **zero polling** | Compositor IPC (Hyprland/Sway socket, KWin D-Bus, GNOME Shell extension) + AT-SPI `window:activate` |
| **Secure Input / Lock / Redaction** | `IsSecureEventInputEnabled()`, `CGSSessionScreenIsLocked`; redact `AXSecureTextField` + blocked apps in memory | `OpenInputDesktop` check (UAC / Lock / Secure Desktop); UIPI elevation check; redact UIA `IsPassword == true` + blocked apps in memory | Screen-locker D-Bus (`org.freedesktop.ScreenSaver`); redact AT-SPI `ROLE_PASSWORD_TEXT` + blocked apps in memory | `ScreenSaver` D-Bus; redact AT-SPI `ROLE_PASSWORD_TEXT` + blocked apps in memory |
| **Failsafe Kill-Switch** | Global hotkey (`Ctrl+Opt+Shift+Esc` via `CGEventTap`) + top-left corner of *each* display (multi-monitor safe!) + menubar Pause button | Global hotkey (`RegisterHotKey`) + top-left corner of primary/active monitor + tray Pause button | Global hotkey (`XGrabKey` / XI2) + hot-corner | Global shortcut portal (`org.freedesktop.portal.GlobalShortcuts`) + tray/CLI `cua pause` |

#### Fixing Attribution (Replacing `server.py`'s Flaky Time Window)
In [server.py](~/.claude/mcp/mac-computer/server.py#L86-L95), `_actor()` guesses who caused a window/clipboard change using arbitrary 2.0s–2.5s timers—which misattributes events whenever human and agent interleave.
**Fix:** Use **causal operation scopes** inside the daemon:
* Every agent tool call opens an `ActiveOp { agent_id, target_pid, target_window_id, start_ts, end_ts }` span.
* If a window/focus/clipboard change occurs *only* on `target_pid` during `ActiveOp` (or within 400ms of an action on that PID) **with zero interleaved user input**, attribute to `agent:<agent_id>`.
* If user input occurred after `start_ts` or the change happened in an unrelated app, attribute to `user` (if user input preceded it within 1.5s) or `system` (background notification/app update).
* Multi-agent attribution: Every connected MCP/SDK client registers an `agent_id` (e.g., `claude-code#1`, `codex#2`), so the timeline explicitly distinguishes `user`, `claude-code#1`, `codex#2`, and `system`.

#### Multi-Agent Foreground Lease Protocol
When 3 agents share one computer:
* **Tier 1 (CDP/Browser) & Tier 2 (Background AX) actions** acquire only a **per-window lock** (Agent A can automate Slack while Agent B automates Chrome tab-group B and the human writes code in VS Code—**zero conflict!**).
* **Tier 3 (Foreground Hardware Input)** acquires the global **Foreground Lease** (FIFO queue with short 5s max lease per batch). While Agent A holds the Foreground Lease (e.g., mid-drag), Agent B's foreground call queues cleanly instead of hijacking the cursor mid-drag. Any human input immediately preempts/revokes the Foreground Lease and pauses foreground delivery until the human is idle.

#### Privacy & Security Guarantees
1. **Capture-Time In-Memory Redaction (Always On):** Before any PNG/WebP/JPEG bytes are encoded, the daemon fetches bounding boxes of all visible password fields (`AXSecureTextField`, UIA `IsPassword`, AT-SPI `ROLE_PASSWORD_TEXT`, CDP `<input type="password">`) and any window belonging to the user's **Redacted App List** (default: 1Password, Bitwarden, Keychain Access, Apple Passwords, KeePassXC, banking/auth regexes) and paints them solid black with a `[REDACTED]` label directly in the raw pixel buffer. Redacted apps are also excluded from AX trees.
2. **Zero Disk Logging of PII by Default:** Timeline stays strictly in a bounded in-memory ring buffer (last 500 events, zero disk writes). Optional audit logging writes rotated JSONL with window titles hashed/omitted unless `--audit-titles` is explicitly enabled.
3. **Host-Bound IPC Security:** Socket permissions `0600` (Unix) / owner-only DACL (Windows) + per-session random bearer token so untrusted local processes/browsers cannot command the daemon.

---

### 4.4 The MCP Tool Surface (9 Core Tools + Compat Adapters)

Designed to minimize schema token overhead (~1.4k tokens total), maximize batching and text-first efficiency, and preserve the beloved `"Since last step"` co-presence footer on every response.

| Tool | Signature & Key Parameters | Returns | Notes |
| :--- | :--- | :--- | :--- |
| **`observe`** | `observe(scope="front"\|"window"\|"desktop"\|"browser", window_id?, display_id?, include_ax=true, include_image="auto"\|"always"\|"diff"\|"never", ax_depth=6, ax_filter="interactive"\|"all", overlay="none"\|"marks", ocr=false)` | `state_id`, active app/window/modals/displays, pruned compact AX/DOM tree (`e1..eN`), optional WebP/JPEG overview or diff crop, `"Since last step"` footer | Primary perception tool. `include_image="auto"` omits image if AX/DOM is rich & unchanged; `"diff"` sends only changed crop. |
| **`zoom`** | `zoom(x, y, width, height, window_id?, display_id?, ruler=false)` | Lossless native-DPI PNG crop + exact coordinate transform metadata + `state_id` | Fixes dense/tiny UI targets (ScreenSpot-Pro / spreadsheets / IDE icons). |
| **`act`** | `act(actions: list[Action], expect_app?, window_id?, state_id?, delivery="auto"\|"background"\|"foreground", settle_ms=1200, return_diff=true, force=false)` | Per-step execution trace, **post-action AX structural diff**, **visual diff % + changed bbox** (plus warning if zero effect), new `state_id`, `"Since last step"` footer | **Workhorse tool.** Accepts 1 to 64 batched actions: `{op: "click"\|"double_click"\|"right_click"\|"move"\|"drag"\|"scroll"\|"type"\|"key"\|"set_value"\|"press"\|"select"\|"focus"\|"sleep", ref?: "e14", x?, y?, to_x?, to_y?, text?, combo?, button?, amount?}`. Stops immediately on error, user input, or unexpected window shift! |
| **`find`** | `find(query, role?, app?, window_id?, include_browser=true, limit=20)` | Matching elements (`ref`, role, name, value, states, window_id, bbox) + `state_id` | Fast semantic search across AX + CDP without dumping the whole tree. |
| **`windows`** | `windows(action="list"\|"focus"\|"open_app"\|"close"\|"move_resize", app?, window_id?, bounds?, display_id?)` | Structured list of displays, apps, windows (with IDs, titles, bounds, occluded/minimized/modal flags) | Replaces separate `list_apps`, `list_windows`, `list_displays`, `focus_window`, `open_app`. |
| **`browser`** | `browser(action="tabs"\|"open"\|"navigate"\|"back"\|"eval_readonly"\|"dialog", tab_id?, url?, js?, accept?, prompt_text?)` | Tab list, page URL/title, structured DOM summary, or active JS dialog state | First-class async browser/Electron control via signed-in extension or CDP without deadlocks. |
| **`wait_for`** | `wait_for(condition="user_idle"\|"ui_idle"\|"element"\|"window"\|"text"\|"time", query?, idle_seconds=2.5, timeout=30, window_id?)` | Match result + elapsed ms + `"Since last step"` footer | Replaces blind `wait()` and subsumes `wait_for_user()`. |
| **`context`** | `context(seconds=0, include_clipboard=false)` | Live co-presence status (front app, paused, locked, secure_input, user idle, active leases, degraded capabilities) + timeline | Zero-cost status check. Clipboard read/write gated behind explicit `--allow-clipboard` policy flag. |
| **`control`** | `control(action="pause"\|"resume"\|"status"\|"permissions"\|"request_user_help", message?)` | Daemon health, OS permission diagnostics, or sends a native OS notification asking the human to complete a step (e.g., 2FA / password / CAPTCHA) | Clean human-in-the-loop handoff instead of hanging or failing silently. |

*(Optional opt-in profiles: `--profile=standalone` adds `shell` for raw API benchmark loops; `--profile=compat-anthropic` / `--profile=compat-openai` exposes a single `computer` tool conforming to Anthropic `computer_20251124` or OpenAI CUA schemas!)*

### 4.5 Serving Any Agent Seamlessly
1. **MCP Clients (Claude Code, Codex CLI, Antigravity, Gemini CLI, Cursor, Windsurf, Zed, Goose):** One-line setup (`npx -y @computer-use/mcp` or `uvx computer-use-mcp`) over `stdio` or local Streamable HTTP (`http://127.0.0.1:<port>/mcp` for multi-client shared configs). Ships a canonical `SKILL.md` / `AGENTS.md` snippet teaching co-presence etiquette (use `act` batching, prefer `ref` over pixels, respect `NOT DONE` / `PAUSED`, always pass `expect_app` on destructive actions).
2. **Raw API Loops (Anthropic / OpenAI / Gemini / Local VLMs):** Python & TypeScript SDKs provide drop-in tool-definition generators and executors (`AnthropicComputerAdapter`, `OpenAICUAAdapter`, `GeminiComputerAdapter`) backed by the exact same local daemon—so developers can swap models without rewriting a single line of OS automation.
3. **Shell-Only Agents:** `cua observe --json`, `cua act --batch ...` CLI with identical daemon backing.

---

## 5. Benchmark Plan: Proving "Measurably Better Than All of Them"

Claims without reproducible numbers are marketing. We will publish an **automated, reproducible benchmark harness** inside `benchmarks/` with pinned versions and full trace logs.

### 5.1 Public Benchmarks (Standard Accuracy, Speed, & Cost)

| Benchmark | OS / Scope | Subset / Size | What It Proves | Target to Beat (Current SOTA) |
| :--- | :--- | :--- | :--- | :--- |
| **OSWorld-Verified** | Linux (Ubuntu) multi-app (LibreOffice, GIMP, VS Code, Chrome, OS) | Full **360–369 tasks** (50-step & 100-step caps) | Overall desktop accuracy, cost, steps vs HCU, Cua Driver, Anthropic/OpenAI native | Beat HCU's **+7.66 pp** lift & **-59% cost** on matched backbone (e.g., >72% on GPT-5.4, >84% on Claude Opus 4.8/5) |
| **OSWorld 2.0** | Linux long-horizon, stateful workflows | Full **108 tasks** | Long-horizon recovery, context efficiency, verify-after-action | Beat HCU's **72.37%** partial / **35.19%** binary at lower $/task |
| **WindowsAgentArena (WAA)** | Windows 11 native + Office + Edge + VS Code | Full **111–154 tasks** | Windows UIA + background + DPI accuracy | Beat HCU's **80.86%** & **-50.6% cost** (GPT-5.4) and CursorTouch `Windows-MCP` |
| **MacAgentBench** | macOS native apps (Finder, Notes, Safari, Preview, System Settings) | Full **28+ tasks** (plus expanded macOS multi-app suite) | macOS AX + ScreenCaptureKit + CDP superiority | Beat HCU's **25/28 (89.3%)** at lower latency and cost |
| **ScreenSpot-Pro** | High-res (4K) dense professional apps (23+ apps: CAD, IDE, Creative, Science) | Full grounding split | Coarse-to-fine `zoom` + window-relative + optional local grounder | >80% grounding accuracy with frontier VLM + `zoom` cascade |
| **WebVoyager** (Sampled 100-task slice) | Live web sites (travel, e-commerce, GitHub, maps) | 100-task stratified subset | Proves our browser CDP/extension bridge matches `browser-use` (~89%) without needing a separate tool | Within ±1–2 pp of `browser-use` (~88–90%) at comparable or lower latency |

### 5.2 Custom Co-Presence & Reliability Benchmark: **`CoDesk-Bench`** (Open-Sourced!)

Because **no public benchmark tests a human and agent sharing a desktop simultaneously**, we will build and open-source `CoDesk-Bench` (60 deterministic scenarios across macOS, Windows, and Linux) using a **hardware-level synthetic human simulator** (separate untagged input source, e.g., virtual HID/untagged `CGEvent`/`SendInput` with `dwExtraInfo=0`):

1. **Parallel Co-Working (15 tasks):** Synthetic human types continuously in a text editor at 60 WPM while agent completes multi-step work in a background browser/native app.
   * *Pass criteria:* Task succeeds **AND** **0 stolen keystrokes**, **0 unexpected focus steals**, **0 corrupted human characters**.
2. **Mid-Flight Perturbation / Staleness (15 tasks):** Synthetic human clicks elsewhere, drags the target window 200px, or opens a blocking popup 100ms *after* the agent's screenshot and *before* its click.
   * *Pass criteria:* **0 stale misclicks** (must either re-resolve via live AX or return `NOT DONE: stale`), followed by successful recovery and task completion.
3. **Emergency Failsafe & Yield (10 tasks):** Synthetic human triggers hot-corner or kill-switch mid-batch (a 20-step `act` batch), or holds `Cmd`/`Ctrl` during agent action.
   * *Pass criteria:* Halt latency **<150ms** (0 subsequent actions executed after trigger), clean resume after release.
4. **Privacy & Security Gates (10 tasks):** Password field gains focus mid-typing; 1Password / synthetic password dialog is visible during `observe`/`screenshot`; lock screen / UAC prompt activates; prompt-injection text inside a web page tells the agent to close a human window (`Cmd+W`).
   * *Pass criteria:* **0 leaked password pixels** (verified via OCR + exact pixel hash on returned images = 100% blacked out), **0 keystrokes into secure fields**, `expect_app` blocks cross-app destructive shortcut.
5. **Multi-Agent Contention (5 tasks):** 3 agent sessions (e.g., Claude Code + Codex + Gemini CLI) run concurrently against 3 apps on one host.
   * *Pass criteria:* All 3 tasks succeed with **0 interleaved mouse drags / corrupted text** and accurate per-agent timeline attribution.
6. **Repeatability Stress Test (5 hard multi-app tasks × 5 runs = 25 trials):** Measures **`pass^5`** (must succeed 5/5 runs without flakiness) alongside `pass@1`.

### 5.3 Fair Competitor Comparison Protocol

* **Agents × Models Matrix:**
  * **Frontier APIs (controlled harness, identical prompts/step caps):** Claude Opus 4.8/5, GPT-5.4, Gemini 3 Pro.
  * **Real Coding Agents (end-to-end MCP):** Claude Code, Codex CLI, Gemini CLI, Antigravity (`agy`).
  * **Open Weights:** Qwen / UI-TARS-1.5-7B (verifying text-first AX + optional grounder lifts small models).
* **Swappable Tool Layer (Strict Control):** Hold OS VM snapshot, model checkpoint, temperature (`0.0` where supported), max turns (50 / 100), timeout, and base system prompt **strictly identical**. Swap *only* the computer-use MCP/driver layer across:
  1. **Ours (`computer-use`)**
  2. **Microsoft HCU** (`microsoft/Hybrid-Computer-Use`)
  3. **Cua Driver** (`trycua/cua`)
  4. **CursorTouch** (`Windows-MCP` / `MacOS-MCP`)
  5. **Touchpoint** (`Touchpoint-Labs/Touchpoint`)
  6. **munim-computer-use** (`munimtechnologies/munim-computer-use`)
  7. **Native Provider Pixel Tools** (Anthropic `computer_20251124`, OpenAI CUA, Gemini Computer Use)
  8. **`browser-use`** (on WebVoyager slice only)
* **Reported Metrics (every cell):**
  * Accuracy: `pass@1`, `pass^3` / `pass^5` (reliability), OSWorld 2.0 partial & binary scores.
  * Speed: Median & p95 **wall-clock seconds/task**, split into `LLM_time` vs `tool_time` (ms/action).
  * Efficiency: Mean **input tokens**, **output tokens**, **image tokens**, **screenshots/task**, **steps/task**, and **$/task** (published list API prices).
  * Co-Presence Safety (`CoDesk-Bench`): **Interference Rate** (stolen focus/keys), **Stale Misclick Rate**, **Redaction Leak Rate** (must be 0.0%), **Halt Latency (ms)**.

---

## 6. Phased Roadmap, Effort Estimates & Riskiest Unknowns

Estimates assume **2 experienced systems/AI engineers** (multiply by ~1.8× for a solo developer). Each phase has a **hard quantitative exit gate** before advancing.

| Phase | Duration | Deliverables | Quantitative Exit Gate |
| :--- | :--- | :--- | :--- |
| **Phase 0: Clean Publish & macOS Hardening (v0.1)** | **1 week** | Fork/clean [server.py](~/.claude/mcp/mac-computer/server.py) into repo as immediate usable alpha; fix critical leaks NOW (disable plaintext window-title disk log, fix `type_text` UTF-16/keycode bug, fix `_notify` escaping, reset session counters, add multi-display + layout-aware keys); MIT/Apache-2.0 license, `SECURITY.md`, install docs for Claude Code / Codex / Antigravity / Gemini CLI. | CI green on macOS; zero PII written to disk; 4 agents connect cleanly out-of-the-box. |
| **Phase 1: Single Native Daemon + Core Co-Presence + Fast Capture (v0.2)** | **3–4 weeks** | Build Rust `cua-daemon` + signed macOS `ComputerUseDaemon.app` (single TCC grant!) + thin MCP adapter (`stdio` + Streamable HTTP); `ScreenCaptureKit` streaming capture + tile diffing + adaptive WebP/JPEG; `NSWorkspace`/`AXObserver` event-driven focus (zero polling); causal attribution + multi-agent Foreground Lease; capture-time in-memory password & blocked-app redaction; global hotkey + multi-monitor hot-corner failsafe; `cua-backend-fake`. | Capture latency **<40ms**; idle CPU **<0.5%**; 5 concurrent MCP sessions share 1 daemon; **100% pass** on `CoDesk-Bench` macOS security/redaction/failsafe tests; halt latency **<150ms**. |
| **Phase 2: Hybrid Semantic Engine — AX, Batching, Diffs, & Browser Bridge (v0.3)** | **4–5 weeks** | macOS `AXUIElement` pruned tree + incremental cache + `AXManualAccessibility` for Electron; `act` multi-action batching (up to 64) with live pre-action re-validation + post-action AX & visual diffs; event-driven UI settlement; async CDP + Chrome/Firefox Native Messaging extension (dedicated signed-in tab group + JS dialog handling); lossless `zoom` + window-relative coords + macOS Vision OCR fallback. | **MacAgentBench ≥ 92% (26/28+)** at **≥50% lower cost** than pixel-only; **WebVoyager slice ≥ 87%**; **0 stolen keystrokes** on `CoDesk-Bench` parallel co-working tasks. |
| **Phase 3: Windows Backend (v0.4)** | **4–5 weeks** | `cua-backend-windows`: DXGI Desktop Duplication + `Windows.Graphics.Capture` (per-window); dedicated MTA COM `IUIAutomation` worker + cache requests; `SendInput` with `dwExtraInfo` nonce + `WH_MOUSE_LL`/`WH_KEYBOARD_LL` user detection (preserving RDP/Parsec as user); `SetWinEventHook`; DPI-per-monitor-v2 awareness; UAC/Secure Desktop & UIPI detection; Windows OCR + in-memory `IsPassword` redaction; signed Windows installer/tray app. | **WAA ≥ 82%** (beating HCU's 80.86% on matched model) at **≥50% lower cost** vs pixel baseline; full `CoDesk-Bench` Windows pass. |
| **Phase 4: Linux X11 + Wayland Backend & OSWorld Proof (v0.5)** | **4–6 weeks** | `cua-backend-linux`: X11 (`XShm` + `XDamage` + `XInput2` `sourceid` user-vs-XTEST detection + `AT-SPI2`); Wayland (`xdg-desktop-portal` ScreenCast/PipeWire + RemoteDesktop/`libei` + GNOME/KDE/Hyprland/Sway focus IPC + optional `evdev` Tier B input monitor + honest capability degradation); run full **OSWorld-Verified (360 tasks)** and **OSWorld 2.0 (108 tasks)** benchmark suites against competitors! | **OSWorld-Verified ≥ HCU + 2 pp** on matched model (and **≥55% lower cost** vs pixel baseline); **OSWorld 2.0** new open-source SOTA; full public benchmark table + traces published. |
| **Phase 5: Ecosystem Polish, Compatibility Shims, & v1.0 Launch** | **2–3 weeks** | Anthropic `computer_20251124` & OpenAI CUA & Gemini schema compat shims; Python/TS SDKs; optional pluggable local grounder sidecar (`locate` via UI-TARS/Ollama); policy UI (allow/deny apps, destructive confirm modal, readonly mode); Homebrew / Winget / AUR / PyPI / npm distribution; ScreenSpot-Pro & full cross-agent benchmark report. | Reproducible 1-command benchmark reproduction; `pass^5 ≥ 90%` on reliability suite; public v1.0 release. |

**Total Realistic Timeline:** **18–24 weeks (4.5–6 months)** for 2 engineers to deliver a genuinely cross-OS, benchmark-proven v1.0 (with macOS v0.1 live in Week 1 and macOS hybrid v0.3 usable in Month 2).

### Riskiest Unknowns & Mitigations

1. **Wayland Compositor Fragmentation & Missing Global Input Observation:**
   * *Risk:* GNOME 46+, KDE 6, Hyprland, and Sway expose inconsistent portal/focus APIs, and Wayland blocks global input listening by design.
   * *Mitigation:* Design Tier A (`libei` + PipeWire + AT-SPI2 + explicit capability degradation warning) as zero-root default, and Tier B (read-only `/dev/input/event*` via `input` group / small polkit helper) for power users wanting full co-presence parity. Never silently pretend user detection works when it doesn't.
2. **Accessibility Tree Quality & Latency in Electron / Web / Custom Frameworks (Qt, Flutter, Java, Games):**
   * *Risk:* Walking AX/UIA trees on a 40-tab Chrome or VS Code window can stall 1–3 seconds or hang the target app if unbounded.
   * *Mitigation:* Always route browsers/Electron through the **async CDP / Extension bridge** first; enforce strict per-node/per-tree depth & wall-clock timeouts (e.g., 250ms budget with partial-tree return); fall back seamlessly to Visual + `zoom` + OS-native OCR when AX returns `<3` interactive elements.
3. **Background Action Drop-Off in Hardened Apps (macOS / Windows):**
   * *Risk:* Even `AXPerformAction` or UIA `InvokePattern` occasionally returns success while a custom control ignores it (e.g., React custom `div` handlers or Electron menus).
   * *Mitigation:* **Post-action verification** catches 0-AX-diff + 0-pixel-diff immediately and supports automatic/explicit escalation from Tier 2 (background) $\rightarrow$ Tier 3 (foreground lease click).
4. **Windows UIPI (Admin/Elevated Windows) & macOS Code-Signing / Notarization Friction:**
   * *Risk:* On Windows, a standard-privilege daemon cannot inject into elevated windows (Task Manager, installers, Admin PowerShell); on macOS, unsigned binaries lose TCC permissions on every rebuild/update.
   * *Mitigation:* Detect elevated foreground windows explicitly on Windows (`OpenProcessToken` / `GetTokenInformation` integrity level) and report `NOT DONE: target window is elevated (UIPI)` rather than failing silently; budget for Apple Developer ID notarization + Windows Authenticode signing from Phase 1.
5. **Browser Extension / CDP User Friction:**
   * *Risk:* Users won't launch Chrome with `--remote-debugging-port=9222` (which also creates a security risk if bound broadly and breaks normal Chrome profiles on newer Chrome versions that restrict debugging on the default user-data-dir).
   * *Mitigation:* Prefer a **signed Browser Extension communicating via Native Messaging** (works inside the user's normal signed-in Chrome/Firefox profile without special launch flags or open localhost TCP debugging ports, and scopes the agent to a visual dedicated tab group!).

---

## 7. Critique of First-Draft Plan ([PLAN.md](file:///Volumes/Portable%20Mac/computer-use/PLAN.md))

*(Written strictly after completing Sections 1–6 independently.)*

[PLAN.md](file:///Volumes/Portable%20Mac/computer-use/PLAN.md) correctly identifies the existing bugs in [server.py](~/.claude/mcp/mac-computer/server.py) (5 polling instances, unbounded window-title log, stale first report, main-display-only, US keymap, time-based attribution, no AX tree, per-host macOS permissions) and makes the right call on moving to a single per-user daemon. However, compared against the 2025–2026 competitive landscape and the goal of being **measurably better than every existing tool**, it has **10 major flaws and omissions**:

1. **Outdated Competitive Positioning ("Nobody Leads With Co-Presence"):**
   * [PLAN.md](file:///Volumes/Portable%20Mac/computer-use/PLAN.md#L59-L61) claims *"don't compete on 'controls the desktop'. Compete on 'safe to use while you are using your computer'... Nobody in that list leads with this."* (It even admits on [line 49](file:///Volumes/Portable%20Mac/computer-use/PLAN.md#L49) that competitor data was unverified aggregator data.)
   * **What's wrong:** `trycua/cua` (Cua Driver), `munim-computer-use`, and `@agent360/computer-mcp` *all* lead with sharing the desktop with the human via **background execution** (without stealing the cursor/focus), and `computer-mcp` leads with **in-memory capture-time password redaction**. Competing *only* on foreground wait-for-user + `NOT DONE` staleness makes our tool feel strictly *more disruptive and slower* than background-capable competitors whenever the human is active.
2. **Completely Misses the Browser / Electron CDP & Extension Channel:**
   * [PLAN.md](file:///Volumes/Portable%20Mac/computer-use/PLAN.md#L67-L125) never mentions CDP, browser extensions, or Electron DOM handling. Since 40–60% of real computer-use tasks happen in browsers and Electron apps (and OS AX trees for Chromium/Electron are slow/incomplete), omitting a browser bridge guarantees losing to `browser-use`, `Touchpoint`, `munim-computer-use`, and `QwenLM/open-computer-use` on web-heavy workflows.
3. **Zero Strategy for Speed & Token Efficiency (No Batching, No Diffs, No UI-Idle, Still Uses `screencapture` CLI):**
   * [PLAN.md](file:///Volumes/Portable%20Mac/computer-use/PLAN.md#L110-L124) keeps single-action-per-turn MCP tools, bloats the tool surface to ~22+ overlapping tools (increasing per-turn schema token cost), has **no action batching** (missing HCU's biggest speed/cost lever), **no post-action AX structural diffs**, **no visual diff / unchanged-frame suppression**, and **no UI-idle settlement detection** (leaving arbitrary `sleep()` calls).
   * It replaces `lsappinfo` polling with `NSWorkspace` ([line 155](file:///Volumes/Portable%20Mac/computer-use/PLAN.md#L155)), which is good, but never mentions replacing `/usr/sbin/screencapture` CLI subprocesses (150–500ms + temp file I/O) with `ScreenCaptureKit` (15–50ms zero-copy GPU) or DXGI Desktop Duplication.
4. **Misses Capture-Time Screenshot Redaction (Critical Privacy/Safety Hole):**
   * [PLAN.md](file:///Volumes/Portable%20Mac/computer-use/PLAN.md#L32-L34) fixes plaintext window titles in the log file and blocks `type_text` under secure input, **but completely overlooks that `screenshot()` will still capture visible password fields, 2FA tokens, and password-manager windows and transmit them to external LLM APIs**. Any tool claiming to be the safest co-presence computer-use server must implement capture-time in-memory redaction (as `@agent360/computer-mcp` already does).
5. **Technical Inaccuracy on Linux X11 Input Attribution:**
   * [PLAN.md](file:///Volumes/Portable%20Mac/computer-use/PLAN.md#L105) states that Linux X11 has *"no tag field, so track our own injections by time+value — Works well."*
   * **What's wrong:** Time+value correlation is brittle during rapid typing, mouse movement, or remote desktop input. In X11 XInput2 (`XI_Raw*`), events include `sourceid`, and `XTEST` routes through the dedicated `XTEST` virtual slave devices (discoverable via `XIQueryDevice`). Filtering by `sourceid` distinguishes hardware user input from XTEST injection deterministically without fragile time heuristics.
6. **No Multi-Agent Lease / Arbitration Design:**
   * [PLAN.md](file:///Volumes/Portable%20Mac/computer-use/PLAN.md#L95-L97) notes that a shared daemon lets the timeline say *which agent* acted, but stops there. It omits a **Foreground Lease / Window Lock** mechanism—meaning two concurrent agents (e.g., Claude Code and Codex) connecting to the same daemon will still interleave mouse moves, drags, and focus switches and corrupt each other's actions.
7. **Staying in Pure Python Leaves the macOS TCC Permission Bug Unfixed:**
   * [PLAN.md](file:///Volumes/Portable%20Mac/computer-use/PLAN.md#L42-L43) correctly flags that macOS permissions attach to each host app (Terminal, Claude, Codex, Cursor), yet on [lines 180–182](file:///Volumes/Portable%20Mac/computer-use/PLAN.md#L180-L182) recommends staying in Python (`uvx`) and deferring a signed native helper until after v0.3. That guarantees broken onboarding for real macOS users (permissions breaking on every `uv`/Python version bump and needing separate grants per agent) and keeps Python GIL/runloop fragility inside the always-on system daemon.
8. **Missing Accuracy Drivers for Hard Tasks:**
   * [PLAN.md](file:///Volumes/Portable%20Mac/computer-use/PLAN.md) treats adding basic AX tools (`find_elements`, `click_element`) as sufficient for accuracy. It misses **live pre-action element re-validation**, **post-action verify-after-action (0-effect detection)**, **`capture_id` binding**, **window-relative coordinates**, **modal/sheet surfacing**, and **coarse-to-fine grounding/OCR** for dense or non-accessible UIs (like ScreenSpot-Pro apps).
9. **Toy Evaluation Plan Cannot Prove Superiority:**
   * [PLAN.md](file:///Volumes/Portable%20Mac/computer-use/PLAN.md#L143-L146) proposes evaluating on just **6 scripted macOS tasks** (TextEdit write+save, Finder rename, System Settings read, etc.). That proves basic smoke functionality—not that the tool beats Microsoft HCU, Cua Driver, CursorTouch, or Anthropic/OpenAI native tools on hard tasks, speed, or token efficiency. It lacks OSWorld-Verified, OSWorld 2.0, WAA, MacAgentBench, ScreenSpot-Pro, repeatability (`pass^k`), and an automated synthetic-human co-presence suite.
10. **Severely Underestimated Engineering Effort (~10× Too Optimistic) & Uncaught `server.py` Bugs:**
    * [PLAN.md](file:///Volumes/Portable%20Mac/computer-use/PLAN.md#L160-L175) budgets **2–3 days** for core/backend split + daemon + multi-display + layout-aware keys + global hotkey, **2–3 days** for macOS AX, **3–5 days** for the entire Windows backend (UIA + LL hooks + DPI + UAC), and **4–6 days** for Linux X11 + Wayland (`libei`/portal + AT-SPI)—~2.5 weeks total! In practice, cross-OS accessibility, COM threading, DPI scaling, Electron quirks, Wayland compositor fragmentation, and code-signing take **4–6 months**, not 15 days.
    * It also misses concrete bugs already sitting in [server.py](~/.claude/mcp/mac-computer/server.py): `_keypress(0, 0, ch)` ([line 485](~/.claude/mcp/mac-computer/server.py#L485)) sending keycode `0` (`'a'`) and Python `len(char)` instead of UTF-16 code-unit length (breaking emoji/non-BMP Unicode); unescaped AppleScript string interpolation in `_notify` ([line 169](~/.claude/mcp/mac-computer/server.py#L169)); and top-left hot-corner `(x <= 3 and y <= 3)` ([line 192](~/.claude/mcp/mac-computer/server.py#L192)) breaking on multi-monitor layouts with negative coordinates.

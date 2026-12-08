# Brief: plan the best open-source computer-use tool

You are one of three independent planners (different models). Your plans will be compared and merged.
Work independently and be concrete. Disagree with anything below if you have evidence.

## Goal
Turn an existing macOS-only computer-use MCP server into an open-source tool (repo:
github.com/BHAWESHBHASKAR/computer-use) that is **measurably better than every existing computer-use tool** on:
1. **Accuracy on difficult tasks** (multi-app workflows, dense/small UIs, dialogs, drag-drop, long-horizon tasks, recovery from errors)
2. **Speed** (wall-clock per task, latency per action)
3. **Efficiency** (tokens/images sent to the model per task, number of steps)
4. **Reliability** (same task succeeds run after run; no flaky clicks; graceful degradation)
5. **Safety while the human uses the same computer** (its current differentiator)
6. **All OSes** (macOS, Windows, Linux X11 + Wayland) and **any agent** (Claude Code, Codex, Antigravity, Gemini CLI, Cursor, any MCP client, and raw API loops)

## The existing code (read it fully)
`~/.claude/mcp/mac-computer/server.py`: Python, 538 lines, FastMCP stdio, pyobjc.
Tools: screenshot, zoom, click, move_mouse, drag, scroll, key, type_text, open_app, get_context, wait_for_user, wait.
Key ideas: stamps every injected event with a magic value and runs a listen-only event tap, so it can tell
user input apart from agent input; "Since last step" timeline in every result; refuses coordinate actions if the
user acted or the window changed since the last screenshot; waits while the user is typing; `expect_app` guard;
top-left-corner pause; secure-input and lock-screen detection.

Problems already found: 5 server instances running at once (one per agent session, never shared), each polling
`lsappinfo` 4x/s; unbounded log containing all window titles (privacy); main display only; US key map only;
time-window-based attribution; no accessibility tree (pixels only); macOS permissions attach to each host app.

## Competitors to evaluate (verify on their GitHub/docs; don't trust aggregators)
Microsoft Hybrid Computer Use (HCU), trycua/cua (Cua Driver), Open Computer Use, CursorTouch Windows-MCP and
MacOS-MCP, Touchpoint, computer-mcp, munim-computer-use, UI-TARS desktop, OpenAI Codex built-in computer use,
Anthropic computer-use tool, Gemini computer use, browser-use (for the browser-heavy share of tasks).
For each: architecture (pixels vs accessibility vs code), OSes, published benchmark numbers (OSWorld,
OSWorld-Verified, WindowsAgentArena, ScreenSpot-Pro, AndroidWorld etc.), speed claims, known weaknesses.

## What to produce
Write your answer as markdown with these sections:
1. **Competitor table**: what each does best and worst, with sources (URLs).
2. **What wins on accuracy for hard tasks**: concrete techniques (e.g. accessibility + vision hybrid,
   set-of-marks, element IDs, verify-after-action, grounding model, zoom, OCR, app-specific scripting,
   window-relative coordinates, waiting for UI idle instead of sleeps...). Rank by expected impact.
3. **What wins on speed and token efficiency**: e.g. diff screenshots, downscaling policy, text-only state,
   batching actions, caching trees, daemon architecture. Give numbers where you can.
4. **Architecture**: modules, OS backends, how user-vs-agent input detection works per OS, the MCP tool surface
   (names + params), and how it serves any agent.
5. **Benchmark plan**: exactly how we prove "better than all of them": which public benchmarks, which custom
   co-presence tests, which agents x models, metrics, how to run competitors on the same tasks fairly.
6. **Phased roadmap** with effort estimates and the riskiest unknowns.
7. **Critique**: AFTER writing your own plan, read `/Volumes/Portable Mac/computer-use/PLAN.md` (the first-draft
   plan) and list what it gets wrong or misses.

## Rules
- Read-only. Do NOT edit or create files except your own output if your harness requires it.
- Do NOT use any computer-use / screen-control / browser-control tool on this Mac (the user is using it).
  Reading files and web search are fine.
- Cite sources for factual claims about competitors and benchmarks. Mark guesses as guesses.

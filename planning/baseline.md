# Baseline: current mac-computer server (measured 2026-12-08, this Mac, 1920x1080 display, arm64, macOS 27.3)

| Metric | Value | Note |
|---|---|---|
| Screenshot tool path (screencapture subprocess → PNG → resize → JPEG) | **~159 ms** median | |
| Same capture in-process (`CGWindowListCreateImage`) | **~16 ms** median | ~10x faster possible |
| Screenshot payload | 1440x810 JPEG q75, ~160 KB | |
| Image tokens per screenshot (w·h/750 estimate) | **~1,555** | Paid on every step, since coordinate actions require a fresh screenshot |
| Fixed post-action sleep | 350 ms | Every action, whether the UI changed or not |
| Typing speed | ~8 ms/char + per-key events | 1,000 chars ≈ 8–10 s |
| Front-app poll (`lsappinfo` subprocess) | ~14 ms each, 4/s per instance | 5 instances running → ~20 spawns/s, ~0.3 s CPU/s total |
| Concurrent instances on this Mac | 5 (oldest 3+ days) | One per agent session |
| Log size | 8.4 MB, 134k lines, unbounded | Records window titles |

Lowest-hanging speed wins: in-process capture, UI-idle waits instead of fixed sleeps, one shared daemon,
event-driven front-app tracking, text/AX state instead of screenshots when possible.

## After Phase 0 (measured 2026-12-08, same Mac)

| Metric | Before | After |
|---|---|---|
| Screenshot, full MCP round trip (capture + resize + JPEG + transport) | ~159 ms capture alone | **~44 ms** round trip |
| Front-app polling | `lsappinfo` subprocess 4×/s per instance | In-process NSWorkspace; one `lsappinfo` check only right before/during an action |
| Per-instance cost (5 sessions → 5 instances) | ~4 subprocesses/s each | no polling subprocesses; exits when its session ends (verified) |
| Log | 8.4 MB, unbounded, all window titles | off by default; opt-in log rotates at 1 MB and redacts titles |
| Unit tests | 0 | 28 passing |

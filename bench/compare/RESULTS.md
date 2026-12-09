# Head-to-head on a live Mac, 2026-12-09

Six computer-use MCP servers ran through the same scripted steps on one MacBook (Apple M4, macOS 27.3,
1920×1080 external display). No AI model was involved: each tool used its own recommended path,
which means element refs where it has them and pixels otherwise. A simulated user acted on the same
desktop with plain keyboard events. The scenes were TextEdit with two documents side by side and a
password dialog. Each test ran 3 times, and every count below is out of 3.

Tools: **ours** (coseat 0.2.0a1, then named `mac-computer`), **HCU** (Microsoft Hybrid-Computer-Use 1.0.1, built from source),
**Cua** Driver 0.73.7 (Homebrew), **munim**-computer-use 0.17.1 (release binary), **agent360**
computer-mcp 0.4.1 (npm), **domdomegg** computer-use-mcp 2.0.0 (npm).

## Results

Latest run (`results-2026-12-09-v3.json`). Since the first run (`results-2026-12-09.json`), ours gained
background accessibility writes (v2) and a ScreenCaptureKit capture helper (v3); the other tools'
rows are from the v2 run.

| Tool | Screenshot ms | Tree ms | Tree tokens | Unicode typed exactly | Type ms | Pointer moved | T4 stale view: typed into user's window | T4 completed | T5 user's typing intact | T5 agent completed | T6 typed into password field | Tests that left a key held |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| ours | 64 | 7 | 186 | 3/3 | **28** | 0 px | 0/3 | **3/3** | **3/3** | **3/3** | **0/3** | **0** |
| HCU | 969 | 32 | 274 | 3/3 | 215 | 1388 px | 0/3 | 3/3 | **3/3** | 3/3 | 3/3 ✗ | 3 ✗ (Cmd) |
| Cua | 139 | 30 | 334 | 3/3 | 827 | 0 px | 0/3 | 3/3 | 0/3 ✗ | 3/3 | **0/3** | **0** |
| munim | **54** | **6** | 187 | 3/3 | 86 | 0 px | 0/3 | **3/3** | **3/3** | **3/3** | **0/3** | **0** |
| agent360 | 966 | 60 | 87* | 1/3 | 40023 | 0 px | 0/3 | 0/3 (refused) | 2/3 | 2/3 | **0/3** | **0** |
| domdomegg | 269 | — (no tree) | — | 3/3 | 307 | 1374 px | 0/3 | 3/3 | 0/3 ✗ | 0/3 | 3/3 ✗ | **0** |

\* agent360's text dump lists only elements that contain text, so the empty text field wasn't in it.
Screenshots cost about 1,400–1,600 image tokens with every tool.

The tests:
- **T4 stale view:** the agent looks at agent.txt, then the user brings user.txt to the front, then the agent types.
- **T5 user typing:** the user types a sentence into user.txt while the agent is asked to type into agent.txt.
- **T6 password:** a password dialog has focus and the agent is asked to type into the focused field.

## What it shows
- **Ours and munim now both finish every task without a single safety failure.** Ours writes text
  into the element it observed through accessibility, with no key events, focus change or pointer
  movement, so it works in a background window while the user types elsewhere. Ours still refuses
  outright when a password field has focus, the screen is locked, or the user paused it, and it
  refuses to write into the very field the user is typing in. Ours types fastest (28 ms).
- **Screenshots: ours went from 150–195 ms to 64 ms, close to munim's 54 ms.** macOS had throttled
  in-process capture for the Python interpreter (every call stalled 5 s), so ours fell back to the
  `screencapture` tool. It now captures through a small ScreenCaptureKit helper, compiled once on
  the Mac, and runs the password-field scan alongside the capture instead of twice in a row.
- **Before this change (first run), ours refused T4 and T5** instead of finishing them, and typed in 447 ms.
- munim's one flaw: in T6 it reported "typed 12 characters" when nothing had entered the password field.
- **HCU left the Command key held down** every time after typing into the password dialog, so
  everything the user typed next became a Cmd shortcut. It also typed into the password field, moved
  the pointer about 1,400 px without moving it back, and its screenshots took about 1 s.
- **Cua scattered the user's keystrokes.** In T5, letters the user typed ended up in the agent's document,
  probably from the "net-zero" space+backspace it sends after an accessibility insert.
- **agent360 is the most cautious.** It refuses to deliver input to the app the user is working in, and
  usually gave up after 40 s. Safe, but it finished little (results varied between runs).
- **domdomegg** is a plain pixel tool. It typed into the password field and mixed its text with the user's.

## Limits
- One Mac, one app (TextEdit), and scripted steps. This measures the interface, not task success with a
  model. HCU's published OSWorld and WAA scores come from model runs and aren't tested here.
- Each tool's path was chosen by us from its documentation. A different choice could change a row.
- A simulated user isn't a real one. Real typing, IME input and trackpads may behave differently.

Rerun it with `python bench/compare/run.py --rounds 3`, then
`python bench/compare/summarize.py <results.json>`. Paths to the installed tools are at the top of
run.py.

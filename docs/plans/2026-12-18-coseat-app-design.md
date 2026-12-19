# coseat app: design

Date: 2026-12-18. Status: approved for build.

## Goal

A desktop app that teaches you any app by voice: you ask out loud, it looks at your screen,
circles where to click, and talks you through it with a natural, emotional voice. It is the
open alternative to OpenAI Skydive, built where Skydive is weak:

| Skydive | coseat app |
|---|---|
| Talks back only in on-screen text | Speaks, with emotion (chuckle, sigh) |
| Custom instructions only | Memory of you, your apps, what it taught you |
| GPT only, Pro plans ($100+/month) | Uses the agent you already have: Claude Code, Codex, Antigravity |
| macOS 26 only | macOS first, then Windows and Linux |
| Streams your screen to the cloud | Screen reading, speech and voice run on your machine |

## Decisions

- **Brain:** the user's own agent CLI, kept running as one long session.
- **First focus:** teaching ("show me how"), not doing tasks for you.
- **Language:** English first.
- **Voice:** Chatterbox Turbo, 4-bit ONNX (`ResembleAI/chatterbox-turbo-ONNX`, q4, 0.72 GB,
  MIT). Chosen by listening against Kokoro, Pocket TTS, Soprano, MOSS Nano and Kitten.
  CPU only: 1.5x real time on 4 cores, 2.1 GB RAM (M4).
- **Ears:** Hex's local API when Hex runs; else built-in Parakeet.
- **Framework:** Rune (`anomalyco/rune`, MIT, Rust, GPU-native), the framework Hex uses.
- **Core:** coseat's Python core stays the MCP connector for now; it moves into this Rust app
  piece by piece once the app works.

## Architecture

One Rust process, `coseat-app`, with these parts:

1. **Shell:** menu-bar icon, global hotkey (hold to talk), status pill (listening, thinking,
   speaking). Esc twice stops everything.
2. **Ears:** Hex local transcription API, else built-in Parakeet.
3. **Brain runner:** one long-lived session of the chosen agent, given two MCP servers:
   `coseat` (screen and accessibility) and `coseat-teach`, served by this app:
   - `point_at(ref | x,y, label?)`: circle an element.
   - `draw(kind, from, to)`: arrow or box.
   - `say(text)`: speak; Chatterbox tags such as `[chuckle]` and `[sigh]` allowed.
   - `clear()`: remove drawings.
4. **Mouth** (`crates/voice`): Chatterbox through ONNX Runtime (`ort`), sentence by sentence so
   speech starts before the answer is finished. Model downloaded on first run, unloaded after
   idle minutes.
5. **Overlay:** transparent, click-through, always-on-top window per display, drawing what
   `point_at` and `draw` ask for.
6. **Memory:** local SQLite: facts about the user, their apps, lessons given. Relevant rows go
   into each question. The user can list and delete everything.

Flow: hotkey → ears → text → brain (`see`, then `point_at` + `say`) → overlay + mouth.

## Voice identity

Chatterbox clones a voice from a short reference clip. The shipped clip must be one we have
rights to (the model's default voice, or a recording made for coseat). Speaker embeddings are
computed once at install and cached, so the speech encoder is not loaded at run time.

## Resource rules

- Idle: no model in memory, no polling, near 0% CPU.
- Voice loads on first use; unloads after 5 idle minutes.
- GPU when present, CPU otherwise; never more than 4 threads.
- Screenshots never written to disk.

## Errors

- Agent CLI missing or signed out: say so in the pill, with the one command that fixes it.
- Voice model missing or failed: fall back to the system voice and tell the user.
- Hex missing: built-in Parakeet.
- Screen permission missing: open the right System Settings pane; never act blind.

## Testing

- Voice: a round-trip test (text → audio → transcription with Hex) whose word errors must stay
  under a threshold.
- App: Rune's headless mode renders the pill and settings to PNG for checks.
- End to end: a scripted "how do I…" question against a fixture app.

## Status (2026-12-19)

Built and checked end to end on macOS: shell, voice (Apple GPU through MLX, CPU ONNX fallback,
the system voice if both fail), ears (Hex's local Parakeet through `hex transcribe`), brain
(Claude Code or Antigravity as one long session over stdin, Codex per question with
`exec resume`), `coseat-teach` (point_at, clear, remember, forget, memories) relayed over an
owner-only Unix socket, the pointer overlay, SQLite memory, Seat the mascot, text answers,
Esc to stop, a settings window, `coseat ctl`, and a signed `coseat.app`
(`scripts/macos/bundle.sh`). User guide: [docs/app.md](../app.md). The agent may only look and
point. Not yet: built-in speech to text when Hex is missing, arrows and boxes, Windows and Linux.

## Build order

1. Voice crate: Chatterbox speaking from Rust.
2. Rune shell: menu-bar icon, hotkey, pill.
3. Overlay.
4. Brain runner + `coseat-teach` MCP server.
5. Ears via Hex, then built-in Parakeet.
6. Memory.
7. Move coseat's Python core into Rust.

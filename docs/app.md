# coseat app (macOS, alpha)

A menu-bar app that teaches you whatever is on your screen. Ask out loud; Seat, coseat's
mascot, looks at your screen, circles where to click, and talks you through it one step at a
time. It also does plain dictation. Speech, the voice and screen reading run on your Mac. The
thinking is done by the agent you already use: Claude Code, Codex or Antigravity.

## Install

You need Rust, [uv](https://docs.astral.sh/uv/), the Hex app (with its `hex` command) for
speech to text, coseat's screen reader (`uv tool install git+https://github.com/BHAWESHBHASKAR/coseat`)
and at least one agent CLI (`claude`, `codex` or `agy`), signed in.

```bash
scripts/macos/bundle.sh --install
```

This builds `dist/coseat.app`, signs it with your Developer ID if you have one (ad hoc
otherwise), and copies it to /Applications. To keep the voice model on another disk, set
`COSEAT_MODELS=/path/to/models` when you run the script; the app remembers it.

The first time, macOS asks for the microphone. Then allow coseat in System Settings ›
Privacy & Security under **Accessibility** (dictation types for you) and **Input Monitoring**
(the double-tap shortcuts). Settings… in coseat's menu shows what is still missing, with a
button for each.

## Use

| Shortcut | What it does |
|---|---|
| ⌘⌘ (double-tap Command, hold) | Seat appears and listens. Let go to send. Tap twice quickly for hands-free: it sends after 1.3 s of quiet. Double-tap again to stop it. |
| ⌥⌥ (double-tap Option, hold) | Dictation: what you say is typed where your cursor is. Turn it off in Settings if Hex uses the same keys. |
| ⌃⌥Space (hold) | Ask without Seat. |
| Esc | Stops coseat while it listens, thinks, talks or points. The rest of the time Esc belongs to your apps. |

Click Seat to talk. Hover it for **Voice / Text** (spoken answers, or a card in the middle of
the screen) and **✕**.

**Settings…** (menu bar) picks the agent, voice or text, opening at login and the ⌥⌥ shortcut,
checks what coseat needs, and lists what it remembers about you, with Forget buttons.

## Scripting

While the app runs, `coseat ctl <command>` drives it, for example:

```bash
/Applications/coseat.app/Contents/MacOS/coseat ctl ask how do I share this file
```

Commands: `ask <question>`, `say <text>`, `point x y w h [label]`, `clear`, `open`, `close`,
`mode voice|text`, `agent claude|codex|antigravity`, `settings`, `listen`, `dictate`, `stop`,
`quit`. `coseat memory [forget N | clear]` lists or deletes memories.

## How it works

- **Ears:** the microphone is recorded only while a shortcut is held (or until you go quiet), and
  transcribed by Hex's local model. Nothing is kept.
- **Brain:** one long session of your agent, limited to looking: coseat's `see`, `screenshot`,
  `zoom` and `get_context`, plus `point_at`, `clear` and memory tools. It never clicks or types.
  Antigravity can't be given tools for one session, so it points and remembers with tags in its
  reply, which coseat acts on and never reads aloud.
- **Voice:** Chatterbox Turbo, on the Mac's GPU through MLX (CPU through ONNX Runtime elsewhere),
  streamed sentence by sentence: speech starts about 0.6 s after the first sentence is written.
  If it can't start, coseat uses the Mac's own voice. `COSEAT_VOICE_ENGINE=system` picks that.
- **Memory:** a local SQLite file in `~/Library/Application Support/coseat`.
- **Idle:** no model in memory, near 0% CPU. The voice unloads after 5 idle minutes, the agent
  after 10.

## Not yet

- Speech to text without Hex.
- Windows and Linux builds (the code is written to port; only macOS is built and tested).
- Drawing arrows and boxes; only the ring and label for now.

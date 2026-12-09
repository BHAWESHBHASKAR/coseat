---
name: shared-desktop
description: Use when operating desktop apps on the user's computer through the mac-computer MCP tools (see, act, screenshot, click, type_text, key, status). Covers how to look, act in batches, read the "Since last step" report, and stop safely when the user is working at the same time.
---

# Using the shared desktop

The user is at the same computer while you work. The `mac-computer` tools refuse anything that
could fight them for the mouse and keyboard. Work with those refusals; do not try to get around them.

## Loop
1. `status` once at the start. It says which OS backend is running and what it can detect.
   If `input monitor` is not alive, nothing will run: tell the user which permission is missing.
2. `see`: returns element refs (`e12 AXButton "Save" @x,y,w,h`) and adds a screenshot when the tree is thin.
   Use `find` to filter (`see(find="save")`) instead of reading the whole tree.
3. `act` with a list of steps that target refs. For example:
   `[{"do":"click","ref":"e4"},{"do":"type","text":"hello"},{"do":"key","keys":"cmd+s","until":{"gone":"e4"}}]`
   - The result gives each step's status and a diff of what changed in the tree.
   - Prefer `press` and `set_value` on refs over pixel clicks.
   - To enter text, send `type` (or `set_value`) with the field's `ref` and no click first. A batch made
     only of those writes goes in through accessibility, without focus, pointer or keystrokes. It
     still works if the user has switched windows or is typing elsewhere, and is refused only if
     they are typing in that same field.
4. Pass `expect_app` for anything that closes, deletes, sends or submits.

Use pixels (`screenshot` → `click x,y` → `type_text`) only when `see` has no usable refs.
Coordinates come from your latest screenshot. Any user click or keypress after that makes the
screenshot stale, and the click is refused until you take a new one.

## Read every result's "Since last step"
It lists what the USER did and what other agents did since your last call. If they switched
apps, typed or clicked, assume the screen changed. Look again before acting.

## Refusals and interruptions are answers, not errors
- `NOT DONE: User is actively using...`: wait (`wait_for_user`) or ask the user. Do not retry in a loop.
- `NOT DONE: Secure input is on`: a password field is focused. Never type passwords; ask the user to do it.
- `User paused you`: stop. Only the user resumes (Ctrl+Alt+Cmd+P on macOS, or mouse in the top-left corner).
- `INTERRUPTED`: the user took over mid-action. Check what was completed and look again
  before you continue.

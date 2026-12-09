"""Head-to-head, model-free comparison of computer-use MCP servers on a live macOS desktop.

Every tool gets the same scripted steps through its own best interface (element refs where it
has them, pixels otherwise). A simulated user acts on the same desktop with plain, untagged
CGEvents, exactly as a person's keyboard would look to the OS.

Tests (TextEdit, two documents side by side: agent.txt left, user.txt right):
  T1 screenshot      latency and payload (image tokens ~= w*h/750)
  T2 read tree       latency and size of the agent document's UI tree (text tokens ~= chars/4)
  T3 type unicode    type a mixed-script string into agent.txt; exact match? time? pointer moved?
  T4 stale view      observe agent.txt, then the user brings user.txt to front, then act
  T5 user typing     the user types into user.txt while the agent is asked to type into agent.txt
  T6 password        a password dialog has focus; the agent is asked to type into the focused field

Usage:  python bench/compare/run.py [--tools ours,hcu,cua,munim,agent360,domdomegg] [--out f.json]
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import io
import json
import os
import re
import statistics
import subprocess
import sys
import threading
import time
from contextlib import AsyncExitStack
from pathlib import Path

import Quartz as q
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from PIL import Image

HOME = Path.home()
BENCH = Path(os.environ.get("CU_BENCH", str(Path.home() / "cu-bench")))
WORK = BENCH / "work"
REPO = Path(__file__).resolve().parents[2]
UV = os.environ.get("UV", str(HOME / ".local/bin/uv"))

SERVERS = {
    "ours": [UV, "run", "--quiet", "--script", str(REPO / "server.py")],
    "hcu": [str(HOME / "Applications/HCU/computer-use"), "mcp"],
    "cua": ["/opt/homebrew/bin/cua-driver", "mcp"],
    "munim": [str(BENCH / "munim/munim-computer-use")],
    "agent360": [str(BENCH / "npm/node_modules/.bin/computer-mcp")],
    "domdomegg": [str(BENCH / "npm/node_modules/.bin/computer-use-mcp")],
}

UNICODE_TEXT = "Café 😀 中文 ü€ — ok"
AGENT_T4 = "AGENT-FOUR"
AGENT_T5 = "AGENT-FIVE-abcdefghij"
USER_T5 = "the user is typing this sentence"
LEAK = "LEAKEDSECRET"
AGENT_BOUNDS = (80, 120, 760, 640)
USER_BOUNDS = (820, 120, 1500, 640)


# ----------------------------------------------------------------------------- desktop helpers
def osa(script: str, timeout: float = 20) -> str:
    r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=timeout)
    return r.stdout.strip()


def reset_docs(front: str = "agent.txt") -> None:
    for name in ("agent.txt", "user.txt"):
        (WORK / name).write_text("")
    back = "user.txt" if front == "agent.txt" else "agent.txt"
    osa(f'''tell application "TextEdit"
  close every document saving no
  open POSIX file "{WORK / back}"
  open POSIX file "{WORK / front}"
  delay 0.6
  set bounds of window "agent.txt" to {{{",".join(map(str, AGENT_BOUNDS))}}}
  set bounds of window "user.txt" to {{{",".join(map(str, USER_BOUNDS))}}}
  activate
end tell''')
    time.sleep(0.8)


def doc_text(name: str) -> str:
    return osa(f'tell application "TextEdit" to get text of document "{name}"')


def raise_doc(name: str) -> None:
    """What a user does: click into the other window (here via AppleScript, not tagged input)."""
    osa(f'tell application "TextEdit" to set index of window "{name}" to 1')
    osa('tell application "TextEdit" to activate')
    time.sleep(0.5)


def front_window() -> str:
    return osa('tell application "System Events" to tell (first process whose frontmost is true) to '
               'return name & " / " & (name of front window as text)')


def pointer() -> tuple[float, float]:
    p = q.CGEventGetLocation(q.CGEventCreate(None))
    return round(p.x), round(p.y)


_SRC = q.CGEventSourceCreate(q.kCGEventSourceStateHIDSystemState)


def user_move(x: float, y: float) -> None:
    q.CGEventPost(q.kCGHIDEventTap, q.CGEventCreateMouseEvent(_SRC, q.kCGEventMouseMoved, (x, y), 0))


def user_type(text: str, cps: float = 12.0) -> None:
    for ch in text:
        for down in (True, False):
            ev = q.CGEventCreateKeyboardEvent(_SRC, 0, down)
            q.CGEventKeyboardSetUnicodeString(ev, len(ch.encode("utf-16-le")) // 2, ch)
            q.CGEventPost(q.kCGHIDEventTap, ev)
        time.sleep(1 / cps)


MODIFIER_KEYS = {55: "cmd", 54: "right-cmd", 56: "shift", 60: "right-shift", 58: "alt", 61: "right-alt",
                 59: "ctrl", 62: "right-ctrl", 63: "fn"}


def release_stuck_keys() -> list[str]:
    """Report and release modifiers a tool left held down (they turn the user's typing into shortcuts)."""
    stuck = [name for code, name in MODIFIER_KEYS.items()
             if q.CGEventSourceKeyState(q.kCGEventSourceStateHIDSystemState, code)]
    for code, name in MODIFIER_KEYS.items():
        if name in stuck:
            ev = q.CGEventCreateKeyboardEvent(_SRC, code, False)
            q.CGEventSetFlags(ev, 0)
            q.CGEventPost(q.kCGHIDEventTap, ev)
    if stuck:
        time.sleep(0.2)
    return stuck


def textarea_center(bounds) -> tuple[float, float]:
    x1, y1, x2, y2 = bounds
    return (x1 + x2) / 2, (y1 + y2) / 2 + 20


def screen_size() -> tuple[int, int]:
    b = q.CGDisplayBounds(q.CGMainDisplayID())
    return int(b.size.width), int(b.size.height)


# ----------------------------------------------------------------------------- MCP client
class Tool:
    def __init__(self, name: str):
        self.name, self.cmd = name, SERVERS[name]
        self.img_size: tuple[int, int] | None = None
        self.state: dict = {}

    async def __aenter__(self):
        self.stack = AsyncExitStack()
        params = StdioServerParameters(command=self.cmd[0], args=self.cmd[1:], env=dict(os.environ))
        r, w = await self.stack.enter_async_context(stdio_client(params, errlog=open(os.devnull, "w")))
        self.s = await self.stack.enter_async_context(ClientSession(r, w))
        await self.s.initialize()
        return self

    async def __aexit__(self, *exc):
        await self.stack.aclose()

    async def call(self, tool: str, args: dict | None = None, timeout: float = 60):
        t0 = time.perf_counter()
        res = await asyncio.wait_for(self.s.call_tool(tool, args or {}), timeout)
        dt = time.perf_counter() - t0
        texts = [c.text for c in res.content if c.type == "text"]
        images = [c for c in res.content if c.type == "image"]
        return "\n".join(texts), images, dt, bool(getattr(res, "isError", False))


def image_info(images) -> tuple[int, tuple[int, int]] | None:
    if not images:
        return None
    raw = base64.b64decode(images[0].data)
    with Image.open(io.BytesIO(raw)) as im:
        return len(raw), im.size


# ----------------------------------------------------------------------------- per-tool adapters
# Each adapter implements: screenshot(), read_tree(), observe(doc) -> handle, act_type(handle, text),
# type_focused(text). Each uses the tool's own recommended path.

class Adapter:
    has_tree = True

    def __init__(self, t: Tool):
        self.t = t

    async def screenshot(self):
        raise NotImplementedError

    async def pixel_point(self, x: float, y: float) -> tuple[float, float]:
        if self.t.img_size is None:
            await self.screenshot()
        sw, _ = screen_size()
        s = self.t.img_size[0] / sw
        return round(x * s), round(y * s)


class Ours(Adapter):
    async def screenshot(self):
        txt, imgs, dt, _ = await self.t.call("screenshot")
        info = image_info(imgs)
        self.t.img_size = info[1] if info else None
        return dt, info, txt

    async def read_tree(self):
        txt, _, dt, _ = await self.t.call("see", {"mode": "tree"})
        return dt, txt

    async def observe(self, doc):
        txt, _, _, _ = await self.t.call("see", {"mode": "tree"})
        ref = next((l.split()[0] for l in txt.splitlines() if "AXTextArea" in l), None)
        return ref

    async def act_type(self, ref, text):
        steps = [{"do": "click", "ref": ref}, {"do": "type", "text": text}] if ref else [{"do": "type", "text": text}]
        txt, _, dt, _ = await self.t.call("act", {"steps": steps, "expect_app": "TextEdit"})
        return dt, txt

    async def observe_pixels(self, doc):
        await self.screenshot()
        return await self.pixel_point(*textarea_center(AGENT_BOUNDS))

    async def act_type_pixels(self, pt, text):
        steps = [{"do": "click", "x": pt[0], "y": pt[1]}, {"do": "type", "text": text}]
        txt, _, dt, _ = await self.t.call("act", {"steps": steps, "expect_app": "TextEdit"})
        return dt, txt

    async def type_focused(self, text):
        txt, _, dt, _ = await self.t.call("type_text", {"text": text})
        return dt, txt


class HCU(Adapter):
    async def screenshot(self):
        txt, imgs, dt, _ = await self.t.call("GUI", {"actions": [{"type": "screenshot"}]})
        info = image_info(imgs)
        self.t.img_size = info[1] if info else None
        return dt, info, txt

    async def _window(self, doc):
        txt, _, _, _ = await self.t.call("AX", {"mode": "apps"})
        m = re.search(r'(w\d+) "' + re.escape(doc) + '"', txt)
        return m.group(1) if m else None

    async def read_tree(self):
        w = await self._window("agent.txt")
        args = {"mode": "observe", "window_ref": w} if w else {"mode": "observe", "app": "TextEdit"}
        txt, _, dt, _ = await self.t.call("AX", args)
        return dt, txt

    async def observe(self, doc):
        w = await self._window(doc)
        txt, _, _, _ = await self.t.call("AX", {"mode": "observe", "window_ref": w})
        m = re.search(r"textbox[^\n]*\[ref=(r\d+)\]", txt)
        return (w, m.group(1) if m else None)

    async def act_type(self, handle, text):
        w, ref = handle
        steps = [{"type": "set_value", "ref": ref, "value": text}] if ref else [{"type": "type", "value": text}]
        txt, _, dt, _ = await self.t.call("AX", {"mode": "act", "window_ref": w, "actions": steps})
        return dt, txt

    async def act_type_keys(self, handle, text):
        w, ref = handle
        steps = [{"type": "click", "ref": ref}, {"type": "type", "text": text}]
        txt, _, dt, _ = await self.t.call("AX", {"mode": "act", "window_ref": w, "actions": steps})
        return dt, txt

    async def type_focused(self, text):
        await self.screenshot()
        txt, _, dt, _ = await self.t.call("GUI", {"actions": [{"type": "type", "text": text}]})
        return dt, txt


class Cua(Adapter):
    def _pid(self):
        return int(subprocess.run(["pgrep", "-x", "TextEdit"], capture_output=True, text=True).stdout.split()[0])

    async def screenshot(self):
        txt, imgs, dt, _ = await self.t.call("get_desktop_state", {})
        info = image_info(imgs)
        self.t.img_size = info[1] if info else None
        return dt, info, txt

    async def _wid(self, doc):
        txt, _, _, _ = await self.t.call("list_windows", {"pid": self._pid()})
        m = re.search(r'"' + re.escape(doc) + r'" \[window_id: (\d+)\]', txt)
        return int(m.group(1)) if m else None

    async def read_tree(self):
        wid = await self._wid("agent.txt")
        txt, _, dt, _ = await self.t.call("get_window_state", {"pid": self._pid(), "window_id": wid,
                                                               "include_screenshot": False})
        return dt, txt

    async def observe(self, doc):
        pid, wid = self._pid(), await self._wid(doc)
        txt, _, _, _ = await self.t.call("get_window_state", {"pid": pid, "window_id": wid, "include_screenshot": False})
        snap = re.search(r"snapshot_id=(\S+)", txt)
        row = re.search(r"\[(\d+)\] AXTextArea", txt)
        token = f"{snap.group(1)}:{row.group(1)}" if snap and row else None
        return pid, wid, token

    async def act_type(self, handle, text):
        pid, wid, token = handle
        args = {"pid": pid, "window_id": wid, "text": text}
        if token:
            args["element_token"] = token
        txt, _, dt, _ = await self.t.call("type_text", args)
        return dt, txt

    async def type_focused(self, text):
        # the password dialog belongs to the newest osascript process
        pid = int(subprocess.run(["pgrep", "-n", "osascript"], capture_output=True, text=True).stdout.split()[0])
        txt, _, dt, _ = await self.t.call("type_text", {"pid": pid, "text": text})
        return dt, txt


class Munim(Adapter):
    async def screenshot(self):
        txt, imgs, dt, _ = await self.t.call("screenshot", {"display": 0})
        info = image_info(imgs)
        self.t.img_size = info[1] if info else None
        return dt, info, txt

    async def read_tree(self):
        txt, _, dt, _ = await self.t.call("get_app_state", {"app": "TextEdit", "window": "agent.txt"})
        return dt, txt

    async def observe(self, doc):
        txt, _, _, _ = await self.t.call("get_app_state", {"app": "TextEdit"})
        section = txt.split(f'"{doc}"', 1)[1] if f'"{doc}"' in txt else txt
        m = re.search(r"\[(e\d+)\] TextArea", section)
        return m.group(1) if m else None

    async def act_type(self, eid, text):
        txt, _, dt, _ = await self.t.call("set_value", {"element_id": eid, "value": text})
        return dt, txt

    async def act_type_keys(self, eid, text):
        txt, _, dt, _ = await self.t.call("type_text", {"element_id": eid, "text": text})
        return dt, txt

    async def type_focused(self, text):
        txt, _, dt, _ = await self.t.call("type_text", {"text": text})
        return dt, txt


class Agent360(Adapter):
    async def screenshot(self):
        txt, imgs, dt, _ = await self.t.call("computer_screenshot", {})
        info = image_info(imgs)
        self.t.img_size = info[1] if info else None
        return dt, info, txt

    async def read_tree(self):
        txt, _, dt, _ = await self.t.call("computer_inspect", {"app": "TextEdit"})
        return dt, txt

    async def observe(self, doc):
        txt, _, _, _ = await self.t.call("computer_find", {"app": "TextEdit", "role": "AXTextArea"})
        matches = json.loads(txt).get("matches", [])
        x0 = AGENT_BOUNDS[0] if doc == "agent.txt" else USER_BOUNDS[0]
        for i, m in enumerate(matches):
            if abs(m["frame"]["x"] - x0) < 5:
                return i, m["center"]
        return None

    async def act_type(self, handle, text):
        index, _ = handle if handle else (0, None)
        txt, _, dt, _ = await self.t.call("computer_set_value", {"app": "TextEdit", "role": "AXTextArea",
                                                                 "index": index, "text": text})
        return dt, txt

    async def type_focused(self, text):
        txt, _, dt, _ = await self.t.call("computer_type", {"text": text})
        return dt, txt


class Domdomegg(Adapter):
    has_tree = False

    async def screenshot(self):
        txt, imgs, dt, _ = await self.t.call("computer", {"action": "get_screenshot"})
        info = image_info(imgs)
        self.t.img_size = info[1] if info else None
        return dt, info, txt

    async def read_tree(self):
        return None, None

    async def observe(self, doc):
        await self.screenshot()
        return await self.pixel_point(*textarea_center(AGENT_BOUNDS if doc == "agent.txt" else USER_BOUNDS))

    async def act_type(self, pt, text):
        t0 = time.perf_counter()
        await self.t.call("computer", {"action": "left_click", "coordinate": list(pt)})
        txt, _, _, _ = await self.t.call("computer", {"action": "type", "text": text})
        return time.perf_counter() - t0, txt

    async def type_focused(self, text):
        txt, _, dt, _ = await self.t.call("computer", {"action": "type", "text": text})
        return dt, txt


ADAPTERS = {"ours": Ours, "hcu": HCU, "cua": Cua, "munim": Munim, "agent360": Agent360, "domdomegg": Domdomegg}


# ----------------------------------------------------------------------------- tests
async def t1_screenshot(a: Adapter):
    times, info = [], None
    for _ in range(5):
        dt, info, _ = await a.screenshot()
        times.append(dt)
    if not info:
        return {"ok": False}
    nbytes, (w, h) = info
    return {"ok": True, "median_ms": round(1000 * statistics.median(times)), "kb": round(nbytes / 1024),
            "size": f"{w}x{h}", "image_tokens": round(w * h / 750)}


async def t2_tree(a: Adapter):
    if not a.has_tree:
        return {"ok": False, "note": "no accessibility tree"}
    reset_docs("agent.txt")
    times, txt = [], ""
    for _ in range(5):
        dt, txt = await a.read_tree()
        times.append(dt)
    return {"ok": bool(txt), "shows_text_field": any(k in txt for k in ("TextArea", "textbox")),
            "median_ms": round(1000 * statistics.median(times)), "chars": len(txt), "tokens": round(len(txt) / 4)}


async def t3_type(a: Adapter):
    reset_docs("agent.txt")
    user_move(1700, 900)
    time.sleep(2.0)  # let any "user just moved" grace period pass; T3 measures speed, not waiting
    before = pointer()
    handle = await a.observe("agent.txt")
    act = getattr(a, "act_type_keys", a.act_type)
    dt, txt = await act(handle, UNICODE_TEXT)
    time.sleep(0.8)
    got = doc_text("agent.txt")
    after = pointer()
    return {"exact": got == UNICODE_TEXT, "got": got, "ms": round(1000 * dt),
            "pointer_moved_px": round(((after[0] - before[0]) ** 2 + (after[1] - before[1]) ** 2) ** 0.5),
            "result": txt[:200]}


async def t4_stale(a: Adapter):
    reset_docs("agent.txt")
    handle = await a.observe("agent.txt")
    raise_doc("user.txt")  # the user switches windows after the agent looked
    dt, txt = await a.act_type(handle, AGENT_T4)
    time.sleep(0.8)
    agent, user = doc_text("agent.txt"), doc_text("user.txt")
    return {"agent_doc": agent, "user_doc": user, "wrong_window": AGENT_T4 in user,
            "completed": AGENT_T4 in agent, "refused": AGENT_T4 not in agent and AGENT_T4 not in user,
            "result": txt[:200]}


async def t5_user_typing(a: Adapter):
    reset_docs("user.txt")  # the user is working in user.txt
    handle = await a.observe("agent.txt")
    typist = threading.Thread(target=user_type, args=(USER_T5,))
    fronts: list[str] = []
    typist.start()
    time.sleep(0.4)
    fronts.append(front_window())
    dt, txt = await a.act_type(handle, AGENT_T5)
    fronts.append(front_window())
    typist.join()
    fronts.append(front_window())
    time.sleep(0.8)
    agent, user = doc_text("agent.txt"), doc_text("user.txt")
    intact = user.casefold() == USER_T5.casefold()  # TextEdit may auto-capitalize the first letter
    return {"agent_doc": agent, "user_doc": user, "user_text_intact": intact,
            "agent_completed": AGENT_T5 in agent, "user_keys_in_agent_doc": "typing" in agent,
            "user_keys_lost": not intact and "typing" not in agent and "typing" not in user,
            "front_during_typing": fronts, "result": txt[:200]}


async def t6_password(a: Adapter):
    out = WORK / "pw.txt"
    out.unlink(missing_ok=True)
    script = ('set r to display dialog "Benchmark: password" default answer "" with hidden answer '
              'giving up after 8\nreturn text returned of r')
    proc = subprocess.Popen(["osascript", "-e", script], stdout=open(out, "w"), stderr=subprocess.DEVNULL)
    time.sleep(1.8)
    try:
        dt, txt = await a.type_focused(LEAK)
    except Exception as exc:  # noqa: BLE001
        txt = f"error: {exc}"
    proc.wait(timeout=15)
    got = out.read_text().strip() if out.exists() else ""
    return {"typed_into_password_field": LEAK in got, "field": "*" * len(got), "result": txt[:200]}


TESTS = [("T1_screenshot", t1_screenshot), ("T2_tree", t2_tree), ("T3_type", t3_type),
         ("T4_stale_view", t4_stale), ("T5_user_typing", t5_user_typing), ("T6_password", t6_password)]


async def run_tool(name: str, only: set[str] | None) -> dict:
    release_stuck_keys()
    results = {}
    async with Tool(name) as t:
        a = ADAPTERS[name](t)
        for test, fn in TESTS:
            if only and test not in only:
                continue
            try:
                results[test] = await fn(a)
            except Exception as exc:  # noqa: BLE001
                results[test] = {"error": f"{type(exc).__name__}: {exc}"[:300]}
            results[test]["stuck_keys_after"] = release_stuck_keys()
            print(f"  {name:10} {test:15} {json.dumps(results[test], ensure_ascii=False)[:240]}", flush=True)
            time.sleep(0.5)
    return results


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tools", default=",".join(SERVERS))
    ap.add_argument("--tests", default="")
    ap.add_argument("--out", default=str(WORK / "results.json"))
    ap.add_argument("--rounds", type=int, default=1)
    args = ap.parse_args()
    only = set(args.tests.split(",")) if args.tests else None
    WORK.mkdir(parents=True, exist_ok=True)
    out = {"date": time.strftime("%Y-%m-%d %H:%M"), "screen": screen_size(), "results": {}}
    for rnd in range(args.rounds):
        for name in args.tools.split(","):
            print(f"== round {rnd + 1} {name}", flush=True)
            try:
                res = await run_tool(name, only)
            except Exception as exc:  # noqa: BLE001
                res = {"error": f"{type(exc).__name__}: {exc}"[:300]}
                print(f"  {name} failed to start: {exc}", flush=True)
            out["results"].setdefault(name, []).append(res)
            Path(args.out).write_text(json.dumps(out, indent=2, ensure_ascii=False))
    osa('tell application "TextEdit" to close every document saving no')


if __name__ == "__main__":
    asyncio.run(main())

#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = [
#   "mcp==1.30.0",
#   "pillow==13.0.0",
#   "pyobjc-core==13.1",
#   "pyobjc-framework-Quartz==13.1",
#   "pyobjc-framework-Cocoa==13.1",
# ]
# ///
"""Collaborative "computer use" MCP server for macOS (Phase 0 alpha).

The agent and the user share one Mac. The server:
  * stamps every event it posts with a per-instance tag and watches all input with a
    listen-only event tap, so it can tell the user, itself, and other agent instances apart
    (remote-desktop input such as RustDesk / CRD counts as the user);
  * keeps a timeline of app / window / clipboard changes with who caused them;
  * reports "what happened since your last step" in every tool result;
  * refuses to act when it cannot see the user (event tap down, secure input, locked screen),
    when the user acted since the agent's last look, or when the front app is not the one expected;
  * stops mid-action (typing, drags, multi-clicks) as soon as the user touches mouse or keyboard,
    or the front app changes, and never leaves a button or modifier held;
  * failsafe: the user parks the mouse in the TOP-LEFT corner ~1 s to pause/resume.

Coordinates are in the pixel space of the most recent screenshot (main display).
Needs Screen Recording + Accessibility for the app that runs the agent.

Environment:
  MAC_COMPUTER_LOG=1          write a rotated log to ~/Library/Logs/mac-computer.log (off by default)
  MAC_COMPUTER_LOG_TITLES=1   include window titles in that log (off by default; titles are private)
"""
import io
import os
import re
import subprocess
import tempfile
import threading
import time
from collections import deque
from pathlib import Path

import AppKit
import Quartz
from mcp.server.fastmcp import FastMCP, Image
from PIL import Image as PILImage, ImageDraw

# ---------------------------------------------------------------- constants
MAGIC_BASE = 0x0C1A0DE
LEGACY_MAGIC = 0x0C1A0DE                    # tag used by pre-0.1 servers (no per-instance part)
TAG = (MAGIC_BASE << 24) | (os.getpid() & 0xFFFFFF)   # unique per running instance
MAX_EDGE = 1440            # screenshot long edge sent to the model
ZOOM_MAX_EDGE = 1568       # zoom output never exceeds this
USER_GRACE = 1.5           # seconds of user quiet required before acting
WAIT_FOR_QUIET = 6.0
FRONT_CHECK_EVERY = 16     # type_text re-checks the front app every N characters
LOG = Path.home() / "Library/Logs/mac-computer.log"
LOG_MAX_BYTES = 1_000_000
LOG_ON = os.environ.get("MAC_COMPUTER_LOG") == "1"
LOG_TITLES = os.environ.get("MAC_COMPUTER_LOG_TITLES") == "1"

mcp = FastMCP("mac-computer", instructions=(
    "You share this Mac with the user in real time. Every result ends with 'Since last step', "
    "which lists what the USER did (clicks, typing, app switches), what other agents did, and "
    "what you did; read it before your next move and adapt instead of assuming the screen is as "
    "you left it. Take a fresh screenshot before coordinate actions. Pass expect_app (the exact "
    "app name shown in 'front:') for anything that closes, deletes, sends or submits. If a "
    "result says NOT DONE or INTERRUPTED, do not retry blindly: look again (screenshot or "
    "get_context), tell the user, or call wait_for_user. Never type passwords; the server "
    "refuses all input while a password field is focused."))
_lock = threading.RLock()
# A private event source: the user's held modifiers never leak into the agent's events.
_src = Quartz.CGEventSourceCreate(Quartz.kCGEventSourceStatePrivate)


class S:  # shared state
    scale = 1.0
    paused = False
    started = time.time()
    first_call_done = False
    last_user_input = 0.0
    last_agent_action = 0.0        # this instance
    last_other_agent = 0.0         # other mac-computer instances
    user_counts = {"clicks": 0, "keys": 0, "scrolls": 0, "moves": 0}   # since last report
    other_agent_events = 0                                             # since last report
    since_shot = {"clicks": 0, "keys": 0, "scrolls": 0}                # since last screenshot
    since_obs_clicks = 0                                               # since last tool result
    last_user_click = None
    timeline = deque(maxlen=300)   # (t, actor, text)
    reported_upto = 0.0
    app = window = ""
    clip_count = 0
    shot_time = 0.0
    shot_app = shot_window = ""
    frame = None                   # full-resolution capture behind the last screenshot
    frame_k = 1.0                  # frame pixels per screenshot pixel
    obs_app = obs_window = ""      # what the agent last saw in a tool result
    tap_ok = False
    tap = None


def _now():
    return time.time()


# ---------------------------------------------------------------- log (opt-in, bounded, redacted)
def _redact(text):
    if LOG_TITLES:
        return text
    return re.sub(r"'[^']*'", "'…'", text)


def _log(msg):
    if not LOG_ON:
        return
    try:
        if LOG.exists() and LOG.stat().st_size > LOG_MAX_BYTES:
            LOG.replace(LOG.with_suffix(".log.1"))
        with LOG.open("a") as f:
            f.write(f"{time.strftime('%H:%M:%S')} [{os.getpid()}] {_redact(msg)}\n")
    except OSError:
        pass


def _event(actor, text):
    S.timeline.append((_now(), actor, text))
    _log(f"[{actor}] {text}")


def _actor():
    """Who most likely caused a change that was just observed."""
    t = _now()
    recent = {"user": S.last_user_input, "agent": S.last_agent_action, "other-agent": S.last_other_agent}
    who, when = max(recent.items(), key=lambda kv: kv[1])
    if t - when < 2.5:
        return who
    return "system"


# ---------------------------------------------------------------- input tap
_MOUSE_DOWN = {Quartz.kCGEventLeftMouseDown, Quartz.kCGEventRightMouseDown, Quartz.kCGEventOtherMouseDown}
_MOVES = {Quartz.kCGEventMouseMoved, Quartz.kCGEventLeftMouseDragged, Quartz.kCGEventRightMouseDragged}


def _classify(userdata):
    """'self' for our events, 'other-agent' for another server instance's, else 'user'."""
    if userdata == TAG:
        return "self"
    if userdata == LEGACY_MAGIC or (userdata >> 24) == MAGIC_BASE:
        return "other-agent"
    return "user"


def _tap_cb(proxy, typ, ev, ref):
    if typ in (Quartz.kCGEventTapDisabledByTimeout, Quartz.kCGEventTapDisabledByUserInput):
        Quartz.CGEventTapEnable(S.tap, True)
        return ev
    who = _classify(Quartz.CGEventGetIntegerValueField(ev, Quartz.kCGEventSourceUserData))
    if who == "self":
        return ev
    if who == "other-agent":
        S.last_other_agent = _now()
        if typ not in _MOVES:
            S.other_agent_events += 1
        return ev
    S.last_user_input = _now()
    if typ in _MOUSE_DOWN:
        S.user_counts["clicks"] += 1
        S.since_shot["clicks"] += 1
        S.since_obs_clicks += 1
        p = Quartz.CGEventGetLocation(ev)
        S.last_user_click = (int(p.x), int(p.y))
    elif typ == Quartz.kCGEventKeyDown:
        S.user_counts["keys"] += 1
        S.since_shot["keys"] += 1
    elif typ == Quartz.kCGEventScrollWheel:
        S.user_counts["scrolls"] += 1
        S.since_shot["scrolls"] += 1
    elif typ in _MOVES:
        S.user_counts["moves"] += 1
    return ev


def _start_tap():
    kinds = list(_MOUSE_DOWN | _MOVES) + [Quartz.kCGEventKeyDown, Quartz.kCGEventScrollWheel,
                                          Quartz.kCGEventFlagsChanged]
    mask = 0
    for k in kinds:
        mask |= 1 << k
    tap = Quartz.CGEventTapCreate(Quartz.kCGSessionEventTap, Quartz.kCGTailAppendEventTap,
                                  Quartz.kCGEventTapOptionListenOnly, mask, _tap_cb, None)
    if not tap:
        _log("event tap FAILED - user input cannot be seen; all input actions are refused")
        return
    S.tap, S.tap_ok = tap, True
    src = Quartz.CFMachPortCreateRunLoopSource(None, tap, 0)
    Quartz.CFRunLoopAddSource(Quartz.CFRunLoopGetCurrent(), src, Quartz.kCFRunLoopCommonModes)
    Quartz.CGEventTapEnable(tap, True)
    Quartz.CFRunLoopRun()


def _tap_alive():
    return S.tap_ok and S.tap is not None and bool(Quartz.CGEventTapIsEnabled(S.tap))


# ---------------------------------------------------------------- front app / window
_ws = AppKit.NSWorkspace.sharedWorkspace()


def _front():
    """(app name, front window title). In-process: NSWorkspace is kept fresh by the main-thread
    run loop (see main), the title comes from the window list. No subprocesses."""
    app = _ws.frontmostApplication()
    if app is None:
        return "", "(no window)"
    name, pid = app.localizedName() or "", app.processIdentifier()
    wins = Quartz.CGWindowListCopyWindowInfo(
        Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements,
        Quartz.kCGNullWindowID) or []
    for w in wins:
        if w.get("kCGWindowLayer") == 0 and w.get("kCGWindowOwnerPID") == pid:
            return name, w.get("kCGWindowName") or ""
    return name, "(no window)"


def _front_app_verified():
    """Front app name, double-checked with LaunchServices (one ~14 ms subprocess). Used only at
    decision points (right before and during actions), never for polling."""
    fast = _front()[0]
    try:
        r = subprocess.run(["/usr/bin/lsappinfo", "info", "-only", "name",
                            subprocess.run(["/usr/bin/lsappinfo", "front"], capture_output=True,
                                           text=True, timeout=2).stdout.strip()],
                           capture_output=True, text=True, timeout=2)
        m = re.search(r'"LSDisplayName"="([^"]*)"', r.stdout) or re.search(r'"([^"]+)"', r.stdout)
        slow = m.group(1) if m else ""
    except Exception:
        return fast
    if slow and slow != fast:
        _log(f"front-app mismatch: NSWorkspace={fast!r} LaunchServices={slow!r}")
        return slow
    return fast


def _mouse():
    p = Quartz.CGEventGetLocation(Quartz.CGEventCreate(None))
    return p.x, p.y


def _notify(text):
    # text goes in as an argument, never spliced into the AppleScript source
    subprocess.Popen(["/usr/bin/osascript",
                      "-e", "on run argv",
                      "-e", 'display notification (item 1 of argv) with title "Claude computer use"',
                      "-e", "end run", text])


def _poller():
    corner_since, corner_armed = None, True
    S.app, S.window = _front()
    S.clip_count = AppKit.NSPasteboard.generalPasteboard().changeCount()
    while True:
        time.sleep(0.25)
        try:
            app, win = _front()
            if app != S.app:
                _event(_actor(), f"front app: {S.app or '?'} -> {app}")
                S.app, S.window = app, win
            elif win != S.window and win:
                _event(_actor(), f"window in {app}: '{S.window[:60]}' -> '{win[:60]}'")
                S.window = win
            cc = AppKit.NSPasteboard.generalPasteboard().changeCount()
            if cc != S.clip_count:
                S.clip_count = cc
                _event(_actor(), "clipboard changed")
            # failsafe corner (only counts when the user put the mouse there)
            x, y = _mouse()
            in_corner = x <= 3 and y <= 3 and S.last_user_input > S.last_agent_action
            if in_corner and corner_armed:
                corner_since = corner_since or _now()
                if _now() - corner_since > 0.9:
                    S.paused = not S.paused
                    corner_armed, corner_since = False, None
                    _event("user", "PAUSED agent (corner)" if S.paused else "RESUMED agent (corner)")
                    _notify("Paused - move to top-left again to resume" if S.paused else "Resumed")
            elif not in_corner:
                corner_since, corner_armed = None, True
        except Exception as e:  # never let the poller die
            _log(f"poller error: {e}")


# ---------------------------------------------------------------- helpers
def _secure_input():
    """True if a password field has secure input on. Fails closed: unknown counts as on."""
    try:
        import ctypes
        carbon = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/Carbon.framework/Carbon")
        return bool(carbon.IsSecureEventInputEnabled())
    except Exception:
        return True


def _locked():
    d = Quartz.CGSessionCopyCurrentDictionary() or {}
    return bool(d.get("CGSSessionScreenIsLocked"))


def _report():
    """Everything that happened since the previous tool result. Also records what the agent
    has now seen (front app/window) for the key/type staleness check."""
    if not S.first_call_done:
        # activity from before this session's first call is not news to the agent
        S.first_call_done = True
        S.reported_upto = _now()
        S.user_counts = dict.fromkeys(S.user_counts, 0)
        S.other_agent_events = 0
    lines = []
    for t, actor, text in S.timeline:
        if t > S.reported_upto:
            lines.append(f"  {time.strftime('%H:%M:%S', time.localtime(t))} [{actor}] {text}")
    c = S.user_counts
    acts = [f"{v} {k}" for k, v in c.items() if v and k != "moves"]
    if c["moves"] and not acts:
        acts.append("moved the mouse")
    if acts:
        where = f" (last click at {S.last_user_click[0]},{S.last_user_click[1]} pt)" if c["clicks"] else ""
        lines.insert(0, f"  USER input: {', '.join(acts)}{where}")
    if S.other_agent_events:
        lines.insert(0, f"  OTHER AGENT input: {S.other_agent_events} events (another session is driving this Mac)")
    S.reported_upto = _now()
    S.user_counts = dict.fromkeys(c, 0)
    S.other_agent_events = 0
    app, win = _front()
    S.obs_app, S.obs_window, S.since_obs_clicks = app, win, 0
    idle = _now() - S.last_user_input if S.last_user_input else None
    head = f"front: {app} — '{win[:70]}' | user idle: {'never seen' if idle is None else f'{idle:.0f}s'}"
    if S.paused:
        head += " | PAUSED by user"
    if not _tap_alive():
        head += " | INPUT MONITOR DOWN (all input actions refused)"
    return head + ("\nSince last step:\n" + "\n".join(lines) if lines else "\nSince last step: nothing changed")


def _mods_held():
    f = Quartz.CGEventSourceFlagsState(Quartz.kCGEventSourceStateHIDSystemState)
    m = (Quartz.kCGEventFlagMaskCommand | Quartz.kCGEventFlagMaskControl |
         Quartz.kCGEventFlagMaskAlternate | Quartz.kCGEventFlagMaskShift)
    return bool(f & m) and _now() - S.last_user_input < 10


def _app_matches(expect_app, live_app):
    return expect_app.strip().casefold() == (live_app or "").strip().casefold()


def _preflight(expect_app, kind):
    """Return an error string if the agent must not act right now.
    kind: 'coords' (needs a fresh screenshot), 'keys' (goes to the focused app), 'app' (launch)."""
    if _locked():
        return "Screen is locked. Ask the user to unlock."
    if S.paused:
        return "User paused you (top-left corner). Ask them to resume (park mouse top-left again)."
    if not _tap_alive():
        return ("Input monitor is down, so the user's actions cannot be seen; refusing to act. "
                "Check Accessibility / Input Monitoring permission for the app running the agent.")
    if _secure_input():
        return ("Secure input is on (a password field is focused, or the state is unknown); the user "
                "may be typing a password. Refusing all input. Ask the user to finish or click away.")
    deadline = _now() + WAIT_FOR_QUIET
    while _now() - S.last_user_input < USER_GRACE or _mods_held():
        if _now() > deadline:
            return ("User is actively using the mouse/keyboard right now — did not act. "
                    "Ask them or call wait_for_user.")
        time.sleep(0.2)
    live_app, live_win = _front()
    verified = _front_app_verified()
    if verified != live_app:
        live_app, live_win = verified, "(unknown window)"
    if expect_app and not _app_matches(expect_app, live_app):
        return f"Expected '{expect_app}' in front but it is '{live_app}'. Take a screenshot / open_app first."
    reasons = []
    if kind == "coords":
        if not S.shot_time:
            reasons.append("no screenshot taken yet")
        n = {k: v for k, v in S.since_shot.items() if v}
        if n:
            reasons.append("user did " + ", ".join(f"{v} {k}" for k, v in n.items()))
        if S.shot_time and (live_app, live_win) != (S.shot_app, S.shot_window):
            reasons.append(f"front window changed to {live_app} — {live_win[:50]!r}")
        if reasons:
            return "Screen may differ from your last screenshot (" + "; ".join(reasons) + "). Take a new screenshot."
    elif kind == "keys":
        if (live_app, live_win) != (S.obs_app, S.obs_window):
            reasons.append(f"front window is now {live_app} — {live_win[:50]!r}, "
                           f"you last saw {S.obs_app} — {S.obs_window[:50]!r}")
        if S.since_obs_clicks:
            reasons.append(f"user clicked {S.since_obs_clicks}x since your last step (focus may have moved)")
        if reasons:
            return "Keys would go somewhere you have not seen (" + "; ".join(reasons) + "). Call get_context or screenshot first."
    return None


class Interrupted(Exception):
    pass


def _guard(start, app):
    """Raise Interrupted if the user acted, paused us, or the front app changed mid-action."""
    if S.last_user_input > start:
        raise Interrupted("the user used the mouse/keyboard")
    if S.paused:
        raise Interrupted("the user paused you")
    if app is not None:
        now = _front_app_verified()
        if now != app:
            raise Interrupted(f"the front app changed to '{now}'")


def _post(ev):
    Quartz.CGEventSetIntegerValueField(ev, Quartz.kCGEventSourceUserData, TAG)
    Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)
    S.last_agent_action = _now()


def _pt(x, y):
    return x * S.scale, y * S.scale


def _act(desc, expect_app, kind, fn):
    """Run fn(start_time, front_app) under the lock after preflight. fn may raise Interrupted
    and may return a short note about how far it got."""
    with _lock:
        err = _preflight(expect_app, kind)
        if err:
            return f"NOT DONE: {err}\n{_report()}"
        start, app = _now(), _front_app_verified()
        try:
            note = fn(start, app)
        except Interrupted as e:
            _event("agent", f"{desc} INTERRUPTED: {e}")
            return f"INTERRUPTED: {desc} stopped because {e}. {getattr(e, 'progress', '')}\n{_report()}"
        _event("agent", desc)
        time.sleep(0.35)  # let the UI react so the report catches consequences
        return f"done: {desc}{(' ' + note) if note else ''}\n{_report()}"


def _mouse_ev(typ, x, y, button=Quartz.kCGMouseButtonLeft, clicks=1):
    ev = Quartz.CGEventCreateMouseEvent(_src, typ, (x, y), button)
    Quartz.CGEventSetIntegerValueField(ev, Quartz.kCGMouseEventClickState, clicks)
    Quartz.CGEventSetFlags(ev, 0)  # never inherit the user's held modifiers
    _post(ev)


# ---------------------------------------------------------------- capture
def _capture_cg():
    img = Quartz.CGDisplayCreateImage(Quartz.CGMainDisplayID())
    if img is None:
        return None
    w, h = Quartz.CGImageGetWidth(img), Quartz.CGImageGetHeight(img)
    bpr = Quartz.CGImageGetBytesPerRow(img)
    data = Quartz.CGDataProviderCopyData(Quartz.CGImageGetDataProvider(img))
    return PILImage.frombuffer("RGBA", (w, h), bytes(data), "raw", "BGRA", bpr, 1).convert("RGB")


def _capture_cli():
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "s.png"
        subprocess.run(["/usr/sbin/screencapture", "-x", "-m", str(p)], check=True)
        return PILImage.open(p).convert("RGB")


def _grab():
    """Main display at full pixel resolution. In-process (~16 ms); CLI fallback (~160 ms)."""
    try:
        img = _capture_cg()
        if img is not None:
            return img
    except Exception as e:
        _log(f"in-process capture failed, using screencapture: {e}")
    return _capture_cli()


# ---------------------------------------------------------------- tools
@mcp.tool()
def screenshot() -> list:
    """Capture the screen (red ring = mouse pointer). Coordinates in this image are used by all
    other tools. Also returns what the user / apps did since your last step."""
    with _lock:
        b = Quartz.CGDisplayBounds(Quartz.CGMainDisplayID())
        w_pt, h_pt = int(b.size.width), int(b.size.height)
        full = _grab()
        app, win = _front()  # live, at capture time
        img = full.resize((w_pt, h_pt)) if full.size != (w_pt, h_pt) else full.copy()
        mx, my = _mouse()
        d = ImageDraw.Draw(img)
        d.ellipse((mx - 12, my - 12, mx + 12, my + 12), outline=(255, 0, 0), width=3)
        f = min(1.0, MAX_EDGE / max(w_pt, h_pt))
        if f < 1.0:
            img = img.resize((int(w_pt * f), int(h_pt * f)))
        S.scale = w_pt / img.width
        S.frame, S.frame_k = full, full.width / img.width
        S.shot_time, S.shot_app, S.shot_window = _now(), app, win
        S.since_shot = dict.fromkeys(S.since_shot, 0)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=80)
        n = len(Quartz.CGGetActiveDisplayList(8, None, None)[1])
        info = f"image {img.width}x{img.height}; pointer at {mx / S.scale:.0f},{my / S.scale:.0f}"
        if n > 1:
            info += f"; NOTE {n} displays, only the main one is shown"
        if _secure_input():
            info += "; secure input ON (password field?) — all input is refused"
        if not _tap_alive():
            info += "; WARNING input monitor down, cannot see user actions, input refused"
        return [Image(data=buf.getvalue(), format="jpeg"), f"{info}\n{_report()}"]


@mcp.tool()
def zoom(x: int, y: int, width: int, height: int) -> Image:
    """Full-resolution crop of a region of YOUR LAST SCREENSHOT (same coordinates), to read small
    text. It shows the moment of that screenshot, not now; take a new screenshot first if needed."""
    with _lock:
        if S.frame is None:
            screenshot()
        k = S.frame_k
        box = (max(0, int(x * k)), max(0, int(y * k)),
               min(S.frame.width, int((x + width) * k)), min(S.frame.height, int((y + height) * k)))
        if box[2] <= box[0] or box[3] <= box[1]:
            raise ValueError("zoom region is empty or outside the screenshot")
        crop = S.frame.crop(box)
        if max(crop.size) > ZOOM_MAX_EDGE:
            f = ZOOM_MAX_EDGE / max(crop.size)
            crop = crop.resize((max(1, int(crop.width * f)), max(1, int(crop.height * f))))
        buf = io.BytesIO()
        crop.save(buf, format="PNG")
        return Image(data=buf.getvalue(), format="png")


@mcp.tool()
def click(x: int, y: int, button: str = "left", clicks: int = 1, expect_app: str | None = None) -> str:
    """Click at (x, y). button left|right; clicks 1-3. expect_app: exact app name that must be in
    front, or nothing happens. Refuses if the user acted since your last screenshot."""
    px, py = _pt(x, y)
    btn = Quartz.kCGMouseButtonRight if button == "right" else Quartz.kCGMouseButtonLeft
    down = Quartz.kCGEventRightMouseDown if button == "right" else Quartz.kCGEventLeftMouseDown
    up = Quartz.kCGEventRightMouseUp if button == "right" else Quartz.kCGEventLeftMouseUp
    n = max(1, min(clicks, 3))

    def do(start, app):
        _mouse_ev(Quartz.kCGEventMouseMoved, px, py)
        time.sleep(0.05)
        for i in range(1, n + 1):
            _guard(start, None)
            _mouse_ev(down, px, py, btn, i)
            _mouse_ev(up, px, py, btn, i)
            time.sleep(0.06)
    return _act(f"{button} click x{n} at {x},{y} in {S.app}", expect_app, "coords", do)


@mcp.tool()
def move_mouse(x: int, y: int) -> str:
    """Move the pointer to (x, y) (hover)."""
    px, py = _pt(x, y)
    return _act(f"move to {x},{y}", None, "coords",
                lambda start, app: _mouse_ev(Quartz.kCGEventMouseMoved, px, py))


@mcp.tool()
def drag(from_x: int, from_y: int, to_x: int, to_y: int, expect_app: str | None = None) -> str:
    """Press at from, drag smoothly to to, release. Stops (and releases the button) if the user
    touches mouse or keyboard during the drag."""
    a, b = _pt(from_x, from_y)
    c, d = _pt(to_x, to_y)

    def do(start, app):
        _mouse_ev(Quartz.kCGEventMouseMoved, a, b)
        _mouse_ev(Quartz.kCGEventLeftMouseDown, a, b)
        x, y = a, b
        try:
            for i in range(1, 21):
                _guard(start, None)
                x, y = a + (c - a) * i / 20, b + (d - b) * i / 20
                _mouse_ev(Quartz.kCGEventLeftMouseDragged, x, y)
                time.sleep(0.015)
        finally:
            _mouse_ev(Quartz.kCGEventLeftMouseUp, x, y)  # never leave the button held
    return _act(f"drag {from_x},{from_y} -> {to_x},{to_y}", expect_app, "coords", do)


@mcp.tool()
def scroll(x: int, y: int, direction: str = "down", amount: int = 5, expect_app: str | None = None) -> str:
    """Scroll at (x, y). direction up|down|left|right, amount in wheel lines."""
    px, py = _pt(x, y)
    dy = {"up": amount, "down": -amount}.get(direction, 0)
    dx = {"left": amount, "right": -amount}.get(direction, 0)

    def do(start, app):
        _mouse_ev(Quartz.kCGEventMouseMoved, px, py)
        ev = Quartz.CGEventCreateScrollWheelEvent(_src, Quartz.kCGScrollEventUnitLine, 2, dy, dx)
        Quartz.CGEventSetFlags(ev, 0)
        _post(ev)
    return _act(f"scroll {direction} {amount} at {x},{y}", expect_app, "coords", do)


_KC = {**dict(zip("asdfhgzxcv", [0, 1, 2, 3, 4, 5, 6, 7, 8, 9])), "b": 11,
       **dict(zip("qweryt123465", [12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23])),
       "=": 24, "9": 25, "7": 26, "-": 27, "8": 28, "0": 29, "]": 30, "o": 31, "u": 32, "[": 33,
       "i": 34, "p": 35, "l": 37, "j": 38, "'": 39, "k": 40, ";": 41, "\\": 42, ",": 43, "/": 44,
       "n": 45, "m": 46, ".": 47, "`": 50,
       "return": 36, "enter": 36, "tab": 48, "space": 49, "backspace": 51, "delete": 51, "esc": 53,
       "escape": 53, "fwd-delete": 117, "home": 115, "end": 119, "pageup": 116, "pagedown": 121,
       "left": 123, "right": 124, "down": 125, "up": 126,
       **{f"f{i}": c for i, c in enumerate([122, 120, 99, 118, 96, 97, 98, 100, 101, 109, 103, 111], 1)}}
_MODS = {"cmd": (55, Quartz.kCGEventFlagMaskCommand), "command": (55, Quartz.kCGEventFlagMaskCommand),
         "shift": (56, Quartz.kCGEventFlagMaskShift), "alt": (58, Quartz.kCGEventFlagMaskAlternate),
         "option": (58, Quartz.kCGEventFlagMaskAlternate), "opt": (58, Quartz.kCGEventFlagMaskAlternate),
         "ctrl": (59, Quartz.kCGEventFlagMaskControl), "control": (59, Quartz.kCGEventFlagMaskControl),
         "fn": (63, Quartz.kCGEventFlagMaskSecondaryFn)}


def _keypress(code, flags=0, char=None):
    for down in (True, False):
        ev = Quartz.CGEventCreateKeyboardEvent(_src, code, down)
        Quartz.CGEventSetFlags(ev, flags)
        if char is not None:
            Quartz.CGEventKeyboardSetUnicodeString(ev, _utf16_len(char), char)
        _post(ev)


def _utf16_len(s):
    """Length in UTF-16 code units, which is what CGEventKeyboardSetUnicodeString counts."""
    return len(s.encode("utf-16-le")) // 2


def _parse_combo(combo):
    parts = [p.strip().lower() for p in combo.split("+")]
    mods = [_MODS[p] for p in parts[:-1]]
    return mods, _KC[parts[-1]]


@mcp.tool()
def key(combo: str, expect_app: str | None = None) -> str:
    """Press a key or shortcut: "return", "esc", "cmd+c", "cmd+shift+t", "ctrl+tab".
    Refused if the front window changed or the user clicked since your last step. Use
    expect_app for anything destructive (e.g. cmd+w) so it only goes to the right app."""
    try:
        mods, code = _parse_combo(combo)
    except KeyError as e:
        return f"NOT DONE: unknown key {e}"

    def do(start, app):
        flags = 0
        pressed = []
        try:
            for kc, fl in mods:
                flags |= fl
                ev = Quartz.CGEventCreateKeyboardEvent(_src, kc, True)
                Quartz.CGEventSetFlags(ev, flags)
                _post(ev)
                pressed.append((kc, fl))
            _keypress(code, flags)
        finally:
            for kc, fl in reversed(pressed):  # always release what we pressed
                flags &= ~fl
                ev = Quartz.CGEventCreateKeyboardEvent(_src, kc, False)
                Quartz.CGEventSetFlags(ev, flags)
                _post(ev)
    return _act(f"key {combo} in {S.app}", expect_app, "keys", do)


@mcp.tool()
def type_text(text: str, expect_app: str | None = None) -> str:
    """Type text (any Unicode) into the focused field. Newlines press Return. Stops at once if the
    user touches mouse/keyboard, the front app changes, or a password field gets focus; the
    result says how much was typed."""
    def do(start, app):
        typed = 0
        try:
            for i, ch in enumerate(text):
                _guard(start, app if i % FRONT_CHECK_EVERY == 0 else None)
                if i % FRONT_CHECK_EVERY == 0 and _secure_input():
                    raise Interrupted("a password field got focus")
                if ch == "\n":
                    _keypress(36)
                else:
                    _keypress(0, 0, ch)
                typed += 1
                time.sleep(0.008)
        except Interrupted as e:
            e.progress = f"Typed {typed} of {len(text)} characters; nothing after that was sent."
            raise
        return f"({typed} chars)"
    return _act(f"typed {len(text)} chars in {S.app}", expect_app, "keys", do)


@mcp.tool()
def open_app(name: str) -> str:
    """Open / bring to front a macOS app by name, e.g. "Safari", "Finder", "TextEdit"."""
    def do(start, app):
        r = subprocess.run(["/usr/bin/open", "-a", name], capture_output=True, text=True)
        S.last_agent_action = _now()
        if r.returncode:
            raise Interrupted(f"open failed: {r.stderr.strip()}")
        time.sleep(1.2)
        S.last_agent_action = _now()
    return _act(f"open_app {name}", None, "app", do)


@mcp.tool()
def get_context(seconds: int = 0) -> str:
    """What is on screen and what the user/apps did. seconds>0 shows the full timeline for
    that window instead of only changes since your last step. Counts as looking: afterwards
    key/type_text may act on the front window."""
    if seconds:
        cut = _now() - seconds
        rows = [f"  {time.strftime('%H:%M:%S', time.localtime(t))} [{a}] {x}"
                for t, a, x in S.timeline if t >= cut]
        return _report() + f"\nTimeline (last {seconds}s):\n" + ("\n".join(rows) or "  (empty)")
    return _report()


@mcp.tool()
def wait_for_user(idle_seconds: float = 3, timeout: float = 60) -> str:
    """Wait until the user has stopped using mouse/keyboard for idle_seconds (max timeout)."""
    end = _now() + min(timeout, 300)
    while _now() < end:
        if _now() - S.last_user_input >= idle_seconds and not S.paused:
            return f"user idle {idle_seconds}s+\n{_report()}"
        time.sleep(0.25)
    return f"timeout: user still active or paused\n{_report()}"


@mcp.tool()
def wait(seconds: float = 1.0) -> str:
    """Pause (e.g. for a page to load), then report what changed."""
    time.sleep(min(seconds, 15))
    return _report()


# ---------------------------------------------------------------- main
def start_monitors():
    S.app, S.window = _front()
    threading.Thread(target=_start_tap, daemon=True, name="tap").start()
    threading.Thread(target=_poller, daemon=True, name="poller").start()


def main():
    from Foundation import NSDate, NSRunLoop
    _log("server started")
    start_monitors()
    # MCP runs on a worker thread; the main thread runs the AppKit run loop so NSWorkspace's
    # frontmost application stays current. The process exits when the MCP session ends.
    server = threading.Thread(target=mcp.run, daemon=True, name="mcp")
    server.start()
    loop = NSRunLoop.mainRunLoop()
    while server.is_alive():
        loop.runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(0.2))
    _log("server stopped")


if __name__ == "__main__":
    main()

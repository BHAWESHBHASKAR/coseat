"""Unit tests for the safety logic. No events reach the real screen: _post is replaced."""
import inspect
import os
import sys
import time
from pathlib import Path

import pytest
import Quartz

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import server as srv  # noqa: E402


@pytest.fixture(autouse=True)
def env(monkeypatch):
    """A quiet, unlocked, monitored desktop with TextEdit in front, and a fake event sink."""
    posted = []
    state = {"app": "TextEdit", "win": "Untitled"}
    monkeypatch.setattr(srv, "_post", lambda ev: (posted.append(ev), setattr(srv.S, "last_agent_action", time.time())))
    monkeypatch.setattr(srv, "_front", lambda: (state["app"], state["win"]))
    monkeypatch.setattr(srv, "_front_app_verified", lambda: state["app"])
    monkeypatch.setattr(srv, "_locked", lambda: False)
    monkeypatch.setattr(srv, "_secure_input", lambda: False)
    monkeypatch.setattr(srv, "_tap_alive", lambda: True)
    monkeypatch.setattr(srv, "_mods_held", lambda: False)
    monkeypatch.setattr(srv.time, "sleep", lambda s: None)
    S = srv.S
    S.paused = False
    S.last_user_input = 0.0
    S.since_shot = dict.fromkeys(S.since_shot, 0)
    S.since_obs_clicks = 0
    S.shot_time, S.shot_app, S.shot_window = time.time(), "TextEdit", "Untitled"
    S.obs_app, S.obs_window = "TextEdit", "Untitled"
    S.scale = 1.0
    return {"posted": posted, "state": state}


def kinds(posted):
    return [Quartz.CGEventGetType(e) for e in posted]


# ---------------------------------------------------------------- tagging (bug: shared MAGIC)
def test_tag_is_unique_per_instance_and_classified():
    assert srv.TAG != srv.LEGACY_MAGIC
    assert srv._classify(srv.TAG) == "self"
    other = (srv.MAGIC_BASE << 24) | ((os.getpid() + 1) & 0xFFFFFF)
    assert srv._classify(other) == "other-agent"
    assert srv._classify(srv.LEGACY_MAGIC) == "other-agent"
    assert srv._classify(0) == "user"


# ---------------------------------------------------------------- fail closed
def test_refuses_when_input_monitor_down(monkeypatch, env):
    monkeypatch.setattr(srv, "_tap_alive", lambda: False)
    r = srv.click(10, 10)
    assert r.startswith("NOT DONE") and "monitor" in r
    assert env["posted"] == []


@pytest.mark.parametrize("call", [lambda: srv.click(10, 10), lambda: srv.key("return"),
                                  lambda: srv.drag(1, 1, 5, 5), lambda: srv.scroll(5, 5),
                                  lambda: srv.type_text("hi"), lambda: srv.open_app("TextEdit")])
def test_secure_input_blocks_every_input_tool(monkeypatch, env, call):
    monkeypatch.setattr(srv, "_secure_input", lambda: True)
    assert call().startswith("NOT DONE")
    assert env["posted"] == []


def test_secure_input_unknown_counts_as_on(monkeypatch):
    monkeypatch.undo()  # real implementation
    import ctypes
    monkeypatch.setattr(ctypes.cdll, "LoadLibrary", lambda p: (_ for _ in ()).throw(OSError("x")))
    assert srv._secure_input() is True


def test_paused_and_locked_refuse(monkeypatch, env):
    srv.S.paused = True
    assert srv.click(1, 1).startswith("NOT DONE")
    srv.S.paused = False
    monkeypatch.setattr(srv, "_locked", lambda: True)
    assert srv.key("a").startswith("NOT DONE")


# ---------------------------------------------------------------- no force, exact expect_app
def test_no_force_parameter_anywhere():
    for fn in (srv.click, srv.move_mouse, srv.drag, srv.scroll, srv.key, srv.type_text):
        assert "force" not in inspect.signature(fn).parameters


def test_expect_app_is_exact(env):
    env["state"]["app"] = "Zen Browser Helper"
    assert srv.key("cmd+w", expect_app="Zen").startswith("NOT DONE")
    env["state"]["app"] = "zen"
    srv.S.obs_app = "zen"
    assert srv.key("cmd+w", expect_app="Zen").startswith("done")


# ---------------------------------------------------------------- staleness
def test_click_refused_after_user_clicked_since_screenshot(env):
    srv.S.since_shot["clicks"] = 1
    r = srv.click(5, 5)
    assert r.startswith("NOT DONE") and "new screenshot" in r


def test_key_refused_when_front_window_changed_since_last_look(env):
    env["state"]["app"], env["state"]["win"] = "Messages", "Chat"
    r = srv.key("return")
    assert r.startswith("NOT DONE") and "Messages" in r
    assert env["posted"] == []


def test_key_refused_after_user_click_since_last_look(env):
    srv.S.since_obs_clicks = 2
    assert srv.key("a").startswith("NOT DONE")


def test_get_context_counts_as_looking(env):
    env["state"]["app"], env["state"]["win"] = "Messages", "Chat"
    srv.get_context()
    assert srv.key("a").startswith("done")


def test_open_app_goes_through_preflight(monkeypatch, env):
    srv.S.paused = True
    calls = []
    monkeypatch.setattr(srv.subprocess, "run", lambda *a, **k: calls.append(a))
    assert srv.open_app("TextEdit").startswith("NOT DONE")
    assert calls == []


# ---------------------------------------------------------------- mid-action interruption
def test_type_text_stops_when_user_types(monkeypatch, env):
    def post(ev):
        env["posted"].append(ev)
        if len(env["posted"]) == 6:          # 3 characters in (down+up each)
            srv.S.last_user_input = time.time() + 1
    monkeypatch.setattr(srv, "_post", post)
    r = srv.type_text("hello world")
    assert r.startswith("INTERRUPTED")
    assert "Typed 3 of 11" in r
    assert len(env["posted"]) == 6


def test_type_text_stops_when_front_app_changes(monkeypatch, env):
    seen = {"n": 0}

    def verified():
        seen["n"] += 1
        return "TextEdit" if seen["n"] <= 3 else "Messages"
    monkeypatch.setattr(srv, "_front_app_verified", verified)
    r = srv.type_text("x" * 40)
    assert r.startswith("INTERRUPTED") and "Messages" in r
    assert "Typed 16 of 40" in r


def test_drag_releases_button_when_interrupted(monkeypatch, env):
    def post(ev):
        env["posted"].append(ev)
        if Quartz.CGEventGetType(ev) == Quartz.kCGEventLeftMouseDragged:
            srv.S.last_user_input = time.time() + 1
    monkeypatch.setattr(srv, "_post", post)
    r = srv.drag(0, 0, 100, 100)
    assert r.startswith("INTERRUPTED")
    assert kinds(env["posted"])[-1] == Quartz.kCGEventLeftMouseUp


def test_key_releases_modifiers_even_if_posting_fails(monkeypatch, env):
    posted = []

    def post(ev):
        if Quartz.CGEventGetType(ev) == Quartz.kCGEventKeyDown and \
                Quartz.CGEventGetIntegerValueField(ev, Quartz.kCGKeyboardEventKeycode) == 13:
            raise RuntimeError("boom")
        posted.append(ev)
    monkeypatch.setattr(srv, "_post", post)
    with pytest.raises(RuntimeError):
        srv.key("cmd+shift+w")
    # modifier presses/releases are flags-changed events: cmd down, shift down, then the
    # releases in reverse order, ending with no modifier flags set
    codes = [Quartz.CGEventGetIntegerValueField(e, Quartz.kCGKeyboardEventKeycode) for e in posted]
    assert codes == [55, 56, 56, 55]
    assert Quartz.CGEventGetFlags(posted[-1]) & (Quartz.kCGEventFlagMaskCommand | Quartz.kCGEventFlagMaskShift) == 0


# ---------------------------------------------------------------- event details
def test_mouse_events_never_carry_user_modifiers(env):
    srv.click(5, 5)
    assert env["posted"]
    assert all(Quartz.CGEventGetFlags(e) & (Quartz.kCGEventFlagMaskShift | Quartz.kCGEventFlagMaskCommand) == 0
               for e in env["posted"])


def test_utf16_length_for_non_bmp():
    assert srv._utf16_len("a") == 1
    assert srv._utf16_len("😀") == 2


# ---------------------------------------------------------------- zoom uses the screenshot's frame
def test_zoom_crops_last_frame_and_caps_size(monkeypatch):
    from PIL import Image as P
    srv.S.frame = P.new("RGB", (4000, 3000), (255, 0, 0))
    srv.S.frame_k = 2.0
    out = srv.zoom(0, 0, 1900, 1400)
    img = P.open(__import__("io").BytesIO(out.data))
    assert max(img.size) <= srv.ZOOM_MAX_EDGE
    with pytest.raises(ValueError):
        srv.zoom(5000, 5000, 10, 10)


# ---------------------------------------------------------------- privacy
def test_log_off_by_default(tmp_path, monkeypatch):
    monkeypatch.setattr(srv, "LOG", tmp_path / "x.log")
    monkeypatch.setattr(srv, "LOG_ON", False)
    srv._log("hello")
    assert not (tmp_path / "x.log").exists()


def test_log_redacts_titles_and_rotates(tmp_path, monkeypatch):
    log = tmp_path / "x.log"
    monkeypatch.setattr(srv, "LOG", log)
    monkeypatch.setattr(srv, "LOG_ON", True)
    monkeypatch.setattr(srv, "LOG_TITLES", False)
    monkeypatch.setattr(srv, "LOG_MAX_BYTES", 200)
    srv._log("window in Telegram: 'Secret chat' -> 'Other chat'")
    assert "Secret" not in log.read_text()
    for _ in range(20):
        srv._log("x" * 30)
    assert (tmp_path / "x.log.1").exists()
    assert log.stat().st_size < 400


def test_notify_passes_text_as_argument(monkeypatch):
    calls = []
    monkeypatch.setattr(srv.subprocess, "Popen", lambda args: calls.append(args))
    srv._notify('evil" & do shell script "rm -rf ~')
    args = calls[0]
    assert args[-1] == 'evil" & do shell script "rm -rf ~'
    assert not any("rm -rf" in a for a in args[:-1])


def test_first_report_drops_activity_from_before_session(env):
    srv.S.first_call_done = False
    srv.S.user_counts["clicks"] = 7
    srv.S.timeline.append((time.time() - 1, "user", "front app: A -> B"))
    r = srv._report()
    assert "USER input" not in r and "A -> B" not in r

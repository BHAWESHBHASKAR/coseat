"""Render what happened since the last MCP action or observation."""
from __future__ import annotations

import math
import time

from cu.backends.base import Display
from cu.core.state import INPUT_LABELS, Entry, Front, State


def timeline_row(entry: Entry) -> str:
    when = time.strftime("%H:%M:%S", time.localtime(entry.at))
    return f"  {when} [{entry.actor}] {entry.text}"


def display_list(displays: list[Display]) -> str:
    return "displays: " + (", ".join(
        f"{d.id}{' (main)' if d.main else ''} {d.width}x{d.height} pt at {d.x},{d.y} @{d.scale:g}x"
        for d in displays
    ) or "(none)")


def render_report(
    state: State, front: Front, observed_clicks: int, monitor_alive: bool, displays: list[Display],
) -> str:
    with state.lock:
        entries = list(state.timeline)
        lines = []
        if not state.first_report:
            # An old cursor may have fallen out of the bounded timeline.
            for index, entry in enumerate(entries):
                if entry is state.reported_entry:
                    entries = entries[index + 1:]
                    break
            lines = [timeline_row(entry) for entry in entries]
            counts = {
                kind: state.user_counts[kind] - state.reported_counts[kind] for kind in INPUT_LABELS
            }
            acts = [f"{counts[kind]} {label}" for kind, label in INPUT_LABELS.items()
                    if counts[kind] and kind != "move"]
            if counts["move"] and not acts:
                acts.append("moved the mouse")
            if acts:
                where = ""
                if counts["click"] and state.last_user_click is not None:
                    x, y = state.last_user_click
                    where = f" (last click at {x},{y} pt)"
                lines.insert(0, f"  USER input: {', '.join(acts)}{where}")
            other_events = state.other_events - state.reported_other
            if other_events:
                lines.insert(0, f"  OTHER AGENT input: {other_events} events (another session is driving this desktop)")
        state.first_report = False
        state.reported_entry = state.timeline[-1] if state.timeline else None
        state.reported_counts = state.user_counts.copy()
        state.reported_other = state.other_events
        state.observed_front = front
        state.observed_clicks = observed_clicks
        state.observed_peer_clicks = state.peer_counts["click"]
        app, window = front
        idle = state.clock() - state.last_user_input
        head = f"front: {app} — '{window[:70]}' | user idle: {'never seen' if math.isinf(idle) else f'{idle:.0f}s'}"
        if state.paused:
            head += " | PAUSED by user"
        if not monitor_alive:
            head += " | INPUT MONITOR DOWN (all input actions refused)"
    since = "\nSince last step:\n" + "\n".join(lines) if lines else "\nSince last step: nothing changed"
    return head + "\n" + display_list(displays) + since

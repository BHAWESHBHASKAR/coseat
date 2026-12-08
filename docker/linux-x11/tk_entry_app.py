#!/usr/bin/env python3
"""Minimal Tk Entry test fixture for Linux X11 live backend tests.

Displays a single Entry widget, writes its contents to --out whenever edited,
records button-press modifier masks to --events, and creates --ready once mapped.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import tkinter as tk


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", required=True, help="File to mirror Entry text into")
    parser.add_argument("--events", required=True, help="JSONL file for recorded button events")
    parser.add_argument("--ready", required=True, help="Marker file written once mapped")
    args = parser.parse_args()

    out_path = Path(args.out)
    events_path = Path(args.events)
    ready_path = Path(args.ready)

    root = tk.Tk(className="cu_tk_test")
    root.title("CU Tk Entry")
    root.geometry("480x160+60+60")

    var = tk.StringVar()

    def on_change(*_: object) -> None:
        out_path.write_text(var.get(), encoding="utf-8")

    var.trace_add("write", on_change)
    out_path.write_text("", encoding="utf-8")

    entry = tk.Entry(root, textvariable=var, font=("TkDefaultFont", 14))
    entry.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)

    def on_button(ev: tk.Event) -> None:  # type: ignore[type-arg]
        rec = {"num": ev.num, "state": int(ev.state), "x": ev.x, "y": ev.y}
        with events_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec) + "\n")

    entry.bind("<ButtonPress>", on_button)
    root.bind("<ButtonPress>", on_button)

    def mark_ready() -> None:
        root.lift()
        root.focus_force()
        entry.focus_set()
        ready_path.write_text("ready\n", encoding="utf-8")

    root.after(150, mark_ready)
    root.mainloop()


if __name__ == "__main__":
    main()

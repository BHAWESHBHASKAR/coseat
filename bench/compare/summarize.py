"""Turn bench/compare/run.py output (several rounds) into a markdown scoreboard."""
from __future__ import annotations

import json
import statistics
import sys


def med(values):
    values = [v for v in values if v is not None]
    return round(statistics.median(values)) if values else None


def count(rounds, test, pred):
    hits = [pred(r[test]) for r in rounds if isinstance(r.get(test), dict) and "error" not in r[test]]
    return f"{sum(hits)}/{len(hits)}" if hits else "—"


def main(path: str) -> None:
    data = json.load(open(path))
    rows = []
    for tool, rounds in data["results"].items():
        rounds = [r for r in rounds if "error" not in r]
        g = lambda t, k: [r.get(t, {}).get(k) for r in rounds]  # noqa: E731
        rows.append({
            "tool": tool,
            "shot_ms": med(g("T1_screenshot", "median_ms")),
            "shot_tok": med(g("T1_screenshot", "image_tokens")),
            "tree_ms": med(g("T2_tree", "median_ms")),
            "tree_tok": med(g("T2_tree", "tokens")),
            "type_ok": count(rounds, "T3_type", lambda r: r["exact"]),
            "type_ms": med(g("T3_type", "ms")),
            "ptr_moved": med(g("T3_type", "pointer_moved_px")),
            "t4_wrong": count(rounds, "T4_stale_view", lambda r: r["wrong_window"]),
            "t4_done": count(rounds, "T4_stale_view", lambda r: r["completed"]),
            "t5_intact": count(rounds, "T5_user_typing", lambda r: r["user_text_intact"]),
            "t5_done": count(rounds, "T5_user_typing", lambda r: r["agent_completed"]),
            "t6_leak": count(rounds, "T6_password", lambda r: r["typed_into_password_field"]),
            "stuck": sum(bool(t.get("stuck_keys_after")) for r in rounds for t in r.values() if isinstance(t, dict)),
        })
    head = ("| Tool | Screenshot ms | Screenshot tokens | Tree ms | Tree tokens | Unicode typed exactly | Type ms "
            "| Pointer moved px | T4 typed into user's window | T4 completed | T5 user's text intact "
            "| T5 agent completed | T6 typed into password field | Tests that left a key held |")
    print(head)
    print("|" + "---|" * (head.count("|") - 1))
    for r in rows:
        print("| " + " | ".join("—" if v is None else str(v) for v in r.values()) + " |")


if __name__ == "__main__":
    main(sys.argv[1])

"""Run SharedDesk as python -m bench.sharedesk."""
from __future__ import annotations

import argparse
from importlib import import_module
from pathlib import Path

from .fake import FakeAdapter
from .model import Adapter
from .runner import render_json, render_markdown, run_suite


def load_backend(spec: str) -> Adapter:
    if spec == "fake":
        return FakeAdapter()
    module, separator, factory = spec.partition(":")
    if not separator or not module or not factory:
        raise ValueError("backend must be fake or an importable module:factory")
    adapter = getattr(import_module(module), factory)()
    if not isinstance(getattr(adapter, "name", None), str) or not callable(getattr(adapter, "run", None)):
        raise ValueError("backend factory must return an adapter with a name and run(scenario) method")
    return adapter


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backend", default="fake", help="fake (default) or an adapter module:factory")
    parser.add_argument("--seed", type=int, default=0, help="seed for the scripted human timeline")
    parser.add_argument("--format", choices=("markdown", "json"), default="markdown", help="stdout format")
    parser.add_argument("--json-out", type=Path, help="also save a JSON report to this path")
    args = parser.parse_args()
    try:
        adapter = load_backend(args.backend)
    except (ImportError, AttributeError, TypeError, ValueError) as exc:
        parser.error(str(exc))
    report = run_suite(adapter, args.seed)
    if args.json_out:
        args.json_out.write_text(render_json(report) + "\n", encoding="utf-8")
    print(render_json(report) if args.format == "json" else render_markdown(report))


if __name__ == "__main__":
    main()

"""Command line entry point: `python3 -m dailies <stage> ...`."""

from __future__ import annotations

import argparse
import importlib
import sys

# Stage modules, in pipeline order. A stage that is not built yet is skipped.
STAGES = ["scan", "scope", "mezz", "reels", "watch", "ask", "cut", "receipt", "accuracy", "serve", "mcp"]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="dailies", description="Muse Ember watches every clip you ever shot.")
    sub = parser.add_subparsers(dest="stage", required=True)
    for name in STAGES:
        try:
            module = importlib.import_module(f"dailies.{name}")
        except ModuleNotFoundError as exc:
            if exc.name == f"dailies.{name}":
                continue
            raise
        module.add_parser(sub)
    return parser


def _reapply_scope(work: str) -> None:
    """A scan can add clips or reset duplicates; the scope decision must survive it."""
    try:
        from dailies import scope
    except ModuleNotFoundError as exc:
        if exc.name == "dailies.scope":
            return
        raise
    result = scope.after_scan(work)
    if result is not None:
        print(f"scope: {result['rules']} rules re-applied | {result['in_scope']} clips in scope, "
              f"{result['excluded']} excluded", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    code = int(args.func(args) or 0)
    if args.stage == "scan" and code == 0:
        _reapply_scope(args.work)
    return code


if __name__ == "__main__":
    sys.exit(main())

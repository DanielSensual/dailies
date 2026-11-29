"""Command line entry point: `python3 -m dailies <stage> ...`."""

from __future__ import annotations

import argparse
import importlib
import sys

# Stage modules, in pipeline order. A stage that is not built yet is skipped.
STAGES = ["scan", "mezz", "reels", "watch", "ask", "cut", "receipt"]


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


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.func(args) or 0)


if __name__ == "__main__":
    sys.exit(main())

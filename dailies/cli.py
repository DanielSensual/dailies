"""Dailies command line shell (brief B20)."""

from __future__ import annotations

import argparse
import importlib
import sys

STAGES = (
    "scan",
    "scope",
    "mezz",
    "reels",
    "watch",
    "ask",
    "cut",
    "receipt",
    "accuracy",
    "serve",
    "mcp",
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="dailies",
        description="Muse Ember watches every clip you ever shot.",
    )
    subparsers = parser.add_subparsers(dest="stage", required=True)
    for name in STAGES:
        mod_name = f"dailies.{name}"
        try:
            module = importlib.import_module(mod_name)
        except ModuleNotFoundError as exc:
            if exc.name == mod_name:
                continue
            raise
        module.add_parser(subparsers)
    return parser


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    code = args.func(args)
    code = 0 if code is None else int(code)
    if args.stage == "scan" and code == 0:
        try:
            scope = importlib.import_module("dailies.scope")
        except ModuleNotFoundError as exc:
            if exc.name == "dailies.scope":
                return code
            raise
        result = scope.after_scan(args.work)
        if result is not None:
            print(
                f"scope: {result['rules']} rules re-applied | "
                f"{result['in_scope']} clips in scope, {result['excluded']} excluded",
                file=sys.stderr,
            )
    return code

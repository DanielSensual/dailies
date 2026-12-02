# Brief B20 — the command line shell, `dailies/cli.py`

Until now this file was written by the director. Now you write it: **`dailies/cli.py`**, plus the two tiny files that start it, **`dailies/__main__.py`** and **`dailies/__init__.py`**. Those three are the only files you may create or edit. They are not in the working tree; do not look for older copies in the git history. Read `docs/SPEC.md`, `tests/test_cli.py` and the `add_parser` and `run` functions at the bottom of `dailies/scan.py` and `dailies/scope.py` first.

## What it does

`python3 -m dailies <stage> ...` and the installed `dailies` command (`dailies.cli:main`, see `pyproject.toml`) both end up in `cli.main`.

- `STAGES`: the stage names in pipeline order: `scan`, `scope`, `mezz`, `reels`, `watch`, `ask`, `cut`, `receipt`, `accuracy`, `serve`, `mcp`.
- Every stage is a module `dailies.<name>` with `add_parser(subparsers)`, which registers its own sub-command and sets `func` to the function that runs it (`func(args)` returns an exit code or None).
- `build_parser() -> argparse.ArgumentParser`: program name `dailies`, a one-line description of the product, a required sub-command stored as `stage`. Import each stage with `importlib.import_module` (the tests patch `cli.importlib.import_module`) and let it add its parser. A stage whose module does not exist is skipped, so a half-built checkout still runs; but a `ModuleNotFoundError` for any *other* module (a broken import inside a stage) must not be hidden: re-raise it. Tell the two apart with the exception's `name`.
- `main(argv=None) -> int`: parse, run the stage, return its exit code as an int (None means 0).
- After a `scan` that returned 0, the owner's scope rules must be applied again, because scan's own duplicate rule can hand the original back to an excluded copy. Call `dailies.scope.after_scan(args.work)`. When it returns a dict, print exactly one line to stderr: `scope: <rules> rules re-applied | <in_scope> clips in scope, <excluded> excluded`. When it returns None (no rules) print nothing. If the `dailies.scope` module itself does not exist, skip this step silently. Never do it after a scan that failed.
- `__main__.py` runs `main()` and exits with its code. `__init__.py` holds a one-line docstring and `__version__ = "0.1.0"`.

## Notes

- Standard library only. No network. Keep it small: this is a shell, the stages do the work.

## Done means

Run this and make every test pass. Do not edit the tests.

```
python3 -m unittest discover -s tests -p "test_cli.py" -v
python3 -m unittest discover -s tests -p "test_scope.py"
python3 -m unittest discover -s tests -p "test_scan.py"
```

Then commit only your files (the `-- dailies/cli.py dailies/__main__.py dailies/__init__.py` at the end matters):

```
git add dailies/cli.py dailies/__main__.py dailies/__init__.py
git commit --author="Muse Code (muse-ember-1.0) <muse-code@invalid>" -m "B20 cli: the command line shell and entry points, rewritten by Muse Code" -- dailies/cli.py dailies/__main__.py dailies/__init__.py
```

If the commit fails because of `index.lock`, wait 3 seconds and try again (up to 5 times).

Never edit any other file. Never make a network call. If you believe a test or the spec is wrong, stop and report it. The first line of your final answer must be `STATUS: COMMITTED <hash>` or `STATUS: BLOCKED <reason>`, followed by at most 8 lines. Never claim a result you did not run.

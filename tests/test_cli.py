"""Acceptance tests for the command line shell `dailies/cli.py` (brief B20). No network."""

from __future__ import annotations

import contextlib
import io
import os
import subprocess
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import helpers  # noqa: E402
from dailies import cli, db, scope  # noqa: E402

STAGES = ["scan", "scope", "mezz", "reels", "watch", "ask", "cut", "receipt", "accuracy", "serve", "mcp"]


def run(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-m", "dailies", *args], cwd=helpers.REPO,
                          capture_output=True, text=True, timeout=120)


class CliTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = helpers.tmpdir("cli")
        self.addCleanup(helpers.rmtree, self.tmp)

    def test_stages_in_pipeline_order(self) -> None:
        self.assertEqual(list(cli.STAGES), STAGES)

    def test_help_lists_every_stage(self) -> None:
        done = run("--help")
        self.assertEqual(done.returncode, 0)
        for name in STAGES:
            self.assertIn(name, done.stdout)

    def test_no_stage_is_a_usage_error(self) -> None:
        done = run()
        self.assertEqual(done.returncode, 2)
        self.assertIn("usage", done.stderr.lower())

    def test_unknown_stage_is_a_usage_error(self) -> None:
        self.assertEqual(run("explode").returncode, 2)

    def test_a_stage_that_is_not_built_is_skipped(self) -> None:
        real = cli.importlib.import_module

        def fake(name: str, *a, **k):
            if name == "dailies.cut":
                raise ModuleNotFoundError("No module named 'dailies.cut'", name="dailies.cut")
            return real(name, *a, **k)

        with mock.patch.object(cli.importlib, "import_module", side_effect=fake):
            parser = cli.build_parser()
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit):
            parser.parse_args(["cut", "--work", self.tmp])
        self.assertEqual(parser.parse_args(["scope", "--work", self.tmp]).stage, "scope")

    def test_a_broken_import_inside_a_stage_is_not_hidden(self) -> None:
        real = cli.importlib.import_module

        def fake(name: str, *a, **k):
            if name == "dailies.cut":
                raise ModuleNotFoundError("No module named 'nope'", name="nope")
            return real(name, *a, **k)

        with mock.patch.object(cli.importlib, "import_module", side_effect=fake):
            with self.assertRaises(ModuleNotFoundError):
                cli.build_parser()

    def test_main_returns_the_stage_exit_code(self) -> None:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(cli.main(["scope", "--work", self.tmp]), 0)
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["scope", "--work", self.tmp, "--include", "relative/*.mp4"]), 1)

    def test_scope_is_reapplied_after_a_scan(self) -> None:
        """A scan can hand the original back to an excluded copy; the owner's rules must win again."""
        work = os.path.join(self.tmp, "w")
        keep = os.path.join(self.tmp, "footage", "mine")
        client = os.path.join(self.tmp, "footage", "client")
        helpers.make_clip(os.path.join(keep, "a.mp4"), seconds=3.0)
        helpers.make_clip(os.path.join(client, "b.mp4"), seconds=3.0, size="320x180")
        conn = db.connect(work)
        scope.add_rule(conn, "exclude", client)
        conn.close()
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            code = cli.main(["scan", os.path.join(self.tmp, "footage"), "--work", work, "--min-size-mb", "0"])
        self.assertEqual(code, 0)
        self.assertIn("scope:", err.getvalue())
        self.assertIn("1 clips in scope", err.getvalue())
        conn = db.connect(work)
        self.addCleanup(conn.close)
        rows = {os.path.basename(r["path"]): r["skip_reason"] for r in conn.execute("SELECT path, skip_reason FROM clips")}
        self.assertEqual(rows, {"a.mp4": None, "b.mp4": "excluded"})

    def test_no_scope_line_without_rules_and_none_after_a_failed_scan(self) -> None:
        work = os.path.join(self.tmp, "w2")
        helpers.make_clip(os.path.join(self.tmp, "f2", "a.mp4"), seconds=3.0)
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["scan", os.path.join(self.tmp, "f2"), "--work", work, "--min-size-mb", "0"]), 0)
        self.assertNotIn("scope:", err.getvalue())
        with mock.patch.object(scope, "after_scan") as after, mock.patch("dailies.scan.run", return_value=3):
            code = cli.main(["scan", os.path.join(self.tmp, "f2"), "--work", work])
        self.assertEqual(code, 3)
        self.assertFalse(after.called)


if __name__ == "__main__":
    unittest.main()

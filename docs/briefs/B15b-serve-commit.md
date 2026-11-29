# Brief B15b — run the serve tests and commit

In the previous session (brief B15, `docs/briefs/B15-serve.md`) you wrote **`dailies/serve.py`** but could not run its tests: the sandbox refused to bind a socket on 127.0.0.1. This session's sandbox allows it.

1. Read `docs/briefs/B15-serve.md` and `tests/test_serve.py` again. Do not rewrite `dailies/serve.py` from scratch.
2. Run `python3 -m unittest discover -s tests -p "test_serve.py" -v`.
3. If a test fails, fix `dailies/serve.py` only, and run the tests again until they all pass.
4. Commit only that file (the `-- dailies/serve.py` at the end matters: another session may share the index):

```
git add dailies/serve.py
git commit --author="Muse Code (muse-ember-1.0) <muse-code@invalid>" -m "B15 serve: the local page's server, JSON API and range-capable media" -- dailies/serve.py
```

If the commit fails because of `index.lock`, wait 3 seconds and try again (up to 5 times).

Never edit any other file. The only network use allowed is the tests' own server on 127.0.0.1. If you believe a test, `db.py` or the spec is wrong, stop and report it. The first line of your final answer must be `STATUS: COMMITTED <hash>` or `STATUS: BLOCKED <reason>`, followed by at most 8 lines. Never claim a result you did not run.

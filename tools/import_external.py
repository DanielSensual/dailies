"""Bring spend that happened outside a work directory's governor into its ledger.

The $10 budget is one number, but not every Muse Ember call went through the main
work directory's governor: the early calibration calls, the Muse Code build sessions,
the bake-off (which had its own small ledger) and a cache probe. This tool records all
of them as `external` rows so the governor's cap counts every cent.

It is idempotent: rows it wrote before are replaced, never duplicated.

    python3 tools/import_external.py --work /Volumes/DRIVE/_dailies \
        --calibration trace/calibration.jsonl --muse trace/muse-usage.jsonl \
        --ledger-db /Volumes/DRIVE/_dailies_bakeoff/catalog.sqlite --usage-jsonl probe.jsonl
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dailies import db  # noqa: E402
from dailies.governor import Governor  # noqa: E402

PREFIX = "ext:"


def usage_totals(rows: list[dict]) -> dict:
    """Sum Responses-API usage dicts."""
    total = {"calls": 0, "input_tokens": 0, "cached_tokens": 0, "output_tokens": 0, "reasoning_tokens": 0}
    for u in rows:
        total["calls"] += 1
        total["input_tokens"] += int(u.get("input_tokens") or 0)
        total["cached_tokens"] += int((u.get("input_tokens_details") or {}).get("cached_tokens") or u.get("cached_tokens") or 0)
        total["output_tokens"] += int(u.get("output_tokens") or 0)
        total["reasoning_tokens"] += int((u.get("output_tokens_details") or {}).get("reasoning_tokens") or u.get("reasoning_tokens") or 0)
    return total


def read_jsonl(path: str) -> list[dict]:
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip().startswith("{")]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--work", required=True)
    ap.add_argument("--cap", type=float, default=9.0)
    ap.add_argument("--calibration", help="JSONL of calibration calls, each with a `usage` dict")
    ap.add_argument("--muse", help="trace/muse-usage.jsonl written by tools/muse_usage.py")
    ap.add_argument("--ledger-db", action="append", default=[],
                    help="catalog.sqlite of another work dir (repeatable); PATH@ISO-TIME counts only rows from"
                         " that time on, for a work dir that started as a copy of this one")
    ap.add_argument("--usage-jsonl", action="append", default=[], help="JSONL with token counts per line (repeatable)")
    args = ap.parse_args()

    entries: list[tuple[str, str, dict, str]] = []  # (stage, ref, totals, note)
    if args.calibration:
        t = usage_totals([r["usage"] for r in read_jsonl(args.calibration) if r.get("usage")])
        entries.append(("calibration", PREFIX + "calibration", t, f"{t['calls']} calibration calls"))
    if args.muse:
        for r in read_jsonl(args.muse):
            entries.append(("build", PREFIX + f"muse:{r['brief']}:{r['session_id'][:8]}", r,
                            f"Muse Code session, {r['calls']} model calls"))
    for spec in args.ledger_db:
        # A copied catalog carries the original's ledger; PATH@SINCE skips the copied rows.
        path, _, since = spec.partition("@")
        other = sqlite3.connect(path)
        other.row_factory = sqlite3.Row
        name = os.path.basename(os.path.dirname(os.path.abspath(path)))
        where = "status != 'reserved'" + (" AND ts >= ?" if since else "")
        for row in other.execute(
                "SELECT stage, COUNT(*) calls, SUM(input_tokens) input_tokens, SUM(cached_tokens) cached_tokens,"
                " SUM(output_tokens) output_tokens, SUM(reasoning_tokens) reasoning_tokens, SUM(cost_usd) cost"
                f" FROM ledger WHERE {where} GROUP BY stage", (since,) if since else ()):
            # rows from a copy of this work dir keep their stage (ask, watch); other dirs were bake-offs
            entries.append((row["stage"] if since else "bakeoff", PREFIX + f"{name}:{row['stage']}", dict(row),
                            f"{row['calls']} {row['stage']} calls in {name}"))
        other.close()
    for path in args.usage_jsonl:
        rows = [r for r in read_jsonl(path) if "input_tokens" in r]
        t = usage_totals(rows)
        entries.append(("probe", PREFIX + "probe:" + os.path.basename(path), t, f"{t['calls']} probe calls"))

    conn = db.connect(args.work)
    conn.execute("DELETE FROM ledger WHERE status = 'external' AND ref LIKE ?", (PREFIX + "%",))
    conn.commit()
    conn.close()

    gov = Governor(args.work, cap_usd=args.cap)
    total = 0.0
    for stage, ref, t, note in entries:
        cost = gov.record(stage, ref, input_tokens=int(t.get("input_tokens") or 0),
                          cached_tokens=int(t.get("cached_tokens") or 0),
                          output_tokens=int(t.get("output_tokens") or 0),
                          reasoning_tokens=int(t.get("reasoning_tokens") or 0), note=note)
        total += cost
        print(f"{stage:12s} {ref:44s} ${cost:.4f}  {note}")
    print(f"external spend recorded: ${total:.4f} | ledger total ${gov.spent():.4f} of ${args.cap:.2f}")
    gov.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())

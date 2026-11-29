"""Summarise Muse Code build sessions into trace/muse-usage.jsonl (one line per session).

Reads the JSONL event streams that `muse exec --json` wrote to trace/muse/ and prices
them at Muse Ember's list rates. Run from the repository root: python3 tools/muse_usage.py
"""

from __future__ import annotations

import glob
import json
import os

IN_RATE, CACHED_RATE, OUT_RATE = 0.10, 0.004, 0.50  # USD per million tokens, requests up to 200K input


def session(path: str) -> dict | None:
    usage = terminal = configured = None
    first_ts = last_ts = None
    for line in open(path, encoding="utf-8", errors="replace"):
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        ts = event.get("recorded_at")
        first_ts = first_ts or ts
        last_ts = ts or last_ts
        kind = event.get("payload_type") or ""
        if kind == "run.usage":
            usage = event["payload"]
        elif kind == "run.model.configured":
            configured = event["payload"]
        elif kind.startswith("run.terminal"):
            terminal = event["payload"]
    if not usage:
        return None
    name = os.path.basename(path)
    rows = []
    for m in usage.get("models", []):
        cost = ((m["input_tokens"] - m["cached_tokens"]) * IN_RATE + m["cached_tokens"] * CACHED_RATE
                + m["output_tokens"] * OUT_RATE) / 1e6
        rows.append({
            "stage": "build", "tool": "muse-code", "brief": name.split("-")[0],
            "session_id": name.split("-", 1)[1].rsplit(".", 1)[0],
            "started": first_ts, "ended": last_ts,
            "model": m["model"], "configured_model": (configured or {}).get("model_id"),
            "calls": m["calls"], "input_tokens": m["input_tokens"], "cached_tokens": m["cached_tokens"],
            "output_tokens": m["output_tokens"], "reasoning_tokens": m["reasoning_tokens"],
            "cost_usd": round(cost, 6), "result": ((terminal or {}).get("text") or "").splitlines()[:1],
        })
    return rows


def main() -> None:
    out = []
    for path in sorted(glob.glob("trace/muse/*.jsonl")):
        out.extend(session(path) or [])
    out.sort(key=lambda r: r["started"] or "")
    with open("trace/muse-usage.jsonl", "w", encoding="utf-8") as f:
        for row in out:
            f.write(json.dumps(row) + "\n")
    total = sum(r["cost_usd"] for r in out)
    for r in out:
        print(f"{r['brief']:6s} {r['model']} calls={r['calls']:3d} in={r['input_tokens']:>9,} "
              f"cached={r['cached_tokens']:>9,} out={r['output_tokens']:>7,} ${r['cost_usd']:.4f}")
    print(f"total ${total:.4f} over {len(out)} sessions")


if __name__ == "__main__":
    main()

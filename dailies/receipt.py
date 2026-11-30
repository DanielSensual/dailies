"""Ledger as a till receipt, a page and a public trace (brief B10). Read-only."""

from __future__ import annotations

import html
import json
import os
import re
import sys

from dailies import db

BUDGET_USD = 10.0
WIDTH = 44


_CALLS_RE = re.compile(r"(\d+) (?:[a-z]+ )?calls\b")


def gather(work: str, cap_usd: float = 9.0) -> dict:
    conn = db.connect(work)
    try:
        def one(sql: str, params=()):
            row = conn.execute(sql, params).fetchone()
            return row[0] if row is not None else 0

        files = int(one("SELECT COUNT(*) FROM clips") or 0)
        usable = int(one("SELECT COUNT(*) FROM clips WHERE skip_reason IS NULL") or 0)
        duplicates = int(one("SELECT COUNT(*) FROM clips WHERE skip_reason = 'duplicate'") or 0)
        hours = float(one("SELECT COALESCE(SUM(duration), 0) FROM clips WHERE skip_reason IS NULL") or 0) / 3600.0
        proxies = int(one("SELECT COUNT(*) FROM mezz WHERE error IS NULL") or 0)
        reels = int(one("SELECT COUNT(*) FROM reels") or 0)
        reels_watched = int(one("SELECT COUNT(*) FROM watches WHERE status = 'ok'") or 0)
        hours_watched = float(
            one(
                "SELECT COALESCE(SUM(r.duration), 0) FROM watches w"
                " JOIN reels r ON r.id = w.reel_id WHERE w.status = 'ok'"
            )
            or 0
        ) / 3600.0
        clips_logged = int(one("SELECT COUNT(DISTINCT clip_id) FROM logs") or 0)
        moments = int(one("SELECT COUNT(*) FROM moments WHERE kind = 'moment'") or 0)
        lines = int(one("SELECT COUNT(*) FROM moments WHERE kind = 'quote'") or 0)

        rows = conn.execute(
            "SELECT stage, model, ts, input_tokens, cached_tokens, output_tokens, reasoning_tokens, cost_usd,"
            " status, note FROM ledger WHERE status != 'reserved' ORDER BY id ASC"
        ).fetchall()

        stages: list[dict] = []
        by_stage: dict[str, dict] = {}
        calls = 0
        input_tokens = 0
        cached_tokens = 0
        output_tokens = 0
        reasoning_tokens = 0
        total_usd = 0.0
        models_set: set[str] = set()
        first_ts: str | None = None
        last_ts: str | None = None

        for r in rows:
            stage = str(r["stage"])
            model = r["model"]
            ts = r["ts"]
            inp = int(r["input_tokens"] or 0)
            cached = int(r["cached_tokens"] or 0)
            outp = int(r["output_tokens"] or 0)
            reason = int(r["reasoning_tokens"] or 0)
            cost = float(r["cost_usd"] or 0)
            # An imported (external) row stands for many calls; its note says how many.
            n_calls = 1
            if r["status"] == "external":
                m = _CALLS_RE.search(str(r["note"] or ""))
                if m:
                    n_calls = int(m.group(1))

            entry = by_stage.get(stage)
            if entry is None:
                entry = {
                    "stage": stage,
                    "calls": 0,
                    "input_tokens": 0,
                    "cached_tokens": 0,
                    "output_tokens": 0,
                    "reasoning_tokens": 0,
                    "cost_usd": 0.0,
                }
                by_stage[stage] = entry
                stages.append(entry)

            entry["calls"] += n_calls
            entry["input_tokens"] += inp
            entry["cached_tokens"] += cached
            entry["output_tokens"] += outp
            entry["reasoning_tokens"] += reason
            entry["cost_usd"] += cost

            calls += n_calls
            input_tokens += inp
            cached_tokens += cached
            output_tokens += outp
            reasoning_tokens += reason
            total_usd += cost

            if model is not None:
                models_set.add(str(model))
            if ts is not None:
                ts_str = str(ts)
                if first_ts is None or ts_str < first_ts:
                    first_ts = ts_str
                if last_ts is None or ts_str > last_ts:
                    last_ts = ts_str

        cached_share = (cached_tokens / input_tokens) if input_tokens else 0.0
        watch_cost = 0.0
        for s in stages:
            if s["stage"] == "watch":
                watch_cost = float(s["cost_usd"])
                break
        per_hour_usd = (watch_cost / hours_watched) if hours_watched else 0.0

        cap = float(cap_usd)
        return {
            "files": int(files),
            "usable": int(usable),
            "duplicates": int(duplicates),
            "hours": float(hours),
            "proxies": int(proxies),
            "reels": int(reels),
            "reels_watched": int(reels_watched),
            "hours_watched": float(hours_watched),
            "clips_logged": int(clips_logged),
            "moments": int(moments),
            "lines": int(lines),
            "stages": stages,
            "calls": int(calls),
            "input_tokens": int(input_tokens),
            "cached_tokens": int(cached_tokens),
            "output_tokens": int(output_tokens),
            "reasoning_tokens": int(reasoning_tokens),
            "total_usd": float(total_usd),
            "cached_share": float(cached_share),
            "cap_usd": float(cap),
            "budget_usd": float(BUDGET_USD),
            "unspent_usd": float(BUDGET_USD - total_usd),
            "per_hour_usd": float(per_hour_usd),
            "models": sorted(models_set),
            "first_ts": first_ts,
            "last_ts": last_ts,
        }
    finally:
        conn.close()


def _row(label: str, value: str) -> str:
    gap = WIDTH - len(label) - len(value)
    if gap < 1:
        gap = 1
        # Truncate label if needed to stay within WIDTH
        max_label = WIDTH - len(value) - 1
        if max_label < 0:
            max_label = 0
        if len(label) > max_label:
            label = label[:max_label]
        gap = WIDTH - len(label) - len(value)
    return label + " " * gap + value


def render_text(data: dict) -> str:
    out: list[str] = []
    out.append("=" * WIDTH)
    out.append("DAILIES".center(WIDTH))
    out.append("every clip on the drive, watched by".center(WIDTH))
    models = data.get("models") or []
    model_line = ", ".join(str(m) for m in models) if models else "no calls yet"
    out.append(model_line.center(WIDTH))
    out.append("=" * WIDTH)
    out.append(_row("video files found", f"{int(data.get('files', 0)):,}"))
    out.append(_row("usable clips", f"{int(data.get('usable', 0)):,}"))
    out.append(_row("hours of footage", f"{float(data.get('hours', 0.0)):.1f}"))
    out.append(_row("reels watched", f"{int(data.get('reels_watched', 0)):,}/{int(data.get('reels', 0)):,}"))
    out.append(_row("moments logged", f"{int(data.get('moments', 0)):,}"))
    out.append(_row("spoken lines logged", f"{int(data.get('lines', 0)):,}"))
    out.append("-" * WIDTH)
    # Header for the stage table (same column widths as stage rows).
    out.append(f"{'':<12}{'calls':>8}{'tokens':>10}{'usd':>14}")
    stages = data.get("stages") or []
    for s in stages:
        stage = str(s.get("stage", ""))
        calls_str = f"{int(s.get('calls', 0)):,}"
        tok_str = f"{int(s.get('input_tokens', 0)) / 1_000_000:.1f}M"
        usd_str = f"{float(s.get('cost_usd', 0.0)):.4f}"
        # Keep stage names short enough to fit; truncate only if overlong.
        stage_disp = stage if len(stage) <= 12 else stage[:12]
        out.append(f"{stage_disp:<12}{calls_str:>8}{tok_str:>10}{usd_str:>14}")
    out.append("-" * WIDTH)
    out.append(_row("input tokens", f"{int(data.get('input_tokens', 0)):,}"))
    out.append(_row("  served from cache", f"{float(data.get('cached_share', 0.0)) * 100.0:.1f}%"))
    out.append(_row("output tokens", f"{int(data.get('output_tokens', 0)):,}"))
    out.append("-" * WIDTH)
    out.append(_row("TOTAL", f"${float(data.get('total_usd', 0.0)):.4f}"))
    out.append(_row("budget", f"${float(data.get('budget_usd', BUDGET_USD)):.2f}"))
    out.append(_row("hard stop", f"${float(data.get('cap_usd', 9.0)):.2f}"))
    out.append(_row("unspent", f"${float(data.get('unspent_usd', BUDGET_USD)):.4f}"))
    out.append(_row("per hour watched", f"${float(data.get('per_hour_usd', 0.0)):.4f}"))
    out.append("=" * WIDTH)
    return "\n".join(out) + "\n"


def render_html(data: dict) -> str:
    text = render_text(data)
    escaped = html.escape(text)
    return (
        "<!doctype html>\n"
        '<html lang="en">\n'
        "<head>\n"
        '<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        "<title>DAILIES receipt</title>\n"
        "<style>\n"
        "html,body{margin:0;padding:0;}\n"
        "body{background:#22242a;color:#111;font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;"
        "display:flex;justify-content:center;align-items:flex-start;min-height:100vh;padding:32px 16px;box-sizing:border-box;}\n"
        ".receipt{background:#fff;color:#111;width:100%;max-width:480px;margin:0 auto;padding:24px 20px;"
        "box-shadow:0 10px 36px rgba(0,0,0,0.45),0 2px 8px rgba(0,0,0,0.3);border-radius:2px;}\n"
        "pre{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:13px;line-height:1.35;"
        "margin:0;white-space:pre-wrap;word-break:break-all;}\n"
        "</style>\n"
        "</head>\n"
        "<body>\n"
        '<div class="receipt">\n'
        "<pre>" + escaped + "</pre>\n"
        "</div>\n"
        "</body>\n"
        "</html>\n"
    )


def export_trace(work: str, path: str) -> int:
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    conn = db.connect(work)
    try:
        rows = conn.execute(
            "SELECT id, ts, stage, ref, model, status, input_tokens, cached_tokens,"
            " output_tokens, reasoning_tokens, cost_usd, response_id, latency, error, note"
            " FROM ledger WHERE status != 'reserved' ORDER BY id ASC"
        ).fetchall()
        keys = [
            "id", "ts", "stage", "ref", "model", "status", "input_tokens", "cached_tokens",
            "output_tokens", "reasoning_tokens", "cost_usd", "response_id", "latency", "error", "note",
        ]
        count = 0
        with open(path, "w", encoding="utf-8") as f:
            for r in rows:
                obj = {k: r[k] for k in keys}
                f.write(json.dumps(obj) + "\n")
                count += 1
        return int(count)
    finally:
        conn.close()


def add_parser(subparsers) -> None:
    parser = subparsers.add_parser("receipt", help="Print the ledger as a till receipt")
    parser.add_argument("--work", required=True, help="Work directory")
    parser.add_argument("--cap", type=float, default=9.0, dest="cap")
    parser.add_argument("--html", default=None, dest="html")
    parser.add_argument("--trace", default=None, dest="trace")
    parser.set_defaults(func=run)


def run(args) -> int:
    try:
        work = getattr(args, "work")
        cap = getattr(args, "cap", 9.0)
        if cap is None:
            cap = 9.0
        data = gather(work, cap_usd=float(cap))
        print(render_text(data))
        html_path = getattr(args, "html", None)
        if html_path:
            parent = os.path.dirname(os.path.abspath(html_path))
            if parent:
                os.makedirs(parent, exist_ok=True)
            with open(html_path, "w", encoding="utf-8") as f:
                f.write(render_html(data))
        trace_path = getattr(args, "trace", None)
        if trace_path:
            export_trace(work, trace_path)
    except Exception as exc:
        print(f"receipt: error: {exc}", file=sys.stderr)
        return 1
    return 0

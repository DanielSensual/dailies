"""Accuracy: timecode validation from raw replies + hand-checked sample (brief B14)."""

from __future__ import annotations

import json
import math
import random
import sys

from dailies import db, watch

VERDICTS = ("right", "off_time", "wrong")


def tc_validation(conn) -> dict:
    checked = 0
    valid = 0
    unparseable = 0
    out_of_range = 0
    bad_clip = 0
    watch_checked = 0
    watch_valid = 0
    speech_checked = 0
    speech_valid = 0

    items_cache: dict = {}

    def get_item(reel_id, seq):
        if reel_id not in items_cache:
            d = {}
            try:
                rows = conn.execute(
                    "SELECT seq, reel_start, reel_end FROM reel_items WHERE reel_id=?",
                    (reel_id,),
                ).fetchall()
            except Exception:
                rows = []
            for r in rows:
                try:
                    d[int(r["seq"])] = (float(r["reel_start"]), float(r["reel_end"]))
                except Exception:
                    continue
            items_cache[reel_id] = d
        return items_cache[reel_id].get(seq)

    def classify(item, tc):
        nonlocal unparseable, out_of_range, valid
        if item is None:
            return "bad_clip"
        reel_start, reel_end = item
        t = watch.parse_tc(tc)
        if t is None:
            unparseable += 1
            return "unparseable"
        if t < reel_start - 1.0 or t > reel_end + 1.0:
            out_of_range += 1
            return "out_of_range"
        valid += 1
        return "valid"

    # Watches
    for row in conn.execute("SELECT reel_id, raw FROM watches WHERE status='ok'").fetchall():
        raw = row["raw"]
        if raw is None:
            continue
        try:
            payload = json.loads(raw)
        except Exception:
            continue
        if not isinstance(payload, dict):
            continue
        clips = payload.get("clips")
        if not isinstance(clips, list):
            continue
        reel_id = row["reel_id"]
        for entry in clips:
            if not isinstance(entry, dict):
                continue
            n = entry.get("n")
            if not isinstance(n, int) or isinstance(n, bool):
                continue
            item = get_item(reel_id, n - 1)
            for field in ("moments", "quotes"):
                lst = entry.get(field)
                if not isinstance(lst, list):
                    continue
                for el in lst:
                    tc = el.get("tc") if isinstance(el, dict) else None
                    watch_checked += 1
                    checked += 1
                    res = classify(item, tc)
                    if res == "bad_clip":
                        bad_clip += 1
                    elif res == "valid":
                        watch_valid += 1

    # Passes (speech)
    for row in conn.execute("SELECT reel_id, raw FROM passes WHERE status='ok'").fetchall():
        raw = row["raw"]
        if raw is None:
            continue
        try:
            payload = json.loads(raw)
        except Exception:
            continue
        if not isinstance(payload, dict):
            continue
        hits = payload.get("hits")
        if not isinstance(hits, list):
            continue
        reel_id = row["reel_id"]
        for hit in hits:
            speech_checked += 1
            checked += 1
            if isinstance(hit, dict):
                n = hit.get("n")
                tc = hit.get("tc")
            else:
                n = None
                tc = None
            item = None
            if isinstance(n, int) and not isinstance(n, bool):
                item = get_item(reel_id, n - 1)
            res = classify(item, tc)
            if res == "bad_clip":
                bad_clip += 1
            elif res == "valid":
                speech_valid += 1

    share = (valid / checked) if checked else None
    watch_share = (watch_valid / watch_checked) if watch_checked else None
    speech_share = (speech_valid / speech_checked) if speech_checked else None
    return {
        "checked": checked,
        "valid": valid,
        "unparseable": unparseable,
        "out_of_range": out_of_range,
        "bad_clip": bad_clip,
        "share": share,
        "by_pass": {
            "watch": {"checked": watch_checked, "valid": watch_valid, "share": watch_share},
            "speech": {"checked": speech_checked, "valid": speech_valid, "share": speech_share},
        },
    }


def labels(conn, name: str = "v1") -> list[dict]:
    rows = conn.execute(
        "SELECT l.id, l.sample, l.claim, l.clip_id, l.reel_id, l.seq, l.moment_id,"
        " l.src_time, l.text, l.verdict, l.note, l.marked_at,"
        " c.relpath, c.duration,"
        " ri.src_start AS item_start, ri.src_end AS item_end"
        " FROM labels l"
        " LEFT JOIN clips c ON c.id = l.clip_id"
        " LEFT JOIN reel_items ri ON ri.reel_id = l.reel_id AND ri.seq = l.seq"
        " WHERE l.sample=? ORDER BY l.id",
        (name,),
    ).fetchall()
    return [dict(r) for r in rows]


def _one_label(conn, label_id: int):
    row = conn.execute(
        "SELECT l.id, l.sample, l.claim, l.clip_id, l.reel_id, l.seq, l.moment_id,"
        " l.src_time, l.text, l.verdict, l.note, l.marked_at,"
        " c.relpath, c.duration,"
        " ri.src_start AS item_start, ri.src_end AS item_end"
        " FROM labels l"
        " LEFT JOIN clips c ON c.id = l.clip_id"
        " LEFT JOIN reel_items ri ON ri.reel_id = l.reel_id AND ri.seq = l.seq"
        " WHERE l.id=?",
        (label_id,),
    ).fetchone()
    return dict(row) if row is not None else None


def sample(conn, n: int = 40, *, name: str = "v1", seed: int = 7) -> list[dict]:
    existing = conn.execute(
        "SELECT id FROM labels WHERE sample=? LIMIT 1", (name,)
    ).fetchone()
    if existing is not None:
        return labels(conn, name)

    # Preload reel_items src_start lookup for summaries
    src_start_by_key = {}
    for r in conn.execute("SELECT reel_id, seq, src_start FROM reel_items").fetchall():
        try:
            src_start_by_key[(int(r["reel_id"]), int(r["seq"]))] = float(r["src_start"])
        except Exception:
            continue

    summary_pool = []
    for r in conn.execute(
        "SELECT l.reel_id, l.seq, l.clip_id, l.summary FROM logs l"
        " JOIN clips c ON c.id = l.clip_id"
        " WHERE (c.skip_reason IS NULL OR c.skip_reason <> 'excluded')"
        " AND l.summary IS NOT NULL AND l.summary <> ''"
        " ORDER BY l.reel_id, l.seq"
    ).fetchall():
        src_time = src_start_by_key.get((int(r["reel_id"]), int(r["seq"])))
        summary_pool.append({
            "claim": "summary",
            "clip_id": int(r["clip_id"]),
            "reel_id": int(r["reel_id"]),
            "seq": int(r["seq"]),
            "moment_id": None,
            "src_time": src_time,
            "text": r["summary"],
        })

    moment_pool = []
    for r in conn.execute(
        "SELECT m.id, m.reel_id, m.seq, m.clip_id, m.src_time, m.text FROM moments m"
        " JOIN clips c ON c.id = m.clip_id"
        " WHERE m.kind='moment' AND (c.skip_reason IS NULL OR c.skip_reason <> 'excluded')"
        " ORDER BY m.id"
    ).fetchall():
        moment_pool.append({
            "claim": "moment",
            "clip_id": int(r["clip_id"]),
            "reel_id": int(r["reel_id"]),
            "seq": int(r["seq"]),
            "moment_id": int(r["id"]),
            "src_time": float(r["src_time"]) if r["src_time"] is not None else None,
            "text": r["text"],
        })

    quote_pool = []
    for r in conn.execute(
        "SELECT m.id, m.reel_id, m.seq, m.clip_id, m.src_time, m.text FROM moments m"
        " JOIN clips c ON c.id = m.clip_id"
        " WHERE m.kind='quote' AND (c.skip_reason IS NULL OR c.skip_reason <> 'excluded')"
        " ORDER BY m.id"
    ).fetchall():
        quote_pool.append({
            "claim": "quote",
            "clip_id": int(r["clip_id"]),
            "reel_id": int(r["reel_id"]),
            "seq": int(r["seq"]),
            "moment_id": int(r["id"]),
            "src_time": float(r["src_time"]) if r["src_time"] is not None else None,
            "text": r["text"],
        })

    summary_q = n // 4
    quote_q = n // 4
    moment_q = n - summary_q - quote_q

    rng = random.Random(seed)
    picks = []
    picks.extend(rng.sample(summary_pool, min(summary_q, len(summary_pool))))
    picks.extend(rng.sample(moment_pool, min(moment_q, len(moment_pool))))
    picks.extend(rng.sample(quote_pool, min(quote_q, len(quote_pool))))
    rng.shuffle(picks)

    for p in picks:
        conn.execute(
            "INSERT INTO labels (sample, claim, clip_id, reel_id, seq, moment_id, src_time, text)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (name, p["claim"], p["clip_id"], p["reel_id"], p["seq"], p["moment_id"], p["src_time"], p["text"]),
        )
    conn.commit()
    return labels(conn, name)


def mark(conn, label_id: int, verdict: str | None, note: str | None = None) -> dict | None:
    if verdict is not None and verdict not in VERDICTS:
        raise ValueError(f"verdict must be one of {VERDICTS} or None: {verdict!r}")
    row = conn.execute("SELECT id FROM labels WHERE id=?", (label_id,)).fetchone()
    if row is None:
        return None
    marked_at = db.now() if verdict is not None else None
    conn.execute(
        "UPDATE labels SET verdict=?, note=?, marked_at=? WHERE id=?",
        (verdict, note, marked_at, label_id),
    )
    conn.commit()
    return _one_label(conn, label_id)


def _part(rows) -> dict:
    marked = sum(1 for r in rows if r.get("verdict") is not None)
    right = sum(1 for r in rows if r.get("verdict") == "right")
    off_time = sum(1 for r in rows if r.get("verdict") == "off_time")
    wrong = sum(1 for r in rows if r.get("verdict") == "wrong")
    if marked == 0:
        return {
            "marked": 0,
            "right": 0,
            "off_time": 0,
            "wrong": 0,
            "precision": None,
            "precision_low": None,
            "precision_high": None,
            "content_precision": None,
        }
    precision = right / marked
    content_precision = (right + off_time) / marked
    z = 1.96
    k = right
    n = marked
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    low = max(0.0, c - h)
    high = min(1.0, c + h)
    return {
        "marked": marked,
        "right": right,
        "off_time": off_time,
        "wrong": wrong,
        "precision": precision,
        "precision_low": low,
        "precision_high": high,
        "content_precision": content_precision,
    }


def report(conn, name: str = "v1") -> dict:
    rows = labels(conn, name)
    total = len(rows)
    marked = sum(1 for r in rows if r.get("verdict") is not None)
    by_claim = {
        "summary": _part([r for r in rows if r.get("claim") == "summary"]),
        "moment": _part([r for r in rows if r.get("claim") == "moment"]),
        "quote": _part([r for r in rows if r.get("claim") == "quote"]),
    }
    overall = _part(rows)
    return {
        "sample": name,
        "total": total,
        "marked": marked,
        "by_claim": by_claim,
        "overall": overall,
        "timecodes": tc_validation(conn),
    }


def format_report(rep: dict) -> str:
    lines = []
    for kind in ("summary", "moment", "quote"):
        part = rep.get("by_claim", {}).get(kind, {})
        m = part.get("marked", 0)
        if part.get("precision") is None:
            lines.append(f"{kind}: marked {m}, precision not marked yet")
        else:
            lines.append(
                f"{kind}: marked {m}, precision {part['precision'] * 100:.1f}%"
                f" [{part['precision_low'] * 100:.1f}%-{part['precision_high'] * 100:.1f}%],"
                f" content precision {part['content_precision'] * 100:.1f}%"
            )
    o = rep.get("overall", {})
    m = o.get("marked", 0)
    if o.get("precision") is None:
        lines.append(f"overall: marked {m}, precision not marked yet")
    else:
        lines.append(
            f"overall: marked {m}, precision {o['precision'] * 100:.1f}%"
            f" [{o['precision_low'] * 100:.1f}%-{o['precision_high'] * 100:.1f}%],"
            f" content precision {o['content_precision'] * 100:.1f}%"
        )
    tc = rep.get("timecodes", {})
    valid = tc.get("valid", 0)
    checked = tc.get("checked", 0)
    share = tc.get("share")
    share_str = f"{share * 100:.1f}%" if share is not None else "n/a"
    lines.append(f"timecodes: {valid}/{checked} valid ({share_str})")
    return "\n".join(lines)


def add_parser(subparsers) -> None:
    parser = subparsers.add_parser("accuracy", help="Accuracy: timecode validation and hand-checked precision")
    parser.add_argument("--work", required=True, help="Work directory")
    parser.add_argument("--sample", type=int, default=None, help="Create sample of size N")
    parser.add_argument("--name", default="v1", help="Sample name")
    parser.add_argument("--seed", type=int, default=7, help="Sample seed")
    parser.add_argument("--mark", nargs=2, metavar=("LABEL_ID", "VERDICT"), default=None)
    parser.add_argument("--note", default=None)
    parser.add_argument("--json", action="store_true")
    parser.set_defaults(func=run)


def run(args) -> int:
    work = getattr(args, "work")
    name = getattr(args, "name", "v1") or "v1"
    seed = getattr(args, "seed", 7)
    if seed is None:
        seed = 7
    sample_n = getattr(args, "sample", None)
    mark_arg = getattr(args, "mark", None)
    note = getattr(args, "note", None)
    want_json = bool(getattr(args, "json", False))

    conn = db.connect(work)
    try:
        if sample_n is not None:
            sample(conn, int(sample_n), name=name, seed=int(seed))
        if mark_arg is not None:
            label_id_raw, verdict_raw = mark_arg[0], mark_arg[1]
            verdict = None if verdict_raw == "none" else verdict_raw
            try:
                label_id = int(label_id_raw)
            except (TypeError, ValueError) as exc:
                print(str(exc), file=sys.stderr)
                return 1
            try:
                mark(conn, label_id, verdict, note=note)
            except ValueError as exc:
                print(str(exc), file=sys.stderr)
                return 1
        rep = report(conn, name)
        if want_json:
            print(json.dumps(rep))
        else:
            print(format_report(rep))
        return 0
    finally:
        conn.close()

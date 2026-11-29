"""Local keyword search over Ember's logs (brief B6). Read-only."""

from __future__ import annotations

import json
import re

_WORD_RE = re.compile(r"\w+")


def fts_query(groups: list[list[str]]) -> str:
    """Build a safe FTS5 MATCH expression from keyword groups."""
    group_exprs: list[str] = []
    if groups is None:
        return ""
    for group in groups:
        if not group:
            continue
        words: list[str] = []
        for term in group:
            if not isinstance(term, str):
                try:
                    term = str(term)
                except Exception:
                    continue
            for piece in _WORD_RE.findall(term.lower()):
                # Drop underscore-only pieces (e.g. "_" or "___").
                if piece.strip("_") == "":
                    continue
                # Also drop empty pieces (findall never yields empty, but be safe).
                if not piece:
                    continue
                words.append(piece)
        if words:
            group_exprs.append(
                "(" + " AND ".join(f'"{w}"' for w in words) + ")"
            )
    return " OR ".join(group_exprs)


def search(
    conn,
    groups: list[list[str]],
    *,
    kinds: list[str] | None = None,
    want: str = "any",
    limit: int = 60,
) -> list[dict]:
    """Run an FTS5 search and return result cards, best match first."""
    q = fts_query(groups)
    if not q:
        return []

    conditions = ["search MATCH ?"]
    params: list = [q]

    if want == "moments":
        conditions.append("search.kind = 'moment'")
    elif want == "quotes":
        conditions.append("search.kind = 'quote'")
    elif want == "clips":
        conditions.append("search.kind = 'clip'")

    if kinds:
        placeholders = ",".join("?" for _ in kinds)
        conditions.append(f"logs.kind IN ({placeholders})")
        params.extend(list(kinds))

    sql = (
        "SELECT search.kind AS s_kind,"
        " search.body AS body,"
        " bm25(search) AS rank,"
        " search.clip_id AS clip_id,"
        " search.reel_id AS reel_id,"
        " search.seq AS seq,"
        " search.src_time AS src_time,"
        " reel_items.reel_start AS reel_start,"
        " reel_items.src_start AS src_start,"
        " logs.kind AS clip_kind,"
        " logs.summary AS summary,"
        " clips.path AS path,"
        " clips.relpath AS relpath,"
        " clips.duration AS duration,"
        " clips.kind AS catalog_kind"
        " FROM search"
        " JOIN logs ON logs.reel_id = CAST(search.reel_id AS INTEGER)"
        "   AND logs.seq = CAST(search.seq AS INTEGER)"
        " JOIN reel_items ON reel_items.reel_id = CAST(search.reel_id AS INTEGER)"
        "   AND reel_items.seq = CAST(search.seq AS INTEGER)"
        " JOIN clips ON clips.id = CAST(search.clip_id AS INTEGER)"
        " WHERE " + " AND ".join(conditions) +
        " ORDER BY bm25(search) ASC, search.rowid ASC"
        " LIMIT ?"
    )
    params.append(int(limit))
    rows = conn.execute(sql, params).fetchall()
    out: list[dict] = []
    for row in rows:
        try:
            kind = row["s_kind"]
        except (IndexError, KeyError):
            kind = row[0]
        # Row access via keys (sqlite3.Row); handle both.
        def r(name, idx):
            try:
                return row[name]
            except Exception:
                return row[idx]

        s_kind = r("s_kind", 0)
        body = r("body", 1)
        rank = r("rank", 2)
        clip_id_raw = r("clip_id", 3)
        reel_id_raw = r("reel_id", 4)
        seq_raw = r("seq", 5)
        src_time_raw = r("src_time", 6)
        reel_start_raw = r("reel_start", 7)
        src_start_raw = r("src_start", 8)
        clip_kind = r("clip_kind", 9)
        summary = r("summary", 10)
        path = r("path", 11)
        relpath = r("relpath", 12)
        duration_raw = r("duration", 13)
        catalog_kind = r("catalog_kind", 14)

        src_time = float(src_time_raw) if src_time_raw is not None else 0.0
        reel_start = float(reel_start_raw) if reel_start_raw is not None else 0.0
        src_start = float(src_start_raw) if src_start_raw is not None else 0.0
        reel_time = reel_start + (src_time - src_start)
        duration = float(duration_raw) if duration_raw is not None else None
        out.append({
            "kind": s_kind,
            "text": body,
            "score": float(rank),
            "clip_id": int(clip_id_raw),
            "reel_id": int(reel_id_raw),
            "seq": int(seq_raw),
            "src_time": float(src_time),
            "reel_time": float(reel_time),
            "clip_kind": clip_kind,
            "summary": summary,
            "path": path,
            "relpath": relpath,
            "duration": duration,
            "catalog_kind": catalog_kind,
        })
    return out


def _decode_list(val) -> list:
    if val is None:
        return []
    if isinstance(val, list):
        return val
    try:
        parsed = json.loads(val) if isinstance(val, (str, bytes)) else val
    except Exception:
        return []
    return parsed if isinstance(parsed, list) else []


def clip_card(conn, clip_id: int) -> dict | None:
    """Everything known about one clip, or None if it does not exist."""
    try:
        clip_id_int = int(clip_id)
    except (TypeError, ValueError):
        return None
    clip = conn.execute(
        "SELECT * FROM clips WHERE id=?", (clip_id_int,)
    ).fetchone()
    if clip is None:
        return None

    def c(name):
        try:
            return clip[name]
        except Exception:
            return None

    duration_raw = c("duration")
    width_raw = c("width")
    height_raw = c("height")
    card: dict = {
        "clip_id": int(c("id")) if c("id") is not None else clip_id_int,
        "path": c("path"),
        "relpath": c("relpath"),
        "duration": float(duration_raw) if duration_raw is not None else None,
        "width": int(width_raw) if width_raw is not None else None,
        "height": int(height_raw) if height_raw is not None else None,
        "catalog_kind": c("kind"),
    }

    parts_rows = conn.execute(
        "SELECT reel_items.reel_id AS reel_id,"
        " reel_items.seq AS seq,"
        " reel_items.src_start AS src_start,"
        " reel_items.src_end AS src_end,"
        " logs.kind AS kind,"
        " logs.summary AS summary,"
        " logs.setting AS setting,"
        " logs.people AS people,"
        " logs.speech AS speech,"
        " logs.language AS language,"
        " logs.quality AS quality,"
        " logs.sounds AS sounds,"
        " logs.screen_text AS screen_text,"
        " logs.tags AS tags"
        " FROM reel_items"
        " JOIN logs ON logs.reel_id = reel_items.reel_id"
        "   AND logs.seq = reel_items.seq"
        " WHERE reel_items.clip_id = ?"
        " ORDER BY reel_items.src_start ASC",
        (clip_id_int,),
    ).fetchall()
    parts: list[dict] = []
    for pr in parts_rows:
        def pr_val(name):
            try:
                return pr[name]
            except Exception:
                return None

        src_start_raw = pr_val("src_start")
        src_end_raw = pr_val("src_end")
        parts.append({
            "reel_id": int(pr_val("reel_id")),
            "seq": int(pr_val("seq")),
            "src_start": float(src_start_raw) if src_start_raw is not None else None,
            "src_end": float(src_end_raw) if src_end_raw is not None else None,
            "kind": pr_val("kind"),
            "summary": pr_val("summary"),
            "setting": pr_val("setting"),
            "people": pr_val("people"),
            "speech": pr_val("speech"),
            "language": pr_val("language"),
            "quality": _decode_list(pr_val("quality")),
            "sounds": _decode_list(pr_val("sounds")),
            "screen_text": _decode_list(pr_val("screen_text")),
            "tags": _decode_list(pr_val("tags")),
        })
    card["parts"] = parts

    moment_rows = conn.execute(
        "SELECT kind AS kind, src_time AS src_time, reel_id AS reel_id,"
        " reel_time AS reel_time, text AS text"
        " FROM moments WHERE clip_id = ? ORDER BY src_time ASC",
        (clip_id_int,),
    ).fetchall()
    moments: list[dict] = []
    for mr in moment_rows:
        def mr_val(name):
            try:
                return mr[name]
            except Exception:
                return None

        moments.append({
            "kind": mr_val("kind"),
            "src_time": float(mr_val("src_time")),
            "reel_id": int(mr_val("reel_id")),
            "reel_time": float(mr_val("reel_time")),
            "text": mr_val("text"),
        })
    card["moments"] = moments
    return card


def stats(conn) -> dict:
    """Catalog-wide counts over logs/moments/reels."""
    n_clips = conn.execute(
        "SELECT COUNT(DISTINCT clip_id) FROM logs"
    ).fetchone()[0]
    n_reels = conn.execute(
        "SELECT COUNT(DISTINCT reel_id) FROM logs"
    ).fetchone()[0]
    total = conn.execute(
        "SELECT COALESCE(SUM(duration), 0) FROM reels"
        " WHERE id IN (SELECT DISTINCT reel_id FROM logs)"
    ).fetchone()[0]
    n_moments = conn.execute(
        "SELECT COUNT(*) FROM moments WHERE kind='moment'"
    ).fetchone()[0]
    n_quotes = conn.execute(
        "SELECT COUNT(*) FROM moments WHERE kind='quote'"
    ).fetchone()[0]
    kind_rows = conn.execute(
        "SELECT kind AS kind, COUNT(*) AS n FROM logs GROUP BY kind"
    ).fetchall()
    kinds: dict = {}
    for kr in kind_rows:
        try:
            k = kr["kind"]
            n = kr["n"]
        except Exception:
            k = kr[0]
            n = kr[1]
        kinds[k] = int(n)
    return {
        "clips_logged": int(n_clips),
        "reels_logged": int(n_reels),
        "hours_logged": float(total) / 3600.0,
        "moments": int(n_moments),
        "quotes": int(n_quotes),
        "kinds": kinds,
    }

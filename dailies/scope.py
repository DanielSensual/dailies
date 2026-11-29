"""Footage-owner scope: include/exclude rules applied to the catalog (brief B11)."""

from __future__ import annotations

import argparse
import fnmatch
import json
import os
import sys

from dailies import db

_UNTOUCHED_REASONS = ("too_short", "graphics", "unreadable")


def is_glob(pattern) -> bool:
    return any(c in pattern for c in "*?[")


def matches(pattern, path) -> bool:
    if is_glob(pattern):
        return fnmatch.fnmatchcase(path, pattern)
    return path == pattern or path.startswith(pattern + "/")


def _deciding(rules, path):
    decided = None
    for rule in rules:
        if matches(rule["pattern"], path):
            decided = rule
    return decided


def in_scope(rules, path) -> bool:
    decided = _deciding(rules, path)
    if decided is None:
        return not any(r.get("action") == "include" for r in rules)
    return decided.get("action") == "include"


def add_rule(conn, action, pattern, note=None, *, commit=True) -> int:
    if action not in ("include", "exclude"):
        raise ValueError(f"action must be 'include' or 'exclude': {action!r}")
    norm = os.path.expanduser(pattern)
    if is_glob(norm):
        if not norm.startswith("/") and not norm.startswith("*"):
            raise ValueError(f"glob pattern must start with '/' or '*': {pattern!r}")
    else:
        norm = os.path.abspath(norm)
    cur = conn.execute(
        "INSERT INTO scope_rules (action, pattern, note, added_at) VALUES (?,?,?,?)",
        (action, norm, note, db.now()),
    )
    rid = int(cur.lastrowid)
    if commit:
        conn.commit()
    return rid


def rules(conn) -> list[dict]:
    rows = conn.execute(
        "SELECT id, action, pattern, note, added_at FROM scope_rules ORDER BY id"
    ).fetchall()
    return [dict(r) for r in rows]


def remove_rule(conn, rule_id, *, commit=True) -> bool:
    cur = conn.execute("DELETE FROM scope_rules WHERE id=?", (rule_id,))
    removed = cur.rowcount > 0
    if commit:
        conn.commit()
    return removed


def _work_dir(conn) -> str:
    for row in conn.execute("PRAGMA database_list").fetchall():
        d = dict(row)
        if d.get("name") == "main":
            f = d.get("file") or ""
            return os.path.dirname(f) if f else ""
    return ""


def _inside(path: str, root: str) -> bool:
    if not root or not path:
        return False
    try:
        return os.path.commonpath([os.path.abspath(path), os.path.abspath(root)]) == os.path.abspath(root)
    except (ValueError, TypeError):
        return False


def apply(conn, *, dry_run=False) -> dict:
    all_rules = rules(conn)
    clips = [dict(r) for r in conn.execute(
        "SELECT id, path, content_key, duration, skip_reason, dup_of FROM clips").fetchall()]

    # Compute new state for processable clips.
    new_state: dict[int, tuple] = {}
    in_scope_clips = []
    for clip in clips:
        old_skip = clip["skip_reason"]
        if old_skip is not None and old_skip != "duplicate" and old_skip != "excluded":
            continue
        if not in_scope(all_rules, clip["path"]):
            new_state[int(clip["id"])] = ("excluded", clip["dup_of"])
        else:
            in_scope_clips.append(clip)

    # Deduplicate in-scope clips among themselves.
    groups: dict = {}
    for clip in in_scope_clips:
        ck = clip["content_key"]
        key = ("key", ck) if ck is not None else ("id", clip["id"])
        groups.setdefault(key, []).append(clip)
    for group in groups.values():
        group.sort(key=lambda c: c["path"])
        first_id = int(group[0]["id"])
        for i, clip in enumerate(group):
            cid = int(clip["id"])
            if i == 0:
                new_state[cid] = (None, None)
            else:
                new_state[cid] = ("duplicate", first_id)

    changed_ids = []
    newly_excluded = 0
    newly_included = 0
    final_skip: dict[int, object] = {}
    for clip in clips:
        cid = int(clip["id"])
        old_skip = clip["skip_reason"]
        old_dup = clip["dup_of"]
        if cid in new_state:
            new_skip, new_dup = new_state[cid]
        else:
            new_skip, new_dup = old_skip, old_dup
        final_skip[cid] = new_skip
        if cid in new_state:
            if new_skip != old_skip or new_dup != old_dup:
                changed_ids.append(cid)
            if new_skip == "excluded" and old_skip != "excluded":
                newly_excluded += 1
            if old_skip == "excluded" and new_skip != "excluded":
                newly_included += 1

    in_scope_count = sum(1 for s in final_skip.values() if s is None)
    excluded_count = sum(1 for s in final_skip.values() if s == "excluded")
    duplicates_count = sum(1 for s in final_skip.values() if s == "duplicate")
    in_scope_hours = sum(
        float(c["duration"] or 0.0) for c in clips if final_skip[int(c["id"])] is None
    ) / 3600.0

    excluded_ids = {cid for cid, s in final_skip.items() if s == "excluded"}

    # Reels: find stale ones.
    reels_rows = [dict(r) for r in conn.execute("SELECT id, path FROM reels ORDER BY id").fetchall()]
    watches = {}
    for r in conn.execute("SELECT reel_id, status FROM watches").fetchall():
        watches[int(r["reel_id"])] = r["status"]
    items_by_reel: dict[int, list[int]] = {}
    for r in conn.execute("SELECT reel_id, clip_id FROM reel_items").fetchall():
        items_by_reel.setdefault(int(r["reel_id"]), []).append(int(r["clip_id"]))

    reels_removed: list[int] = []
    watched_stale: list[int] = []
    purged_logs = 0
    work_dir = _work_dir(conn)

    for reel in reels_rows:
        rid = int(reel["id"])
        clip_ids = items_by_reel.get(rid, [])
        bad = [cid for cid in clip_ids if cid in excluded_ids]
        if not bad:
            continue
        if watches.get(rid) == "ok":
            watched_stale.append(rid)
            placeholders = ",".join("?" for _ in bad)
            if dry_run:
                row = conn.execute(
                    f"SELECT COUNT(*) FROM logs WHERE reel_id=? AND clip_id IN ({placeholders})",
                    (rid, *bad)).fetchone()
                purged_logs += int(row[0])
            else:
                cur = conn.execute(
                    f"DELETE FROM logs WHERE reel_id=? AND clip_id IN ({placeholders})",
                    (rid, *bad))
                purged_logs += int(cur.rowcount or 0)
                conn.execute(
                    f"DELETE FROM moments WHERE reel_id=? AND clip_id IN ({placeholders})",
                    (rid, *bad))
                conn.execute(
                    f"DELETE FROM search WHERE reel_id=? AND clip_id IN ({placeholders})",
                    (rid, *bad))
        else:
            reels_removed.append(rid)
            if not dry_run:
                conn.execute("DELETE FROM uploads WHERE reel_id=?", (rid,))
                conn.execute("DELETE FROM watches WHERE reel_id=?", (rid,))
                conn.execute("DELETE FROM passes WHERE reel_id=?", (rid,))
                conn.execute("DELETE FROM logs WHERE reel_id=?", (rid,))
                conn.execute("DELETE FROM moments WHERE reel_id=?", (rid,))
                conn.execute("DELETE FROM search WHERE reel_id=?", (rid,))
                conn.execute("DELETE FROM reel_items WHERE reel_id=?", (rid,))
                conn.execute("DELETE FROM reels WHERE id=?", (rid,))
                reel_path = reel.get("path")
                if reel_path and work_dir and _inside(str(reel_path), work_dir) and os.path.isfile(str(reel_path)):
                    try:
                        os.remove(str(reel_path))
                    except OSError:
                        pass

    if not dry_run:
        if changed_ids:
            conn.executemany(
                "UPDATE clips SET skip_reason=?, dup_of=? WHERE id=?",
                [(new_state[cid][0], new_state[cid][1], cid) for cid in changed_ids])
        conn.commit()

    return {
        "rules": len(all_rules),
        "in_scope": int(in_scope_count),
        "in_scope_hours": float(in_scope_hours),
        "excluded": int(excluded_count),
        "duplicates": int(duplicates_count),
        "changed": int(len(changed_ids)),
        "newly_excluded": int(newly_excluded),
        "newly_included": int(newly_included),
        "reels_removed": reels_removed,
        "watched_stale": watched_stale,
        "purged_logs": int(purged_logs),
    }


def listing(conn) -> dict:
    all_rules = rules(conn)
    has_include = any(r.get("action") == "include" for r in all_rules)
    rows = [dict(r) for r in conn.execute(
        "SELECT path, root, duration, skip_reason FROM clips").fetchall()]
    in_rows = [r for r in rows if r["skip_reason"] is None]
    ex_rows = [r for r in rows if r["skip_reason"] == "excluded"]
    in_hours = sum(float(r["duration"] or 0.0) for r in in_rows) / 3600.0
    ex_hours = sum(float(r["duration"] or 0.0) for r in ex_rows) / 3600.0

    groups: dict[tuple, dict] = {}
    for r in in_rows:
        if has_include:
            dec = _deciding(all_rules, r["path"])
            if dec is not None and dec.get("action") == "include":
                label = dec["pattern"]
                rid = dec["id"]
            else:
                label = str(r["root"])
                rid = None
        else:
            label = str(r["root"])
            rid = None
        key = (label, rid)
        g = groups.get(key)
        if g is None:
            g = {"label": label, "rule_id": rid, "clips": 0, "hours": 0.0}
            groups[key] = g
        g["clips"] += 1
        g["hours"] += float(r["duration"] or 0.0) / 3600.0

    group_list = sorted(groups.values(), key=lambda g: (-g["hours"], g["label"]))
    return {
        "rules": all_rules,
        "groups": group_list,
        "in_scope": int(len(in_rows)),
        "in_scope_hours": float(in_hours),
        "excluded": int(len(ex_rows)),
        "excluded_hours": float(ex_hours),
    }


def after_scan(work) -> dict | None:
    conn = db.connect(work)
    try:
        if not rules(conn):
            return None
        return apply(conn)
    finally:
        conn.close()


def add_parser(subparsers) -> None:
    parser = subparsers.add_parser("scope", help="Manage include/exclude scope rules")
    parser.add_argument("--work", required=True, help="Work directory")
    parser.add_argument("--include", action="append", default=None, metavar="PATH_OR_GLOB")
    parser.add_argument("--exclude", action="append", default=None, metavar="PATH_OR_GLOB")
    parser.add_argument("--remove", action="append", default=None, type=int, metavar="RULE_ID")
    parser.add_argument("--note", default=None)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--dry-run", action="store_true", dest="dry_run")
    parser.add_argument("--list", action="store_true", dest="list")
    parser.add_argument("--json", action="store_true")
    parser.set_defaults(func=run)


def run(args) -> int:
    work = getattr(args, "work")
    conn = db.connect(work)
    try:
        try:
            includes = getattr(args, "include", None) or []
            excludes = getattr(args, "exclude", None) or []
            removes = getattr(args, "remove", None) or []
            note = getattr(args, "note", None)
            dry = bool(getattr(args, "dry_run", False))
            changed_rules = False
            for pattern in includes:
                add_rule(conn, "include", pattern, note, commit=False)
                changed_rules = True
            for pattern in excludes:
                add_rule(conn, "exclude", pattern, note, commit=False)
                changed_rules = True
            for rid in removes:
                if remove_rule(conn, rid, commit=False):
                    changed_rules = True
                elif removes:
                    # A --remove was requested; treat as a change so apply runs
                    # only when something was actually removed is wrong for
                    # unknown ids, but spec says "removed" — we keep it strict:
                    # unknown ids do not trigger apply.
                    pass

            applied = None
            if changed_rules or bool(getattr(args, "apply", False)):
                applied = apply(conn, dry_run=dry)
                if dry:
                    conn.rollback()
                else:
                    conn.commit()

            lst = None
            if not dry:
                lst = listing(conn)

            if bool(getattr(args, "json", False)):
                print(json.dumps({"applied": applied, "listing": lst}))
                return 0

            if applied is not None:
                prefix = "scope (dry run):" if dry else "scope:"
                print(
                    f"{prefix} {applied['changed']} clips changed "
                    f"({applied['newly_excluded']} newly excluded, {applied['newly_included']} back in scope) | "
                    f"{applied['in_scope']} clips in scope, {applied['in_scope_hours']:.2f} h | {applied['excluded']} excluded"
                )
                for rid in applied.get("reels_removed", []):
                    print(f"  reel {rid} removed")
                for rid in applied.get("watched_stale", []):
                    print(f"  reel {rid} watched but stale")
            if lst is not None:
                for r in lst["rules"]:
                    print(f"  #{r['id']} {r['action']} {r['pattern']}")
                for g in lst["groups"]:
                    print(f"  {g['hours']:6.2f} h {g['clips']:5d} clips  {g['label']}")
                print(
                    f"  total: {lst['in_scope']} clips in scope, {lst['in_scope_hours']:.2f} h | "
                    f"{lst['excluded']} excluded, {lst['excluded_hours']:.2f} h"
                )
            return 0
        except ValueError as exc:
            try:
                conn.rollback()
            except Exception:
                pass
            print(str(exc), file=sys.stderr)
            return 1
    finally:
        conn.close()

"""Catalog every clip with ffprobe (brief B1)."""

from __future__ import annotations

import concurrent.futures
import fnmatch
import hashlib
import json
import os
import re
import subprocess
import sys

from dailies import db

VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".mxf", ".mts", ".m2ts", ".avi", ".mkv"}
NEVER_DIRS = {"$recycle.bin", "system volume information", "node_modules"}
NEVER_SUFFIXES = (".app", ".framework", ".photoslibrary", ".fcpcache")
GRAPHICS_CODECS = {"qtrle", "png", "gif", "apng"}
GRAPHICS_PIX_PREFIXES = ("yuva", "rgba", "argb", "bgra", "abgr", "gbrap")
CAMERA_RE = re.compile(
    r"^(C\d{4}|DJI_\d+|IMG_\d+|MVI_\d+|DSC_?\d+|GX\d+|GH\d+|GOPR\d+|[A-Z]+\d{8}_\d+)\.[a-z0-9]+$",
    re.IGNORECASE,
)
CHUNK = 256 * 1024


def _content_key(path: str, size: int) -> str:
    h = hashlib.sha1()
    if size < 512 * 1024:
        with open(path, "rb") as f:
            while True:
                data = f.read(CHUNK)
                if not data:
                    break
                h.update(data)
    else:
        with open(path, "rb") as f:
            data = f.read(CHUNK)
            h.update(data)
            f.seek(size - CHUNK)
            while True:
                data = f.read(CHUNK)
                if not data:
                    break
                h.update(data)
    return f"{size}:{h.hexdigest()}"


def _parse_fps(raw) -> float:
    if raw is None:
        return 0.0
    try:
        s = str(raw).strip()
        if not s:
            return 0.0
        if "/" in s:
            num, den = s.split("/", 1)
            den_f = float(den)
            if den_f == 0:
                return 0.0
            return float(num) / den_f
        return float(s)
    except (ValueError, TypeError):
        return 0.0


def _parent_names(root: str, relpath: str) -> list[str]:
    parts: list[str] = []
    directory = os.path.dirname(relpath)
    if directory:
        parts.extend([p.lower() for p in directory.replace("\\", "/").split("/") if p])
    # include root's own directory name so files directly under DCIM count
    root_base = os.path.basename(os.path.abspath(root).rstrip(os.sep))
    if root_base:
        parts.append(root_base.lower())
    return parts


def _determine_kind(basename: str, parents: list[str], vcodec, pix_fmt, make, model) -> str:
    if vcodec is not None and str(vcodec).lower() in GRAPHICS_CODECS:
        return "graphics"
    if pix_fmt is not None:
        pf = str(pix_fmt).lower()
        if any(pf.startswith(p) for p in GRAPHICS_PIX_PREFIXES):
            return "graphics"
    base_lower = basename.lower()
    if base_lower.startswith("screen recording") or base_lower.startswith("screenrecording"):
        return "screen"
    if any(p in ("screen-recordings", "screen recordings") for p in parents):
        return "screen"
    if make or model:
        return "camera"
    if CAMERA_RE.match(basename):
        return "camera"
    if any(p in ("m4root", "dcim", "clip", "private") for p in parents):
        return "camera"
    return "unknown"


def _probe_and_hash(path: str, root: str, relpath: str, size: int, mtime: float) -> dict:
    basename = os.path.basename(path)
    parents = _parent_names(root, relpath)
    try:
        content_key = _content_key(path, size)
    except OSError:
        content_key = None

    def unreadable() -> dict:
        kind = _determine_kind(basename, parents, None, None, None, None)
        return {
            "content_key": content_key,
            "duration": None,
            "width": None,
            "height": None,
            "rotation": 0,
            "fps": None,
            "vcodec": None,
            "acodec": None,
            "has_audio": 0,
            "created": None,
            "make": None,
            "model": None,
            "kind": kind,
            "skip_reason": "unreadable",
        }

    try:
        proc = subprocess.run(
            ["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", path],
            capture_output=True, text=True,
        )
    except (OSError, subprocess.SubprocessError):
        return unreadable()
    if proc.returncode != 0:
        return unreadable()
    try:
        data = json.loads(proc.stdout)
    except (json.JSONDecodeError, ValueError):
        return unreadable()

    streams = data.get("streams") or []
    video = None
    audio = None
    for s in streams:
        ctype = s.get("codec_type")
        if ctype == "video" and video is None:
            video = s
        elif ctype == "audio" and audio is None:
            audio = s
    if video is None:
        return unreadable()

    fmt = data.get("format") or {}

    def _to_float(v):
        try:
            return float(v)
        except (TypeError, ValueError):
            return None

    duration = None
    if fmt.get("duration") is not None:
        duration = _to_float(fmt.get("duration"))
    if duration is None and video.get("duration") is not None:
        duration = _to_float(video.get("duration"))
    if duration is None:
        return unreadable()

    width_raw = video.get("width")
    height_raw = video.get("height")
    try:
        coded_w = int(width_raw)
        coded_h = int(height_raw)
    except (TypeError, ValueError):
        return unreadable()

    # rotation
    rotation = 0
    found_rot = False
    side = video.get("side_data_list")
    if isinstance(side, list):
        for entry in side:
            if isinstance(entry, dict) and "rotation" in entry:
                try:
                    rotation = int(round(float(entry["rotation"]))) % 360
                    found_rot = True
                except (TypeError, ValueError):
                    pass
                break
    if not found_rot:
        tags_v = video.get("tags") or {}
        if isinstance(tags_v, dict):
            low = {str(k).lower(): v for k, v in tags_v.items()}
            if "rotate" in low:
                try:
                    rotation = int(round(float(low["rotate"]))) % 360
                    found_rot = True
                except (TypeError, ValueError):
                    pass
    if not found_rot:
        rotation = 0

    if rotation in (90, 270):
        width, height = coded_h, coded_w
    else:
        width, height = coded_w, coded_h

    fps = _parse_fps(video.get("avg_frame_rate"))

    vcodec = video.get("codec_name")
    acodec = audio.get("codec_name") if audio is not None else None
    has_audio = 1 if audio is not None else 0
    # audio stream without codec_name? still consider present; acodec stays None
    pix_fmt = video.get("pix_fmt")

    tags_f = fmt.get("tags") or {}
    if not isinstance(tags_f, dict):
        tags_f = {}
    low_tags = {str(k).lower(): v for k, v in tags_f.items()}
    created = low_tags.get("creation_time")
    make = low_tags.get("make") or low_tags.get("com.apple.quicktime.make")
    model = low_tags.get("model") or low_tags.get("com.apple.quicktime.model")

    kind = _determine_kind(basename, parents, vcodec, pix_fmt, make, model)

    if kind == "graphics":
        skip_reason = "graphics"
    elif duration < 1.0:
        skip_reason = "too_short"
    else:
        skip_reason = None

    return {
        "content_key": content_key,
        "duration": duration,
        "width": width,
        "height": height,
        "rotation": rotation,
        "fps": fps,
        "vcodec": vcodec,
        "acodec": acodec,
        "has_audio": has_audio,
        "created": created,
        "make": make,
        "model": model,
        "kind": kind,
        "skip_reason": skip_reason,
    }


def _is_never_dir(name: str) -> bool:
    lower = name.lower()
    if lower in NEVER_DIRS:
        return True
    if lower.endswith(NEVER_SUFFIXES):
        return True
    return False


def _collect(roots: list[str], work: str, exclude: list[str] | None) -> list[tuple[str, str, str]]:
    work_real = os.path.realpath(work)
    excl_lower = [p.lower() for p in (exclude or [])]
    collected: list[tuple[str, str, str]] = []

    for root in roots:
        root_abs = os.path.abspath(root)
        for dirpath, dirnames, filenames in os.walk(root_abs, topdown=True, followlinks=False):
            dir_real = os.path.realpath(dirpath)
            # never descend into work dir itself
            if dir_real == work_real:
                dirnames[:] = []
                continue
            # marker: do not descend into dir containing .dailies-skip
            if os.path.exists(os.path.join(dirpath, ".dailies-skip")):
                dirnames[:] = []
                continue
            # prune dirnames in place
            kept = []
            for d in dirnames:
                if d.startswith("."):
                    continue
                if _is_never_dir(d):
                    continue
                full_d = os.path.join(dirpath, d)
                if os.path.realpath(full_d) == work_real:
                    continue
                # marker check for child will happen when visited; keep
                kept.append(d)
            dirnames[:] = kept
            for fname in filenames:
                if fname.startswith("."):
                    continue
                ext = os.path.splitext(fname)[1].lower()
                if ext not in VIDEO_EXTS:
                    continue
                full = os.path.join(dirpath, fname)
                full_abs = os.path.abspath(full)
                rel = os.path.relpath(full_abs, root_abs)
                rel_posix = rel.replace(os.sep, "/")
                if excl_lower:
                    rl = rel_posix.lower()
                    skip = False
                    for pat in excl_lower:
                        if fnmatch.fnmatchcase(rl, pat):
                            skip = True
                            break
                    if skip:
                        continue
                collected.append((full_abs, root_abs, rel_posix))

    collected.sort(key=lambda t: t[0])
    # deduplicate by path keeping first occurrence
    seen: set[str] = set()
    out: list[tuple[str, str, str]] = []
    for item in collected:
        if item[0] in seen:
            continue
        seen.add(item[0])
        out.append(item)
    return out


def _dedupe(conn) -> None:
    rows = conn.execute(
        "SELECT id, path, content_key, skip_reason, dup_of FROM clips"
    ).fetchall()
    groups: dict[str, list[dict]] = {}
    readable: list[dict] = []
    for r in rows:
        info = dict(r)
        if info["content_key"] is not None and info["skip_reason"] != "unreadable":
            readable.append(info)
            groups.setdefault(str(info["content_key"]), []).append(info)
    desired_dup: dict[int, int | None] = {}
    for key, members in groups.items():
        if len(members) > 1:
            members_sorted = sorted(members, key=lambda x: x["path"])
            original_id = int(members_sorted[0]["id"])
            for m in members_sorted[1:]:
                desired_dup[int(m["id"])] = original_id
    for r in rows:
        rid = int(r["id"])
        cur_dup = r["dup_of"]
        cur_skip = r["skip_reason"]
        want_dup = desired_dup.get(rid, None)
        want_skip = cur_skip
        if want_dup is not None and cur_skip is None:
            want_skip = "duplicate"
        elif want_dup is None and cur_skip == "duplicate":
            want_skip = None
        if want_dup != cur_dup or want_skip != cur_skip:
            conn.execute(
                "UPDATE clips SET dup_of=?, skip_reason=? WHERE id=?",
                (want_dup, want_skip, rid),
            )


def scan(roots: list[str], work: str, min_bytes: int = 1_048_576,
         exclude: list[str] | None = None, jobs: int = 8) -> dict:
    work_abs = os.path.abspath(work)
    conn = db.connect(work_abs)
    try:
        existing = {}
        for r in conn.execute("SELECT * FROM clips"):
            existing[r["path"]] = dict(r)

        candidates = _collect(list(roots), work_abs, exclude)

        files: list[tuple[str, str, str, int, float]] = []
        for path, root, rel in candidates:
            try:
                st = os.stat(path)
            except OSError:
                continue
            if st.st_size < min_bytes:
                continue
            files.append((path, root, rel, st.st_size, float(st.st_mtime)))

        found = len(files)
        new = 0
        updated = 0
        unchanged = 0

        n_jobs = jobs if isinstance(jobs, int) and jobs > 0 else 1
        # separate unchanged vs to-process
        to_process: list[tuple[str, str, str, int, float, dict | None]] = []
        for path, root, rel, size, mtime in files:
            old = existing.get(path)
            if old is not None and int(old["size"]) == int(size) and float(old["mtime"]) == float(mtime):
                unchanged += 1
            else:
                to_process.append((path, root, rel, size, mtime, old))

        if to_process:
            with concurrent.futures.ThreadPoolExecutor(max_workers=n_jobs) as ex:
                futures = [ex.submit(_probe_and_hash, p, r, rel, sz, mt) for (p, r, rel, sz, mt, _) in to_process]
                for idx, (path, root, rel, size, mtime, old) in enumerate(to_process):
                    fut = futures[idx]
                    try:
                        res = fut.result()
                    except Exception:
                        # unexpected worker error -> unreadable
                        res = {
                            "content_key": None, "duration": None, "width": None, "height": None,
                            "rotation": 0, "fps": None, "vcodec": None, "acodec": None,
                            "has_audio": 0, "created": None, "make": None, "model": None,
                            "kind": "unknown", "skip_reason": "unreadable",
                        }
                    probed_at = db.now()
                    if old is None:
                        conn.execute(
                            "INSERT INTO clips (path, root, relpath, size, mtime, content_key, dup_of,"
                            " duration, width, height, rotation, fps, vcodec, acodec, has_audio,"
                            " created, make, model, kind, skip_reason, probed_at)"
                            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            (
                                path, root, rel, size, mtime, res["content_key"], None,
                                res["duration"], res["width"], res["height"], res["rotation"],
                                res["fps"], res["vcodec"], res["acodec"], res["has_audio"],
                                res["created"], res["make"], res["model"], res["kind"],
                                res["skip_reason"], probed_at,
                            ),
                        )
                        new += 1
                    else:
                        conn.execute(
                            "UPDATE clips SET root=?, relpath=?, size=?, mtime=?, content_key=?, dup_of=NULL,"
                            " duration=?, width=?, height=?, rotation=?, fps=?, vcodec=?, acodec=?, has_audio=?,"
                            " created=?, make=?, model=?, kind=?, skip_reason=?, probed_at=? WHERE id=?",
                            (
                                root, rel, size, mtime, res["content_key"],
                                res["duration"], res["width"], res["height"], res["rotation"],
                                res["fps"], res["vcodec"], res["acodec"], res["has_audio"],
                                res["created"], res["make"], res["model"], res["kind"],
                                res["skip_reason"], probed_at, int(old["id"]),
                            ),
                        )
                        updated += 1
                    if (idx + 1) % 100 == 0:
                        conn.commit()
                    if (idx + 1) % 200 == 0:
                        print(f"scan: {idx + 1}/{len(to_process)} files probed", file=sys.stderr)
            conn.commit()

        _dedupe(conn)
        conn.commit()

        usable = 0
        duplicates = 0
        hours = 0.0
        for r in conn.execute("SELECT skip_reason, duration FROM clips"):
            if r["skip_reason"] is None:
                usable += 1
                if r["duration"] is not None:
                    hours += float(r["duration"]) / 3600.0
            elif r["skip_reason"] == "duplicate":
                duplicates += 1

        return {
            "found": int(found),
            "new": int(new),
            "updated": int(updated),
            "unchanged": int(unchanged),
            "usable": int(usable),
            "duplicates": int(duplicates),
            "hours": float(hours),
        }
    finally:
        conn.close()


def add_parser(subparsers) -> None:
    parser = subparsers.add_parser("scan", help="Catalog video clips with ffprobe")
    parser.add_argument("roots", nargs="+", metavar="ROOT")
    parser.add_argument("--work", required=True, help="Work directory")
    parser.add_argument("--min-size-mb", type=float, default=1.0, dest="min_size_mb")
    parser.add_argument("--exclude", action="append", default=None)
    parser.add_argument("--jobs", type=int, default=8)
    parser.set_defaults(func=run)


def run(args) -> int:
    try:
        min_mb = getattr(args, "min_size_mb", 1.0)
        min_bytes = int(float(min_mb) * 1_048_576)
        result = scan(
            getattr(args, "roots"),
            getattr(args, "work"),
            min_bytes=min_bytes,
            exclude=getattr(args, "exclude", None),
            jobs=getattr(args, "jobs", 8) if getattr(args, "jobs", None) is not None else 8,
        )
    except Exception as exc:
        print(f"scan: error: {exc}", file=sys.stderr)
        return 1
    print(
        f"scan: {result['found']} clips ({result['new']} new, {result['updated']} updated, {result['unchanged']} unchanged)"
        f" | usable {result['usable']} | duplicates {result['duplicates']} | {result['hours']:.2f} h"
    )
    return 0

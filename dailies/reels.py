"""Watch reels for Dailies (brief B3)."""

from __future__ import annotations

import concurrent.futures
import json
import math
import os
import re
import subprocess
import sys
import time

from dailies import db

FONT_PATHS = (
    "/System/Library/Fonts/Menlo.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf",
    "/usr/share/fonts/dejavu/DejaVuSansMono-Bold.ttf",
)


def _parse_kinds(kinds) -> list[str] | None:
    if kinds is None:
        return None
    if isinstance(kinds, str):
        parsed = [k.strip() for k in kinds.split(",") if k.strip()]
        return parsed if parsed else None
    try:
        lst = list(kinds)
    except TypeError:
        return None
    lst = [str(k).strip() for k in lst if str(k).strip()]
    return lst if lst else None


def _font_part() -> str:
    for candidate in FONT_PATHS:
        if os.path.isfile(candidate):
            return f"fontfile={candidate}:"
    return "font=monospace:"


def _natural_key(name: str):
    base = os.path.basename(name).lower()
    parts = re.split(r"(\d+)", base)
    key = []
    for part in parts:
        if part.isdigit():
            key.append((1, int(part)))
        else:
            key.append((0, part))
    return tuple(key)


def _output_path(work: str, reel_id: int) -> str:
    return os.path.join(work, "reels", "%05d.mp4" % int(reel_id))


def _part_path(output: str) -> str:
    if output.endswith(".mp4"):
        return output[:-4] + ".part.mp4"
    return output + ".part.mp4"


def duration_ok(video: float | None, audio: float | None, planned: float) -> bool:
    if video is None:
        return False
    if abs(video - planned) > 0.1:
        return False
    if audio is not None and abs(audio - planned) > 0.5:
        return False
    return True


def _probe_stream_durations(path: str) -> tuple[float | None, float | None] | None:
    try:
        proc = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,duration", "-of", "json", path],
            capture_output=True, text=True,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    try:
        data = json.loads(proc.stdout)
    except (ValueError, TypeError):
        return None
    streams = data.get("streams") if isinstance(data, dict) else None
    if not isinstance(streams, list):
        return None
    video: float | None = None
    audio: float | None = None
    has_video = False
    for stream in streams:
        if not isinstance(stream, dict):
            continue
        codec_type = stream.get("codec_type")
        if codec_type not in ("video", "audio"):
            continue
        raw = stream.get("duration")
        parsed: float | None = None
        if raw is not None:
            try:
                parsed = float(raw)
            except (TypeError, ValueError):
                parsed = None
        if codec_type == "video":
            has_video = True
            video = parsed
        else:
            audio = parsed
    if not has_video:
        return None
    return (video, audio)


def plan(work: str, reel_len: float = 180.0, max_items: int = 40, kinds: list[str] | None = None) -> int:
    work_abs = os.path.abspath(work)
    kind_list = _parse_kinds(kinds)
    reel_len = float(reel_len)
    max_items = int(max_items)
    conn = db.connect(work_abs)
    try:
        sql = (
            "SELECT clips.*, mezz.duration AS mezz_duration, mezz.path AS mezz_path"
            " FROM clips JOIN mezz ON mezz.clip_id = clips.id"
            " WHERE clips.skip_reason IS NULL"
            " AND mezz.error IS NULL"
            " AND mezz.path IS NOT NULL"
            " AND NOT EXISTS (SELECT 1 FROM reel_items WHERE reel_items.clip_id = clips.id)"
        )
        params: list = []
        if kind_list:
            placeholders = ",".join("?" for _ in kind_list)
            sql += f" AND clips.kind IN ({placeholders})"
            params.extend(kind_list)
        rows = [dict(r) for r in conn.execute(sql, params).fetchall()]

        def order_key(row):
            path = str(row["path"]) if row["path"] is not None else ""
            directory = os.path.dirname(path)
            return (str(row["root"]), directory, _natural_key(path), int(row["id"]))

        rows.sort(key=order_key)

        open_reels: dict[str, dict] = {}
        prev_dir = None
        new_count = 0

        for clip in rows:
            clip_path = str(clip["path"])
            clip_dir = os.path.dirname(clip_path)
            if prev_dir is not None and clip_dir != prev_dir:
                open_reels.clear()
            group_dir = os.path.abspath(clip_dir)

            try:
                height = clip["height"]
                width = clip["width"]
                height_i = int(height) if height is not None else 0
                width_i = int(width) if width is not None else 0
            except (TypeError, ValueError):
                height_i, width_i = 0, 0
            orientation = "portrait" if height_i > width_i else "landscape"

            mezz_duration = clip["mezz_duration"]
            try:
                mezz_duration_f = float(mezz_duration) if mezz_duration is not None else 0.0
            except (TypeError, ValueError):
                mezz_duration_f = 0.0
            frames = max(2, round(mezz_duration_f * 2))
            total_dur = frames / 2
            if total_dur <= reel_len:
                segments = [(0.0, total_dur)]
            else:
                k = math.ceil(total_dur / reel_len)
                boundaries = [round(i * frames / k) for i in range(k + 1)]
                segments = [(boundaries[i] / 2, boundaries[i + 1] / 2) for i in range(k)]

            clip_id = int(clip["id"])
            for src_start, src_end in segments:
                seg_dur = src_end - src_start
                state = open_reels.get(orientation)
                if (
                    state is not None
                    and state["duration"] + seg_dur <= reel_len
                    and state["n_items"] < max_items
                ):
                    reel_id = state["reel_id"]
                    reel_start = state["duration"]
                    reel_end = reel_start + seg_dur
                    seq = state["n_items"]
                    conn.execute(
                        "INSERT INTO reel_items (reel_id, seq, clip_id, reel_start, reel_end, src_start, src_end)"
                        " VALUES (?,?,?,?,?,?,?)",
                        (reel_id, seq, clip_id, reel_start, reel_end, src_start, src_end),
                    )
                    state["duration"] = reel_end
                    state["n_items"] = seq + 1
                    conn.execute(
                        "UPDATE reels SET duration=?, n_items=? WHERE id=?",
                        (state["duration"], state["n_items"], reel_id),
                    )
                else:
                    cur = conn.execute(
                        "INSERT INTO reels (orientation, group_dir, duration, n_items) VALUES (?,?,?,?)",
                        (orientation, group_dir, seg_dur, 1),
                    )
                    reel_id = int(cur.lastrowid)
                    new_count += 1
                    reel_start = 0.0
                    reel_end = seg_dur
                    conn.execute(
                        "INSERT INTO reel_items (reel_id, seq, clip_id, reel_start, reel_end, src_start, src_end)"
                        " VALUES (?,?,?,?,?,?,?)",
                        (reel_id, 0, clip_id, reel_start, reel_end, src_start, src_end),
                    )
                    open_reels[orientation] = {
                        "reel_id": reel_id,
                        "duration": seg_dur,
                        "n_items": 1,
                        "group_dir": group_dir,
                    }
            prev_dir = clip_dir

        conn.commit()
        return int(new_count)
    finally:
        conn.close()


def _render_one(job: dict) -> dict:
    reel_id = int(job["reel_id"])
    orientation = str(job["orientation"])
    planned_duration = float(job["duration"])
    items = job["items"]
    work_abs = str(job["work"])

    output = _output_path(work_abs, reel_id)
    part = _part_path(output)

    def cleanup_part():
        try:
            if os.path.isfile(part):
                os.remove(part)
        except OSError:
            pass

    for item in items:
        proxy = item.get("proxy")
        if not proxy or not os.path.isfile(proxy):
            cleanup_part()
            return {
                "reel_id": reel_id,
                "path": None,
                "size": None,
                "error": f"missing proxy for clip {item.get('clip_id')}",
                "built_at": db.now(),
            }

    if orientation == "portrait":
        width, height = 288, 512
    else:
        width, height = 512, 288

    font_part = _font_part()
    draw = ("drawtext=%stext='R%05d %%{pts\\:gmtime\\:0\\:%%M\\\\\\:%%S}'"
            ":x=6:y=5:fontsize=20:fontcolor=white:box=1:boxcolor=black@0.9:boxborderw=6") % (font_part, reel_id)

    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y"]
    for item in items:
        n = round((float(item["reel_end"]) - float(item["reel_start"])) * 2)
        d = n / 2
        cmd += ["-ss", f"{float(item['src_start']):.3f}", "-t", f"{d + 1.0:.3f}", "-i", str(item["proxy"])]

    chains = []
    concat_inputs = []
    for item in items:
        seq = int(item["seq"])
        n = round((float(item["reel_end"]) - float(item["reel_start"])) * 2)
        d = n / 2
        chains.append(
            f"[{seq}:v]fps=2,scale={width}:{height},setsar=1,tpad=stop_mode=clone:stop_duration=2,"
            f"trim=end_frame={n},setpts=PTS-STARTPTS,format=yuv420p[v{seq}]"
        )
        chains.append(
            f"[{seq}:a]aresample=16000,aformat=channel_layouts=mono,apad,"
            f"atrim=end_sample={int(d * 16000)},asetpts=PTS-STARTPTS[a{seq}]"
        )
        concat_inputs.append(f"[v{seq}][a{seq}]")
    chains.append(f"{''.join(concat_inputs)}concat=n={len(items)}:v=1:a=1[cv][ca]")
    chains.append(f"[cv]{draw}[ov]")
    graph = ";".join(chains)

    cmd += ["-filter_complex", graph]
    cmd += ["-map", "[ov]", "-map", "[ca]"]
    cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "28", "-g", "20", "-r", "2", "-pix_fmt", "yuv420p"]
    cmd += ["-c:a", "aac", "-ac", "1", "-ar", "16000", "-b:a", "32k"]
    cmd += ["-movflags", "+faststart"]
    cmd += [part]

    os.makedirs(os.path.dirname(part), exist_ok=True)

    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    except subprocess.TimeoutExpired as exc:
        err_text = ""
        if exc.stderr:
            try:
                err_text = exc.stderr.decode() if isinstance(exc.stderr, bytes) else str(exc.stderr)
            except Exception:
                err_text = ""
        err = err_text.strip()[-300:] if err_text.strip() else "timeout after 600s"
        cleanup_part()
        return {
            "reel_id": reel_id,
            "path": None,
            "size": None,
            "error": err[-300:],
            "built_at": db.now(),
        }
    except (OSError, subprocess.SubprocessError) as exc:
        err = str(exc)[-300:] if str(exc) else type(exc).__name__
        cleanup_part()
        return {
            "reel_id": reel_id,
            "path": None,
            "size": None,
            "error": err[-300:],
            "built_at": db.now(),
        }

    if proc.returncode != 0:
        stderr = proc.stderr or ""
        err = stderr.strip()[-300:] if stderr.strip() else f"ffmpeg exited {proc.returncode}"
        cleanup_part()
        return {
            "reel_id": reel_id,
            "path": None,
            "size": None,
            "error": err[-300:],
            "built_at": db.now(),
        }

    if not os.path.isfile(part):
        cleanup_part()
        return {
            "reel_id": reel_id,
            "path": None,
            "size": None,
            "error": "ffmpeg produced no output",
            "built_at": db.now(),
        }
    probed = _probe_stream_durations(part)
    if probed is None:
        cleanup_part()
        return {
            "reel_id": reel_id,
            "path": None,
            "size": None,
            "error": "output does not probe cleanly",
            "built_at": db.now(),
        }
    video_dur, audio_dur = probed
    if not duration_ok(video_dur, audio_dur, planned_duration):
        video_str = f"{video_dur:.3f}" if video_dur is not None else "none"
        audio_str = f"{audio_dur:.3f}" if audio_dur is not None else "none"
        err = f"duration mismatch: video {video_str} audio {audio_str} vs {planned_duration:.3f}"
        cleanup_part()
        return {
            "reel_id": reel_id,
            "path": None,
            "size": None,
            "error": err[-300:],
            "built_at": db.now(),
        }

    try:
        os.replace(part, output)
    except OSError as exc:
        err = str(exc)[-300:] if str(exc) else type(exc).__name__
        cleanup_part()
        return {
            "reel_id": reel_id,
            "path": None,
            "size": None,
            "error": err[-300:],
            "built_at": db.now(),
        }
    try:
        size = os.path.getsize(output)
    except OSError:
        size = None
    return {
        "reel_id": reel_id,
        "path": output,
        "size": size,
        "error": None,
        "built_at": db.now(),
    }


def build(work: str, reel_len: float = 180.0, max_items: int = 40, jobs: int = 2,
          limit: int | None = None, force: bool = False, kinds: list[str] | None = None) -> dict:
    work_abs = os.path.abspath(work)
    start_all = time.monotonic()
    planned = plan(work_abs, reel_len=reel_len, max_items=max_items, kinds=kinds)
    conn = db.connect(work_abs)
    try:
        rows = [dict(r) for r in conn.execute("SELECT * FROM reels ORDER BY id").fetchall()]
        todo: list[dict] = []
        skipped = 0
        for reel in rows:
            if force:
                todo.append(reel)
            else:
                if reel["error"] is None and reel["path"] and os.path.isfile(reel["path"]):
                    skipped += 1
                    continue
                todo.append(reel)
        if limit is not None:
            todo = todo[:limit] if limit > 0 else []

        jobs_data: list[dict] = []
        for reel in todo:
            items = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM reel_items WHERE reel_id=? ORDER BY seq", (int(reel["id"]),)
                ).fetchall()
            ]
            proxied_items = []
            for it in items:
                mrow = conn.execute(
                    "SELECT path FROM mezz WHERE clip_id=?", (int(it["clip_id"]),)
                ).fetchone()
                proxy = str(mrow["path"]) if mrow is not None and mrow["path"] else None
                proxied_items.append({
                    "seq": int(it["seq"]),
                    "clip_id": int(it["clip_id"]),
                    "reel_start": float(it["reel_start"]),
                    "reel_end": float(it["reel_end"]),
                    "src_start": float(it["src_start"]),
                    "src_end": float(it["src_end"]),
                    "proxy": proxy,
                })
            jobs_data.append({
                "reel_id": int(reel["id"]),
                "orientation": str(reel["orientation"]),
                "duration": float(reel["duration"]),
                "items": proxied_items,
                "work": work_abs,
            })

        total = len(jobs_data)
        built = 0
        failed = 0
        reel_hours = 0.0
        done = 0

        if total:
            n_jobs = max(1, int(jobs)) if jobs else 1
            with concurrent.futures.ThreadPoolExecutor(max_workers=n_jobs) as ex:
                future_map = {ex.submit(_render_one, job): job for job in jobs_data}
                for fut in concurrent.futures.as_completed(list(future_map.keys())):
                    job = future_map[fut]
                    try:
                        result = fut.result()
                    except Exception as exc:  # keep run going
                        result = {
                            "reel_id": int(job["reel_id"]),
                            "path": None,
                            "size": None,
                            "error": str(exc)[-300:] if str(exc) else type(exc).__name__,
                            "built_at": db.now(),
                        }
                    conn.execute(
                        "UPDATE reels SET path=?, size=?, error=?, built_at=? WHERE id=?",
                        (result["path"], result["size"], result["error"], result["built_at"], int(result["reel_id"])),
                    )
                    conn.commit()
                    if result["error"] is None:
                        built += 1
                        try:
                            reel_hours += float(job["duration"]) / 3600.0
                        except (TypeError, ValueError):
                            pass
                    else:
                        failed += 1
                    done += 1
                    if done % 20 == 0:
                        print(
                            f"reels: {done}/{total} reels done, {reel_hours:.3f} h of reels",
                            file=sys.stderr,
                        )

        seconds_total = time.monotonic() - start_all
        return {
            "planned": int(planned),
            "built": int(built),
            "failed": int(failed),
            "skipped": int(skipped),
            "seconds": float(seconds_total),
            "reel_hours": float(reel_hours),
        }
    finally:
        conn.close()


def locate(conn, reel_id: int, t: float) -> dict | None:
    try:
        t_f = float(t)
    except (TypeError, ValueError):
        return None
    if t_f < 0:
        return None
    reel = conn.execute("SELECT * FROM reels WHERE id=?", (reel_id,)).fetchone()
    if reel is None:
        return None
    items = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM reel_items WHERE reel_id=? ORDER BY seq", (reel_id,)
        ).fetchall()
    ]
    if not items:
        return None
    for it in items:
        reel_start = float(it["reel_start"])
        reel_end = float(it["reel_end"])
        if reel_start <= t_f < reel_end:
            return {
                "clip_id": int(it["clip_id"]),
                "seq": int(it["seq"]),
                "src_time": float(it["src_start"]) + (t_f - reel_start),
                "reel_start": reel_start,
                "reel_end": reel_end,
            }
    last = items[-1]
    last_end = float(last["reel_end"])
    if last_end <= t_f <= last_end + 1.0:
        return {
            "clip_id": int(last["clip_id"]),
            "seq": int(last["seq"]),
            "src_time": float(last["src_end"]),
            "reel_start": float(last["reel_start"]),
            "reel_end": last_end,
        }
    return None


def add_parser(subparsers) -> None:
    parser = subparsers.add_parser("reels", help="Build watch reels")
    parser.add_argument("--work", required=True, help="Work directory")
    parser.add_argument("--reel-len", type=float, default=180.0, dest="reel_len")
    parser.add_argument("--max-items", type=int, default=40, dest="max_items")
    parser.add_argument("--jobs", type=int, default=2)
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--kinds", default=None, help="Comma-separated kinds filter")
    parser.set_defaults(func=run)


def run(args) -> int:
    kinds = None
    raw = getattr(args, "kinds", None)
    if raw is not None:
        if isinstance(raw, str):
            kinds = [k.strip() for k in raw.split(",") if k.strip()]
            if not kinds:
                kinds = None
        else:
            try:
                kinds = list(raw)
            except TypeError:
                kinds = None
    result = build(
        getattr(args, "work"),
        reel_len=getattr(args, "reel_len", 180.0) if getattr(args, "reel_len", None) is not None else 180.0,
        max_items=getattr(args, "max_items", 40) if getattr(args, "max_items", None) is not None else 40,
        jobs=getattr(args, "jobs", 2) if getattr(args, "jobs", None) is not None else 2,
        limit=getattr(args, "limit", None),
        force=bool(getattr(args, "force", False)),
        kinds=kinds,
    )
    seconds = float(result["seconds"])
    reel_hours = float(result["reel_hours"])
    print(
        f"reels: {result['planned']} planned, {result['built']} built, {result['failed']} failed, "
        f"{result['skipped']} already done | "
        f"{reel_hours:.3f} h of reels in {seconds:.1f} s"
    )
    return 0

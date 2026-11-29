"""Mezzanine proxies for Dailies (brief B2)."""

from __future__ import annotations

import concurrent.futures
import os
import subprocess
import sys
import time

from dailies import db


def keyframe_interval(path: str, packets: int = 240) -> float | None:
    cmd = [
        "ffprobe", "-v", "error",
        "-select_streams", "v:0",
        "-show_entries", "packet=pts_time,flags",
        "-of", "csv=p=0",
        "-read_intervals", f"%+#{packets}",
        path,
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True)
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    times: list[float] = []
    for line in proc.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split(",")
        if len(parts) < 2:
            continue
        try:
            t = float(parts[0].strip())
        except ValueError:
            continue
        flags = parts[1] if len(parts) > 1 else ""
        # flags may be truncated if more commas? join rest
        if len(parts) > 2:
            flags += ",".join(parts[2:])
        if "K" in flags:
            times.append(t)
    if len(times) < 2:
        return None
    return (times[-1] - times[0]) / (len(times) - 1)


def duration_ok(proxy_duration: float, source_duration: float) -> bool:
    """True when the proxy's duration is within max(0.6 s, 1% of the source) of the source."""
    return abs(proxy_duration - source_duration) <= max(0.6, 0.01 * source_duration)


def _output_path(work: str, clip_id: int) -> str:
    return os.path.join(work, "mezz", "%03d" % (clip_id // 1000), "%06d.mp4" % clip_id)


def _part_path(output: str) -> str:
    if output.endswith(".mp4"):
        return output[:-4] + ".part.mp4"
    return output + ".part.mp4"


def _probe_duration(path: str) -> float | None:
    try:
        proc = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path],
            capture_output=True, text=True,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    try:
        return float(proc.stdout.strip().splitlines()[0].strip())
    except (ValueError, IndexError):
        return None


def _ffmpeg_cmd(*, source: str, has_audio: bool, width: int, height: int,
                duration: float, method: str, use_hwaccel: bool, part: str) -> list[str]:
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y"]
    if use_hwaccel:
        cmd += ["-hwaccel", "videotoolbox"]
    if method == "keyframes":
        cmd += ["-discard:v", "nokey"]
    cmd += ["-i", source]
    if not has_audio:
        cmd += ["-f", "lavfi", "-i", "anullsrc=r=16000:cl=mono"]
    vf = (
        f"fps=2,scale={width}:{height}:force_original_aspect_ratio=decrease,"
        f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:black,"
        f"setsar=1,tpad=stop_mode=clone:stop_duration=3,format=yuv420p"
    )
    audio_map = "0:a:0" if has_audio else "1:a:0"
    cmd += ["-vf", vf]
    cmd += ["-map", "0:v:0", "-map", audio_map]
    cmd += ["-t", f"{duration:.3f}"]
    cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "26", "-g", "1", "-r", "2"]
    cmd += ["-c:a", "aac", "-ac", "1", "-ar", "16000", "-b:a", "32k"]
    cmd += ["-movflags", "+faststart"]
    cmd += [part]
    return cmd


def _build_one(clip: dict, work: str) -> dict:
    clip_id = int(clip["id"])
    source = str(clip["path"])
    src_duration = clip["duration"]
    # fallback duration via probe if needed
    if src_duration is None:
        probed_src = _probe_duration(source) if os.path.isfile(source) else None
        src_duration = probed_src if probed_src is not None else 0.0
    try:
        src_duration = float(src_duration)
    except (TypeError, ValueError):
        src_duration = 0.0
    cwidth = clip["width"]
    cheight = clip["height"]
    try:
        cwidth_i = int(cwidth) if cwidth is not None else 0
    except (TypeError, ValueError):
        cwidth_i = 0
    try:
        cheight_i = int(cheight) if cheight is not None else 0
    except (TypeError, ValueError):
        cheight_i = 0
    if cheight_i > cwidth_i and cwidth_i != 0:
        W, H = 288, 512
    else:
        W, H = 512, 288
    has_audio = bool(clip["has_audio"]) if clip["has_audio"] is not None else False

    output = _output_path(work, clip_id)
    part = _part_path(output)

    start = time.monotonic()

    if not os.path.isfile(source):
        elapsed = time.monotonic() - start
        # Determine method for record: interval None -> full
        return {
            "clip_id": clip_id,
            "path": None, "width": None, "height": None, "fps": None,
            "duration": None, "size": None,
            "method": "full",
            "seconds": elapsed,
            "error": "source missing",
            "built_at": db.now(),
            "source_duration": src_duration,
        }

    ki = keyframe_interval(source)
    chosen = "keyframes" if (ki is not None and ki <= 1.2) else "full"

    attempts: list[tuple[str, bool]] = []
    is_mac = sys.platform == "darwin"
    if is_mac:
        attempts.append((chosen, True))
        attempts.append((chosen, False))
        if chosen == "keyframes":
            attempts.append(("full", True))
            attempts.append(("full", False))
    else:
        attempts.append((chosen, False))
        if chosen == "keyframes":
            attempts.append(("full", False))

    timeout = max(600, 2 * src_duration)
    last_err = ""
    last_method = chosen

    os.makedirs(os.path.dirname(part), exist_ok=True)

    plan: list[tuple[str, bool, bool]] = [(m, hw, has_audio) for m, hw in attempts]
    if has_audio:
        plan += [(m, hw, False) for m, hw in attempts]

    for method, use_hw, attempt_has_audio in plan:
        last_method = method
        cmd = _ffmpeg_cmd(
            source=source, has_audio=attempt_has_audio, width=W, height=H,
            duration=src_duration, method=method, use_hwaccel=use_hw, part=part,
        )
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
            stderr = proc.stderr or ""
            last_err = stderr.strip()[-300:] if stderr.strip() else ""
            if proc.returncode != 0:
                continue
        except subprocess.TimeoutExpired as exc:
            err_text = ""
            if exc.stderr:
                try:
                    err_text = exc.stderr.decode() if isinstance(exc.stderr, bytes) else str(exc.stderr)
                except Exception:
                    err_text = ""
            last_err = err_text.strip()[-300:] if err_text.strip() else f"timeout after {timeout:.0f}s"
            continue
        except (OSError, subprocess.SubprocessError) as exc:
            last_err = str(exc)[-300:] if str(exc) else type(exc).__name__
            continue

        # ffmpeg exit 0: probe output
        if not os.path.isfile(part):
            last_err = "ffmpeg produced no output"[-300:]
            continue
        probed = _probe_duration(part)
        if probed is None:
            last_err = "output does not probe cleanly"[-300:]
            continue
        if not duration_ok(probed, src_duration):
            last_err = f"duration mismatch: {probed:.3f} vs {src_duration:.3f}"[-300:]
            continue

        # success
        elapsed = time.monotonic() - start
        try:
            os.replace(part, output)
        except OSError as exc:
            last_err = str(exc)[-300:] if str(exc) else type(exc).__name__
            continue
        try:
            size = os.path.getsize(output)
        except OSError:
            size = None
        return {
            "clip_id": clip_id,
            "path": output, "width": W, "height": H, "fps": 2.0,
            "duration": probed, "size": size,
            "method": method,
            "seconds": elapsed,
            "error": None,
            "built_at": db.now(),
            "source_duration": src_duration,
        }

    # all attempts failed
    elapsed = time.monotonic() - start
    try:
        if os.path.isfile(part):
            os.remove(part)
    except OSError:
        pass
    err = last_err if last_err else "ffmpeg failed"
    return {
        "clip_id": clip_id,
        "path": None, "width": None, "height": None, "fps": None,
        "duration": None, "size": None,
        "method": last_method,
        "seconds": elapsed,
        "error": err[-300:],
        "built_at": db.now(),
        "source_duration": src_duration,
    }


def build(work: str, jobs: int = 2, limit: int | None = None, force: bool = False,
          kinds: list[str] | None = None) -> dict:
    work_abs = os.path.abspath(work)
    # tolerant kinds parsing
    kind_list: list[str] | None = None
    if kinds is not None:
        if isinstance(kinds, str):
            kind_list = [k.strip() for k in kinds.split(",") if k.strip()]
            if not kind_list:
                kind_list = None
        else:
            kind_list = list(kinds)

    conn = db.connect(work_abs)
    try:
        if kind_list:
            placeholders = ",".join("?" for _ in kind_list)
            cur = conn.execute(
                f"SELECT * FROM clips WHERE skip_reason IS NULL AND kind IN ({placeholders}) ORDER BY id",
                kind_list,
            )
        else:
            cur = conn.execute("SELECT * FROM clips WHERE skip_reason IS NULL ORDER BY id")
        rows = [dict(r) for r in cur.fetchall()]

        todo: list[dict] = []
        skipped = 0
        for clip in rows:
            if force:
                todo.append(clip)
            else:
                r = conn.execute("SELECT * FROM mezz WHERE clip_id=?", (int(clip["id"]),)).fetchone()
                if r is not None and r["error"] is None and r["path"] and os.path.isfile(r["path"]):
                    skipped += 1
                    continue
                todo.append(clip)

        if limit is not None:
            todo = todo[:limit] if limit > 0 else []

        total = len(todo)
        built = 0
        failed = 0
        source_hours = 0.0

        start_all = time.monotonic()
        done = 0

        def clip_for(clip_row):
            # pass minimal dict to worker
            return _build_one(clip_row, work_abs)

        if total:
            n_jobs = max(1, int(jobs)) if jobs else 1
            with concurrent.futures.ThreadPoolExecutor(max_workers=n_jobs) as ex:
                future_map = {ex.submit(clip_for, c): c for c in todo}
                for fut in concurrent.futures.as_completed(list(future_map.keys())):
                    clip = future_map[fut]
                    try:
                        result = fut.result()
                    except Exception as exc:  # keep run going
                        result = {
                            "clip_id": int(clip["id"]),
                            "path": None, "width": None, "height": None, "fps": None,
                            "duration": None, "size": None, "method": "full",
                            "seconds": 0.0, "error": str(exc)[-300:] or type(exc).__name__,
                            "built_at": db.now(),
                            "source_duration": float(clip["duration"]) if clip["duration"] is not None else 0.0,
                        }
                    # write in main thread
                    conn.execute(
                        "INSERT OR REPLACE INTO mezz (clip_id, path, width, height, fps, duration, size, method, seconds, error, built_at)"
                        " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                        (
                            result["clip_id"], result["path"], result["width"], result["height"],
                            result["fps"], result["duration"], result["size"],
                            result["method"], result["seconds"], result["error"], result["built_at"],
                        ),
                    )
                    if result["error"] is None:
                        built += 1
                        try:
                            source_hours += float(result["source_duration"]) / 3600.0
                        except (TypeError, ValueError):
                            pass
                    else:
                        failed += 1
                    done += 1
                    if done % 10 == 0:
                        conn.commit()
                    if done % 20 == 0 and total:
                        elapsed = time.monotonic() - start_all
                        realtime = (source_hours * 3600.0 / elapsed) if elapsed > 0 else 0.0
                        avg = elapsed / done if done else 0.0
                        remaining = total - done
                        eta = avg * remaining
                        print(
                            f"mezz: {done}/{total} clips done, {source_hours:.3f} h footage, "
                            f"{realtime:.1f}x realtime, ETA {eta:.0f} s",
                            file=sys.stderr,
                        )
            conn.commit()

        seconds_total = time.monotonic() - start_all
        return {
            "built": built,
            "failed": failed,
            "skipped": skipped,
            "seconds": seconds_total,
            "source_hours": source_hours,
        }
    finally:
        conn.close()


def add_parser(subparsers) -> None:
    parser = subparsers.add_parser("mezz", help="Build mezzanine proxies")
    parser.add_argument("--work", required=True, help="Work directory")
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
            kinds = list(raw)
    result = build(
        getattr(args, "work"),
        jobs=getattr(args, "jobs", 2) if getattr(args, "jobs", None) is not None else 2,
        limit=getattr(args, "limit", None),
        force=bool(getattr(args, "force", False)),
        kinds=kinds,
    )
    seconds = float(result["seconds"])
    source_hours = float(result["source_hours"])
    speed = (source_hours * 3600.0 / seconds) if seconds > 0 else 0.0
    print(
        f"mezz: {result['built']} built, {result['failed']} failed, "
        f"{result['skipped']} already done | "
        f"{source_hours:.3f} h of footage in {seconds:.1f} s ({speed:.1f}x realtime)"
    )
    return 0

"""Cut an answer into a stringout from the camera originals (brief B8)."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys

from dailies import db
from dailies.reels import FONT_PATHS

_HWACCEL_ARGS: list[str] | None = None

_GAMMA_RE = re.compile(r'CaptureGammaEquation"\s+value="([^"]+)"')


def sony_gamma(path: str | None) -> str | None:
    """The gamma a Sony camera recorded for this clip ("s-log3-cine", "rec709", ...), read from
    the <stem>M01.XML sidecar it writes next to every clip. None when there is no sidecar."""
    if not path:
        return None
    xml = os.path.splitext(path)[0] + "M01.XML"
    if not os.path.isfile(xml):
        return None
    try:
        with open(xml, "r", encoding="utf-8", errors="replace") as fh:
            text = fh.read(262144)
    except OSError:
        return None
    m = _GAMMA_RE.search(text)
    return m.group(1).strip().lower() if m else None


def hwaccel_args() -> list[str]:
    global _HWACCEL_ARGS
    if _HWACCEL_ARGS is not None:
        return list(_HWACCEL_ARGS)
    try:
        proc = subprocess.run(["ffmpeg", "-hide_banner", "-hwaccels"], capture_output=True, text=True, timeout=10)
        words = (proc.stdout or "").split()
        _HWACCEL_ARGS = ["-hwaccel", "videotoolbox"] if "videotoolbox" in words else []
    except Exception:
        _HWACCEL_ARGS = []
    return list(_HWACCEL_ARGS)


def label_fontsize(width, height) -> int:
    return max(10, round(min(width, height) / 30))


def _escape_lut(path: str) -> str:
    return path.replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'")


def auto_size(segments) -> str:
    if not segments:
        return "1920x1080"
    n = len(segments)
    portrait = sum(1 for s in segments if s.get("portrait"))
    if portrait * 2 > n:
        return "1080x1920"
    return "1920x1080"


def label_text(segment: dict) -> str:
    relpath = segment.get("relpath") or ""
    base = os.path.basename(relpath)
    try:
        start_val = float(segment.get("start", 0))
    except (TypeError, ValueError):
        start_val = 0.0
    total = int(start_val // 1) if start_val >= 0 else int(start_val // 1)
    hours = total // 3600
    rem = total % 3600
    mins = rem // 60
    secs = rem % 60
    if hours:
        stamp = f"{hours}:{mins:02d}:{secs:02d}"
    else:
        stamp = f"{mins:02d}:{secs:02d}"
    return f"{base}  {stamp}"


def plan_cut(conn, answer_id: int, *, pre: float = 1.0, post: float = 4.0, max_items: int = 20,
             only_verified: bool = False) -> list[dict]:
    row = conn.execute("SELECT id, result FROM answers WHERE id=?", (answer_id,)).fetchone()
    if row is None:
        return []
    try:
        payload = json.loads(row["result"])
    except (TypeError, ValueError):
        return []
    results = payload.get("results") if isinstance(payload, dict) else None
    if not isinstance(results, list):
        return []

    def rank_key(item):
        try:
            return int(item.get("rank"))
        except (TypeError, ValueError, AttributeError):
            return 0

    ordered = sorted(results, key=rank_key)
    segments: list[dict] = []
    flat_cache: dict[int, bool] = {}

    for result in ordered:
        if not isinstance(result, dict):
            continue
        verified = result.get("verified")
        if verified is False:
            continue
        if only_verified and verified is not True:
            continue
        try:
            clip_id = int(result.get("clip_id"))
        except (TypeError, ValueError):
            continue
        clip = conn.execute(
            "SELECT path, relpath, duration, has_audio, width, height FROM clips WHERE id=?", (clip_id,)
        ).fetchone()
        if clip is None:
            continue
        try:
            src_time = float(result.get("src_time"))
        except (TypeError, ValueError):
            continue
        kind = result.get("kind")
        if kind == "clip":
            start = src_time
            end = start + float(pre) + float(post)
        else:
            start = src_time - float(pre)
            end = src_time + float(post)
        duration = clip["duration"]
        if start < 0:
            start = 0.0
        if duration is not None and end > float(duration):
            end = float(duration)
        end = float(end)
        start = float(start)
        if end - start < 1.0:
            continue
        if clip_id not in flat_cache:
            flat = False
            for log_row in conn.execute("SELECT quality FROM logs WHERE clip_id=?", (clip_id,)).fetchall():
                quality = log_row["quality"]
                if quality is None:
                    continue
                try:
                    arr = json.loads(quality)
                except (TypeError, ValueError):
                    continue
                if isinstance(arr, list) and "flat_log" in arr:
                    flat = True
                    break
            # The camera's own record beats the model's eye: Sony writes the gamma of every
            # clip into a sidecar XML. Without one, a LUT made for S-Log3 is only applied to
            # Sony footage (or footage of unknown make) that Ember flagged as flat.
            gamma = sony_gamma(clip["path"])
            if gamma is not None:
                flat = gamma.startswith("s-log3")
            else:
                make_row = conn.execute("SELECT make FROM clips WHERE id=?", (clip_id,)).fetchone()
                make = (make_row["make"] or "").strip().lower() if make_row is not None else ""
                if make and make != "sony":
                    flat = False
            flat_cache[clip_id] = flat
        try:
            portrait = int(clip["height"]) > int(clip["width"])
        except (TypeError, ValueError, KeyError, IndexError):
            portrait = False
        seg = {
            "clip_id": clip_id,
            "path": clip["path"],
            "relpath": clip["relpath"],
            "start": start,
            "end": end,
            "text": result.get("text", ""),
            "rank": result.get("rank"),
            "has_audio": bool(clip["has_audio"]),
            "flat": flat_cache[clip_id],
            "portrait": portrait,
        }
        # Merge with same-clip segments that overlap or come within 1s.
        while True:
            hit = None
            for existing in segments:
                if existing["clip_id"] != clip_id:
                    continue
                if not (seg["start"] > existing["end"] + 1.0 or seg["end"] + 1.0 < existing["start"]):
                    hit = existing
                    break
            if hit is None:
                break
            hit["start"] = min(hit["start"], seg["start"])
            hit["end"] = max(hit["end"], seg["end"])
            seg = hit
            # absorb any other segment now close to the widened one
            other = None
            for existing in list(segments):
                if existing is seg:
                    continue
                if existing["clip_id"] != clip_id:
                    continue
                if not (existing["start"] > seg["end"] + 1.0 or existing["end"] + 1.0 < seg["start"]):
                    other = existing
                    break
            if other is not None:
                seg["start"] = min(seg["start"], other["start"])
                seg["end"] = max(seg["end"], other["end"])
                segments.remove(other)
            else:
                break
        if seg not in segments:
            segments.append(seg)

    segments.sort(key=lambda s: (s["rank"] if isinstance(s["rank"], (int, float)) else 0))
    if max_items is not None:
        segments = segments[: int(max_items)]
    for s in segments:
        s["start"] = round(float(s["start"]), 3)
        s["end"] = round(float(s["end"]), 3)
    return segments


def cut(work: str, answer_id: int, out: str | None = None, *, pre: float = 1.0, post: float = 4.0,
        max_items: int = 20, only_verified: bool = False, size: str = "auto",
        lut: str | None = None, label: bool = False) -> dict:
    abs_work = os.path.abspath(work)
    conn = db.connect(abs_work)
    try:
        segments = plan_cut(conn, answer_id, pre=pre, post=post, max_items=max_items, only_verified=only_verified)
        qrow = conn.execute("SELECT question FROM answers WHERE id=?", (answer_id,)).fetchone()
        question = qrow["question"] if qrow is not None else ""
    finally:
        conn.close()

    out_path = out if out is not None else os.path.join(abs_work, "cuts", "answer-%d.mp4" % int(answer_id))
    tmp_dir = os.path.join(abs_work, "cuts", "tmp-%d" % int(answer_id))
    os.makedirs(tmp_dir, exist_ok=True)

    try:
        # parse size
        if size == "auto":
            existing = [s for s in segments if s.get("path") and os.path.isfile(s["path"])]
            size = auto_size(existing)
        try:
            w_str, h_str = size.split("x")
            width = int(w_str)
            height = int(h_str)
        except (ValueError, AttributeError):
            width, height = 1920, 1080
            size = "1920x1080"
        else:
            size = f"{width}x{height}"

        rendered: list[tuple[dict, str]] = []
        skipped: list[dict] = []
        seg_index = 0
        for seg in segments:
            src = seg["path"]
            if not src or not os.path.isfile(src):
                skipped.append({"clip_id": seg["clip_id"], "relpath": seg["relpath"], "reason": "source missing"})
                continue
            d = round(float(seg["end"]) - float(seg["start"]), 3)
            label_filter = ""
            if label:
                label_path = os.path.join(tmp_dir, "label-%03d.txt" % seg_index)
                with open(label_path, "w", encoding="utf-8") as lf:
                    lf.write(label_text(seg))
                font_file = next((p for p in FONT_PATHS if os.path.isfile(p)), None)
                if font_file:
                    font_part = f"fontfile={_escape_lut(font_file)}"
                else:
                    font_part = "font=monospace"
                label_filter = (f",drawtext={font_part}:textfile={_escape_lut(label_path)}"
                                 f":x=24:y=h-th-24:fontsize={label_fontsize(width, height)}:fontcolor=white"
                                 f":box=1:boxcolor=black@0.6:boxborderw=10")
            # The LUT goes on after scaling (a 4K frame costs four times as much) and before the
            # padding, so the bars stay black.
            vf = (f"scale={width}:{height}:force_original_aspect_ratio=decrease"
                  + (f",lut3d=file={_escape_lut(lut)}:interp=tetrahedral" if (lut is not None and seg["flat"]) else "")
                  + f",pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:black,setsar=1,fps=24000/1001"
                  + label_filter
                  + ",format=yuv420p")
            tmp_out = os.path.join(tmp_dir, "seg-%03d.mp4" % seg_index)
            seg_index += 1
            hw = list(hwaccel_args())
            cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y"] + hw + [
                   "-ss", "%.3f" % float(seg["start"]), "-t", "%.3f" % d, "-i", src]
            if not seg["has_audio"]:
                cmd += ["-f", "lavfi", "-t", "%.3f" % d, "-i", "anullsrc=r=48000:cl=stereo"]
                audio_map = "1:a:0"
            else:
                audio_map = "0:a:0"
            cmd += ["-vf", vf, "-map", "0:v:0", "-map", audio_map,
                    "-t", "%.3f" % d,
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
                    "-c:a", "aac", "-ar", "48000", "-ac", "2", "-b:a", "160k",
                    tmp_out]
            if hw:
                cmds = [cmd, cmd[:5] + cmd[5 + len(hw):]]
            else:
                cmds = [cmd]
            last_reason = ""
            ok = False
            for attempt in cmds:
                try:
                    proc = subprocess.run(attempt, capture_output=True, text=True, timeout=600)
                except subprocess.SubprocessError as exc:
                    stderr = getattr(exc, "stderr", "") or str(exc)
                    if isinstance(stderr, bytes):
                        stderr = stderr.decode("utf-8", "replace")
                    last_reason = stderr[-200:]
                    continue
                if proc.returncode == 0:
                    ok = True
                    break
                last_reason = (proc.stderr or "")[-200:]
            if not ok:
                skipped.append({"clip_id": seg["clip_id"], "relpath": seg["relpath"], "reason": last_reason})
                continue
            rendered.append((seg, tmp_out))

        if not rendered:
            return {"out": None, "segments": 0, "skipped": len(skipped), "duration": 0.0, "size": size}

        list_path = os.path.join(tmp_dir, "list.txt")
        with open(list_path, "w", encoding="utf-8") as f:
            for _, path in rendered:
                f.write("file '%s'\n" % os.path.abspath(path))

        part_path = out_path + ".part.mp4"
        out_dir = os.path.dirname(os.path.abspath(out_path))
        os.makedirs(out_dir, exist_ok=True)
        concat_cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                      "-f", "concat", "-safe", "0", "-i", list_path,
                      "-c", "copy", "-movflags", "+faststart", part_path]
        proc = subprocess.run(concat_cmd, capture_output=True, text=True, timeout=600)
        if proc.returncode != 0:
            # treat all as skipped? spec: ffmpeg call fails skipped.
            # Keep rendered files failed: mark them skipped
            if os.path.exists(part_path):
                try:
                    os.remove(part_path)
                except OSError:
                    pass
            reason = (proc.stderr or "")[-200:]
            for seg, _ in rendered:
                skipped.append({"clip_id": seg["clip_id"], "relpath": seg["relpath"], "reason": reason})
            return {"out": None, "segments": 0, "skipped": len(skipped), "duration": 0.0, "size": size}
        os.replace(part_path, out_path)

        total = 0.0
        sidecar_segments = []
        for seg, _ in rendered:
            d = round(float(seg["end"]) - float(seg["start"]), 3)
            entry = dict(seg)
            entry["out_start"] = round(total, 3)
            sidecar_segments.append(entry)
            total += d
        duration = round(total, 3)

        if out_path.endswith(".mp4"):
            sidecar_path = out_path[:-4] + ".json"
        else:
            sidecar_path = out_path + ".json"
        payload = {
            "answer_id": int(answer_id),
            "question": question,
            "out": out_path,
            "duration": duration,
            "segments": sidecar_segments,
            "skipped": skipped,
            "size": size,
            "label": bool(label),
        }
        with open(sidecar_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2)

        return {"out": out_path, "segments": len(rendered), "skipped": len(skipped), "duration": duration, "size": size}
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def add_parser(subparsers) -> None:
    parser = subparsers.add_parser("cut", help="Turn an answer into a stringout")
    parser.add_argument("--work", required=True, help="Work directory")
    parser.add_argument("--answer", required=True, type=int, help="Answer id")
    parser.add_argument("--out", default=None, help="Output file")
    parser.add_argument("--pre", type=float, default=1.0)
    parser.add_argument("--post", type=float, default=4.0)
    parser.add_argument("--max", dest="max_items", type=int, default=20)
    parser.add_argument("--only-verified", action="store_true")
    parser.add_argument("--size", default="auto")
    parser.add_argument("--lut", default=None)
    parser.add_argument("--label", action="store_true")
    parser.set_defaults(func=run)


def run(args) -> int:
    result = cut(
        getattr(args, "work"),
        int(getattr(args, "answer")),
        getattr(args, "out", None),
        pre=float(getattr(args, "pre", 1.0)),
        post=float(getattr(args, "post", 4.0)),
        max_items=int(getattr(args, "max_items", 20)) if getattr(args, "max_items", None) is not None else 20,
        only_verified=bool(getattr(args, "only_verified", False)),
        size=getattr(args, "size", "auto") or "auto",
        lut=getattr(args, "lut", None),
        label=bool(getattr(args, "label", False)),
    )
    if not result["out"]:
        print(f"cut: answer {int(getattr(args, 'answer'))} not found or nothing could be cut", file=sys.stderr)
        return 1
    print(f"cut: {result['segments']} segments, {float(result['duration']):.1f} s -> {result['out']}")
    return 0

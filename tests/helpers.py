"""Shared test helpers: synthetic clips made with ffmpeg, temp work dirs, ffprobe wrappers."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP_ROOT = os.path.join(REPO, ".tmp")


def tmpdir(prefix: str = "t") -> str:
    """A fresh temp directory inside the repo (so it works inside a sandbox)."""
    os.makedirs(TMP_ROOT, exist_ok=True)
    return tempfile.mkdtemp(prefix=prefix + "-", dir=TMP_ROOT)


def rmtree(path: str) -> None:
    shutil.rmtree(path, ignore_errors=True)


def make_clip(
    path: str,
    seconds: float = 3.0,
    size: str = "640x360",
    rate: int = 30,
    audio: bool = True,
    gop: int = 15,
) -> str:
    """Write a synthetic H.264 clip. `size` is WxH; use e.g. "360x640" for portrait."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
           "-f", "lavfi", "-i", f"testsrc2=size={size}:rate={rate}:duration={seconds}"]
    if audio:
        cmd += ["-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}"]
    cmd += ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-g", str(gop), "-keyint_min", str(gop), "-sc_threshold", "0"]
    if audio:
        cmd += ["-c:a", "aac", "-b:a", "64k", "-shortest"]
    cmd += [path]
    subprocess.run(cmd, check=True)
    return path


def probe(path: str) -> dict:
    """ffprobe a file: returns {"format": {...}, "streams": [...]}."""
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", path],
        check=True, capture_output=True, text=True,
    ).stdout
    return json.loads(out)


def video_stream(path: str) -> dict:
    return next(s for s in probe(path)["streams"] if s["codec_type"] == "video")


def audio_stream(path: str) -> dict | None:
    return next((s for s in probe(path)["streams"] if s["codec_type"] == "audio"), None)


def duration(path: str) -> float:
    return float(probe(path)["format"]["duration"])


def keyframe_flags(path: str) -> list[bool]:
    """One bool per video packet: True when the packet is a keyframe."""
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "packet=flags",
         "-of", "csv=p=0", path],
        check=True, capture_output=True, text=True,
    ).stdout
    return ["K" in line for line in out.splitlines() if line.strip()]


def add_clip_row(conn, path: str, root: str) -> int:
    """Insert a minimal clips row for `path` straight from ffprobe (for tests that skip `scan`)."""
    from dailies import db

    st = os.stat(path)
    v = video_stream(path)
    a = audio_stream(path)
    cur = conn.execute(
        "INSERT INTO clips (path, root, relpath, size, mtime, duration, width, height, rotation, fps,"
        " vcodec, acodec, has_audio, kind, probed_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (os.path.abspath(path), os.path.abspath(root), os.path.relpath(path, root), st.st_size, st.st_mtime,
         duration(path), int(v["width"]), int(v["height"]), 0, 30.0,
         v["codec_name"], a["codec_name"] if a else None, 1 if a else 0, "camera", db.now()),
    )
    conn.commit()
    return int(cur.lastrowid)


def make_mezz(path: str, seconds: float, color: str = "red", portrait: bool = False) -> str:
    """Write a file shaped exactly like a `dailies mezz` proxy: solid colour, 2 fps, all-intra, mono 16 kHz."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    size = "288x512" if portrait else "512x288"
    subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
         "-f", "lavfi", "-i", f"color=c={color}:s={size}:r=2:d={seconds}",
         "-f", "lavfi", "-i", f"sine=frequency=330:duration={seconds}",
         "-t", str(seconds),
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "26", "-g", "1", "-r", "2", "-pix_fmt", "yuv420p",
         "-c:a", "aac", "-ac", "1", "-ar", "16000", "-b:a", "32k", "-movflags", "+faststart", path],
        check=True,
    )
    return path


def add_fake_clip(conn, root: str, relpath: str, seconds: float, portrait: bool = False, kind: str = "camera") -> int:
    """Insert a usable clips row whose source file does not need to exist (enough for `reels`)."""
    from dailies import db

    root = os.path.abspath(root)
    width, height = (2160, 3840) if portrait else (3840, 2160)
    cur = conn.execute(
        "INSERT INTO clips (path, root, relpath, size, mtime, duration, width, height, rotation, fps,"
        " vcodec, acodec, has_audio, kind, probed_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (os.path.join(root, relpath), root, relpath, 1000, 0.0, seconds, width, height, 0, 30.0,
         "hevc", "pcm_s16be", 1, kind, db.now()),
    )
    conn.commit()
    return int(cur.lastrowid)


def add_mezz_row(conn, clip_id: int, path: str) -> None:
    """Insert the mezz row for an existing proxy file, measured with ffprobe."""
    from dailies import db

    v = video_stream(path)
    conn.execute(
        "INSERT OR REPLACE INTO mezz (clip_id, path, width, height, fps, duration, size, method, seconds, error, built_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (clip_id, os.path.abspath(path), int(v["width"]), int(v["height"]), 2.0, duration(path),
         os.path.getsize(path), "keyframes", 0.1, None, db.now()),
    )
    conn.commit()


def pixel(path: str, t: float, x: int, y: int) -> tuple[int, int, int]:
    """RGB of pixel (x, y) in the first frame at or after time `t` (seconds)."""
    v = video_stream(path)
    width = int(v["width"])
    raw = subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-ss", f"{t:.3f}", "-i", path,
         "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
        check=True, capture_output=True,
    ).stdout
    offset = (y * width + x) * 3
    return (raw[offset], raw[offset + 1], raw[offset + 2])

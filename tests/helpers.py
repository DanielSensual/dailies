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

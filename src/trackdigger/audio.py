"""ffmpeg helpers: silence detection, cuts, and MP3 rendering."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

Cuts = list[list[float]]


class FfmpegMissing(RuntimeError):
    pass


def ffmpeg() -> str:
    exe = shutil.which("ffmpeg")
    if not exe:
        raise FfmpegMissing(
            "ffmpeg was not found. Install it (macOS: `brew install ffmpeg`, "
            "Windows: `winget install ffmpeg`) and make sure it is on PATH."
        )
    return exe


def _run(args: list[str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run(args, capture_output=True, text=True, **kw)


def duration(path: Path) -> float:
    """Duration in seconds, read by decoding the header with ffmpeg (no ffprobe needed)."""
    out = _run([ffmpeg(), "-hide_banner", "-i", str(path)]).stderr
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", out)
    if not m:
        raise RuntimeError(f"Could not read the duration of {path.name}")
    h, mnt, s = m.groups()
    return int(h) * 3600 + int(mnt) * 60 + float(s)


def detect_silence(path: Path, noise_db: int = -45, min_len: float = 0.8) -> Cuts:
    """All silent stretches longer than min_len seconds."""
    out = _run(
        [
            ffmpeg(),
            "-hide_banner",
            "-nostats",
            "-i",
            str(path),
            "-vn",
            "-af",
            f"silencedetect=noise={noise_db}dB:d={min_len}",
            "-f",
            "null",
            "-",
        ]
    ).stderr
    starts = [float(x) for x in re.findall(r"silence_start:\s*(-?[\d.]+)", out)]
    ends = [float(x) for x in re.findall(r"silence_end:\s*([\d.]+)", out)]
    segments: Cuts = []
    for i, start in enumerate(starts):
        end = ends[i] if i < len(ends) else None
        segments.append([max(0.0, start), end if end is not None else -1.0])
    return segments


def edge_silence(segments: Cuts, total: float, slack: float = 0.25) -> Cuts:
    """Keep only silence at the very start or end of the track (the parts worth pre-marking)."""
    edges: Cuts = []
    for start, end in segments:
        if end < 0:
            end = total
        if start <= slack or end >= total - slack:
            edges.append([round(start, 2), round(min(end, total), 2)])
    return edges


def merge_cuts(cuts: Cuts, total: float | None = None, min_len: float = 0.05) -> Cuts:
    """Clip, sort and merge overlapping cut ranges."""
    clean: Cuts = []
    for a, b in sorted((min(a, b), max(a, b)) for a, b in cuts):
        a = max(0.0, a)
        if total is not None:
            b = min(b, total)
        if b - a < min_len:
            continue
        if clean and a <= clean[-1][1]:
            clean[-1][1] = max(clean[-1][1], b)
        else:
            clean.append([round(a, 3), round(b, 3)])
    return clean


def cut_filter(cuts: Cuts) -> str | None:
    """An ffmpeg filter graph (for -filter_complex, output [out]) that keeps everything except
    the given ranges, or None if there is nothing to cut. Each kept part is trimmed exactly
    with atrim and the parts are joined with concat, which works the same in every ffmpeg
    version (aselect on frame times stopped cutting in ffmpeg 8)."""
    if not cuts:
        return None
    keep: list[tuple[float, float | None]] = []
    start = 0.0
    for a, b in cuts:
        if a > start:
            keep.append((start, a))
        start = max(start, b)
    keep.append((start, None))  # the rest, to the end
    parts = []
    for i, (a, b) in enumerate(keep):
        trim = f"start={a}" + (f":end={b}" if b is not None else "")
        parts.append(f"[s{i}]atrim={trim},asetpts=PTS-STARTPTS[k{i}]")
    n = len(keep)
    split = f"[0:a]asplit={n}" + "".join(f"[s{i}]" for i in range(n)) if n > 1 else "[0:a]anull[s0]"
    join = "".join(f"[k{i}]" for i in range(n)) + f"concat=n={n}:v=0:a=1[out]"
    return ";".join([split, *parts, join])


def render_mp3(
    src: Path,
    dest: Path,
    cuts: Cuts | None = None,
    quality: int = 0,
    segment: tuple[float, float] | None = None,
) -> Path:
    """Encode src to an MP3 at dest, removing the cut ranges. Writes atomically. With
    ``segment`` only that part of the audio is encoded (a song out of a mix)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.stem + ".part.mp3")
    args = [
        ffmpeg(),
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        *(["-ss", f"{segment[0]:.3f}", "-t", f"{segment[1] - segment[0]:.3f}"] if segment else []),
        "-i",
        str(src),
        "-vn",
        "-map_metadata",
        "-1",
    ]
    flt = cut_filter(merge_cuts(cuts or []))
    if flt:
        args += ["-filter_complex", flt, "-map", "[out]"]
    args += ["-codec:a", "libmp3lame", "-q:a", str(quality), str(tmp)]
    proc = _run(args)
    if proc.returncode != 0:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"ffmpeg failed on {src.name}: {proc.stderr.strip()[-500:]}")
    os.replace(tmp, dest)
    return dest


def to_jpeg(data: bytes) -> bytes:
    """Convert any image ffmpeg can read (webp thumbnails, png) to JPEG."""
    if data[:3] == b"\xff\xd8\xff":
        return data
    proc = subprocess.run(
        [
            ffmpeg(),
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            "pipe:0",
            "-f",
            "image2",
            "-vcodec",
            "mjpeg",
            "-q:v",
            "3",
            "pipe:1",
        ],
        input=data,
        capture_output=True,
    )
    if proc.returncode != 0 or not proc.stdout:
        raise RuntimeError("Could not convert the cover image to JPEG")
    return proc.stdout

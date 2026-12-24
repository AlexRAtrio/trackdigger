"""ffmpeg helpers: silence detection, cuts, and MP3 rendering."""

from __future__ import annotations

import math
import operator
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


_ASF = bytes.fromhex("3026b2758e66cf11")  # WMA
_WEBM = bytes.fromhex("1a45dfa3")  # also Matroska: Opus sound saved from YouTube


def is_mp3(path: Path) -> bool:
    """False when the file is really another format (Opus, AAC, M4A, WAV...), whatever its name
    says: old collections hold YouTube sound called .mp3, and ID3 tags in front of those make
    them unplayable. A file that can't be recognised counts as an MP3."""
    with path.open("rb") as f:
        head = f.read(10)
        if head[:3] == b"ID3" and len(head) == 10:  # skip the tag, the sound starts behind it
            size = (head[6] << 21) | (head[7] << 14) | (head[8] << 7) | head[9]
            f.seek(10 + size)
        else:
            f.seek(0)
        start = f.read(4096).lstrip(b"\0")
    # "ftyp" is the second word of an M4A; its first (the size) may have lost its zero bytes
    if b"ftyp" in start[:8] or start[:4] in (b"RIFF", b"OggS", b"fLaC", _WEBM) or start[:8] == _ASF:
        return False
    aac = len(start) > 1 and start[0] == 0xFF and start[1] & 0xF6 == 0xF0
    return not aac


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


def envelope(path: Path, seconds: float, start: float = 0.0, rate: int = 5) -> list[float]:
    """Loudness of the first `seconds` of a file (from `start`), `rate` values a second.
    Enough to line up two copies of the same recording."""
    import array

    sr = 4000
    out = subprocess.run(
        [
            ffmpeg(),
            "-hide_banner",
            "-nostats",
            "-ss",
            str(start),
            "-t",
            str(seconds),
            "-i",
            str(path),
            "-vn",
            "-ac",
            "1",
            "-ar",
            str(sr),
            "-f",
            "s16le",
            "-",
        ],
        capture_output=True,
    ).stdout
    samples = array.array("h")
    samples.frombytes(out[: len(out) - len(out) % 2])
    step = sr // rate
    env = []
    for i in range(0, len(samples) - step + 1, step):
        chunk = samples[i : i + step]
        env.append((sum(x * x for x in chunk) / step) ** 0.5)
    return env


def best_lag(ours: list[float], theirs: list[float], max_lag: int) -> tuple[int, float, float]:
    """The shift (in envelope steps) that lines `theirs` up with `ours`:
    ours[i] ~ theirs[i - lag]. Returns (lag, correlation, best correlation at least
    5 seconds' worth of steps away), correlations between -1 and 1."""

    def norm(xs: list[float]) -> list[float]:
        logs = [math.log1p(x) for x in xs]
        mean = sum(logs) / len(logs)
        sd = (sum((v - mean) ** 2 for v in logs) / len(logs)) ** 0.5 or 1.0
        return [(v - mean) / sd for v in logs]

    a, b = norm(ours), norm(theirs)
    scores: dict[int, float] = {}
    for lag in range(-max_lag, max_lag + 1):
        lo, hi = max(0, lag), min(len(a), len(b) + lag)
        if hi - lo < len(a) // 3:
            continue
        seg_a, seg_b = a[lo:hi], b[lo - lag : hi - lag]
        scores[lag] = sum(map(operator.mul, seg_a, seg_b)) / (hi - lo)
    if not scores:
        return 0, 0.0, 0.0
    lag = max(scores, key=scores.__getitem__)
    far = [s for k, s in scores.items() if abs(k - lag) >= 25]
    return lag, scores[lag], max(far, default=0.0)

"""Find another upload of a song whose video is gone (deleted, blocked, private).

The song keeps the name of the video that was in your playlist: only the audio comes from the
other upload. TrackDigger uses another upload by itself only when it is clearly the same
recording (every word of the artist and title, no live/cover/remix it didn't have, and the same
length or an official "Topic"/VEVO upload). Anything less certain is shown under Review for you
to pick, or to say none of them.
"""

from __future__ import annotations

import html
import json
import logging
import re
from typing import TYPE_CHECKING

from .db import now
from .titles import parse_title

if TYPE_CHECKING:
    from .db import Track
    from .pipeline import Engine, Job

log = logging.getLogger(__name__)

GONE = ("video unavailable", "video is private", "playlist or video is private")
PLACEHOLDERS = {"[deleted video]", "[private video]", "deleted video", "private video"}
# Words that make a different recording (or not a recording of the song at all).
VERSION = {
    "live", "cover", "karaoke", "remix", "instrumental", "acoustic", "demo", "unplugged",
    "slowed", "reverb", "sped", "nightcore", "8d", "reaction", "tutorial", "lesson", "piano",
    "guitar", "mix", "mixtape", "medley", "concert", "session", "rehearsal", "edit",
}  # fmt: skip
# Words that say nothing about the recording.
NOISE = {
    "official", "video", "audio", "music", "lyrics", "lyric", "hd", "hq", "4k", "remastered",
    "remaster", "full", "song", "mv", "topic", "vevo", "with", "the", "a", "an", "and", "de",
    "feat", "ft", "by", "of", "in", "on", "visualizer", "clip", "version", "original",
}  # fmt: skip


def _words(text: str | None) -> set[str]:
    import unicodedata

    text = unicodedata.normalize("NFKD", (text or "").lower())
    text = "".join(c for c in text if not unicodedata.combining(c))
    return set(re.findall(r"\w+", text))


def is_gone(track: Track) -> bool:
    err = (track.error or "").lower()
    return track.status == "failed" and any(g in err for g in GONE)


def known_name(track: Track) -> str | None:
    t = (track.yt_title or "").strip()
    if not t or t == track.video_id or t.lower() in PLACEHOLDERS:
        return None
    return t


def wayback_name(engine: Engine, video_id: str) -> str | None:
    """The title of a deleted video, from the Internet Archive's copy of its page (if any)."""
    try:
        found = engine.http.get_json(
            "https://archive.org/wayback/available",
            {"url": f"youtube.com/watch?v={video_id}"},
        )
        snap = ((found or {}).get("archived_snapshots") or {}).get("closest") or {}
        if not snap.get("available") or not snap.get("url"):
            return None
        page = engine.http.get_bytes(snap["url"])
    except Exception:  # noqa: BLE001 - the archive is a nice-to-have
        log.debug("Wayback lookup failed for %s", video_id, exc_info=True)
        return None
    if not page:
        return None
    text = page.decode("utf-8", "replace")
    for pattern in (
        r'<meta\s+(?:property|name)="og:title"\s+content="([^"]+)"',
        r'<meta\s+name="title"\s+content="([^"]+)"',
        r"<title>(.*?)</title>",
    ):
        m = re.search(pattern, text, re.S | re.I)
        if m:
            name = html.unescape(m.group(1)).strip()
            name = re.sub(r"\s*-\s*YouTube\s*$", "", name).strip()
            if name and name.lower() not in ("youtube", *PLACEHOLDERS):
                return name
    return None


def judge(name: str, duration: float | None, cand: dict) -> dict:
    """How well one search result fits the lost video. 'sure' only when it is clearly the
    same recording."""
    parsed = parse_title(name)
    want = _words(name) - NOISE
    need = (_words(parsed.artist) | _words(parsed.title)) - NOISE if parsed.artist else want
    got = _words(cand.get("title")) | _words(cand.get("channel") or cand.get("uploader"))
    versions_wanted = want & VERSION
    versions_got = (_words(cand.get("title")) - NOISE) & VERSION
    extra_versions = versions_got - versions_wanted
    missing_versions = versions_wanted - versions_got
    score = len(want & got) / len(want) if want else 0.0
    score -= 0.3 * len(extra_versions | missing_versions)
    length = cand.get("duration")
    same_length = bool(duration and length and abs(duration - length) <= 4)
    if duration and length and abs(duration - length) > 15:
        score -= 0.3
    channel = (cand.get("channel") or cand.get("uploader") or "").lower()
    official = channel.endswith(" - topic") or "vevo" in channel
    sure = bool(
        need
        and need <= got
        and not extra_versions
        and not missing_versions
        and (same_length or (not duration and official))
    )
    return {
        "id": cand["id"],
        "title": cand.get("title") or cand["id"],
        "channel": cand.get("channel") or cand.get("uploader"),
        "duration": length,
        "score": round(max(score, 0.0), 2),
        "sure": sure,
    }


def look_for(engine: Engine, track: Track, job: Job | None = None) -> dict:
    """Search for another upload of one lost song and remember what was found."""
    st = engine.state
    name = known_name(track) or wayback_name(engine, track.video_id)
    result: dict = {"name": name, "candidates": [], "status": "none", "chosen": None}
    if name:
        try:
            found = engine.backend.search(name, engine.settings.cookies_spec(), n=8)
        except Exception as e:  # noqa: BLE001 - try again on a later sync
            log.debug("Search failed for %s", name, exc_info=True)
            if job:
                job.say(f"  Could not search for {name}: {e}")
            return result
        judged = [judge(name, track.duration, c) for c in found if c.get("id") != track.video_id]
        judged.sort(key=lambda c: (c["sure"], c["score"]), reverse=True)
        result["candidates"] = [c for c in judged if c["sure"] or c["score"] >= 0.5][:4]
        if result["candidates"] and result["candidates"][0]["sure"]:
            result["status"], result["chosen"] = "used", result["candidates"][0]["id"]
        elif result["candidates"]:
            result["status"] = "ask"
    with st.tx() as c:
        c.execute(
            "INSERT OR REPLACE INTO replacements (video_id, name, candidates, status, chosen, "
            "checked_at) VALUES (?, ?, ?, ?, ?, ?)",
            (
                track.video_id,
                name,
                json.dumps(result["candidates"], ensure_ascii=False),
                result["status"],
                result["chosen"],
                now(),
            ),
        )
    if name and track.yt_title != name and not known_name(track):
        track.yt_title = name  # the video's real name, so the song is named after it
        st.save(track)
    return result


def get(engine: Engine, video_id: str) -> dict | None:
    row = engine.state._one("SELECT * FROM replacements WHERE video_id = ?", (video_id,))
    if row is None:
        return None
    out = dict(row)
    out["candidates"] = json.loads(out["candidates"] or "[]")
    return out


def source_id(engine: Engine, track: Track) -> str:
    """The video the audio comes from: the song's own, or the upload chosen in its place."""
    r = engine.state._one(
        "SELECT chosen FROM replacements WHERE video_id = ? AND status = 'used'",
        (track.video_id,),
    )
    return r["chosen"] if r and r["chosen"] else track.video_id


def to_check(engine: Engine) -> list[dict]:
    """Lost songs with possible other uploads, waiting for you to pick."""
    out = []
    for r in engine.state._all("SELECT * FROM replacements WHERE status = 'ask' ORDER BY name"):
        t = engine.state.get(r["video_id"])
        if t is None or t.status != "failed":
            continue
        out.append({"track": t, "name": r["name"], "candidates": json.loads(r["candidates"])})
    return out


def choose(engine: Engine, video_id: str, chosen: str | None) -> None:
    """Use this upload instead (None: none of them fit; the song stays failed)."""
    st = engine.state
    with st.tx() as c:
        c.execute(
            "UPDATE replacements SET status = ?, chosen = ? WHERE video_id = ?",
            ("used" if chosen else "rejected", chosen, video_id),
        )
    if chosen:
        t = st.get(video_id)
        if t is not None:
            t.status, t.error, t.source_path = "new", None, None
            st.save(t)


def run(engine: Engine, job: Job) -> list[Track]:
    """Look for other uploads of songs whose video is gone (each song once). Returns the songs
    that got one for sure, ready to download again."""
    checked = {r["video_id"] for r in engine.state._all("SELECT video_id FROM replacements")}
    lost = [t for t in engine.state.tracks(status="failed") if is_gone(t)]
    todo = [t for t in lost if t.video_id not in checked]
    if not todo:
        return []
    job.say(f"Looking for other uploads of {len(todo)} song(s) whose video is gone")
    ready = []
    for t in todo:
        job.checkpoint()
        r = look_for(engine, t, job)
        label = r["name"] or t.video_id
        if r["status"] == "used":
            job.say(f"  {label}: using another upload ({r['candidates'][0]['title']})")
            t = engine.state.get(t.video_id)
            t.status, t.error, t.source_path = "new", None, None
            ready.append(engine.state.save(t))
        elif r["status"] == "ask":
            job.say(f"  {label}: {len(r['candidates'])} possible upload(s), check them in Review")
        else:
            job.say(f"  {label}: {'name unknown' if not r['name'] else 'nothing found'}")
    return ready

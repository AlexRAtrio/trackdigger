"""The LLM clean-up step: find proposals, and apply the ones you approved.

Nothing here changes the library until ``apply`` runs on proposals you approved.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING

from . import ai
from .titles import normalize, similarity

if TYPE_CHECKING:
    from .db import Track
    from .pipeline import Engine, Job

VARIOUS = "Various Artists"
MAX_TEXT = 200


def _label(t: Track) -> str:
    return f"{t.artist or '?'} – {t.title or t.yt_title}" + (f" ({t.album})" if t.album else "")


def _clean(value) -> str | None:
    if not isinstance(value, str):
        return None
    value = " ".join(value.split())
    return value if value and len(value) <= MAX_TEXT else None


# The model sometimes lists a group and says in its own reason that it should not be changed.
REFUSED = re.compile(
    r"not (?:reported|a duplicate|the same|duplicates?|related|certain|sure|changed?)"
    r"|different (?:song|songs|recording|recordings|artist|artists|track|tracks|title|titles)"
    r"|placeholder|no change|leave (?:it|as is|alone)|unclear|cannot (?:confirm|tell)",
    re.IGNORECASE,
)
VERSIONS = ("live", "remix", "acoustic", "cover", "demo", "remaster", "instrumental", "edit")
MAX_LENGTH_GAP = 5.0  # seconds


def _refused(reason: str | None) -> bool:
    return bool(reason and REFUSED.search(reason))


def _versions(t: Track) -> set[str]:
    text = f"{t.title or ''} {t.yt_title or ''}".lower()
    return {v for v in VERSIONS if re.search(rf"\b{v}", text)}


def same_recording(a: Track, b: Track) -> bool:
    """Only certain duplicates: same artist, same title, same version, same length."""
    if normalize(a.title or a.yt_title) != normalize(b.title or b.yt_title):
        return False
    if a.artist and b.artist and normalize(a.artist) != normalize(b.artist):
        return False
    if _versions(a) != _versions(b):
        return False
    if a.duration and b.duration:
        return abs(a.duration - b.duration) <= MAX_LENGTH_GAP
    return False  # without both lengths we can't be sure


KEEP_WORDS = ("cover", "live")


def harmful(t: Track, change: dict) -> bool:
    """A fix that undoes what we decided: covers stay under the performer, and a title keeps
    "cover" or "live"."""
    old_title = (t.title or t.yt_title or "").lower()
    new_title = change.get("title")
    if new_title and any(w in old_title and w not in new_title.lower() for w in KEEP_WORDS):
        return True
    new_artist = change.get("artist")
    if new_artist and t.artist and similarity(t.artist, new_artist) < 0.85:
        said = normalize(f"{t.yt_title or ''} {t.title or ''}")
        named = normalize(f"{said} {t.yt_channel or ''}")
        if normalize(new_artist) and normalize(new_artist) in named:
            return False  # the video or its channel names the new artist: fine (e.g. a cover)
        if normalize(t.artist) and normalize(t.artist) in said:
            return True  # the video names this performer: don't hand the song to someone else
        if "cover" in old_title and normalize(new_artist) in normalize(old_title.replace("(", " ")):
            return True  # "(Original Artist cover)": that is not who sings it
    return False


def _ask(engine: Engine, job: Job, prompt: str) -> dict:
    """One request, tried twice: a timed-out request is not silently skipped."""
    for attempt in (1, 2):
        try:
            return engine.ai.propose(prompt)
        except ai.AIError as e:
            if "API key" in str(e):
                raise
            if attempt == 2:
                job.say(f"  A request failed twice, so its songs were not checked: {e}")
                return {}
    return {}


def prune(engine: Engine) -> int:
    """Reject waiting proposals that fail the checks above (also ones stored by older versions)."""
    bad = []
    waiting = engine.state.ai_proposals(status="proposed")
    renamed = {n for p in waiting if p["kind"] == "artist" for n in p["payload"].get("from", [])}
    for p in waiting:
        if _refused(p.get("reason")):
            bad.append(p["id"])
        elif p["kind"] == "fix":
            data = p["payload"]
            if data.get("set", {}).get("artist") in renamed:
                bad.append(p["id"])  # contradicts an artist-name suggestion
                continue
            try:
                t = engine.state.get(data["video_id"])
            except KeyError:
                bad.append(p["id"])
                continue
            if harmful(t, data.get("set", {})):
                bad.append(p["id"])
        elif p["kind"] == "duplicate":
            data = p["payload"]
            try:
                keep = engine.state.get(data["keep"])
                drops = [engine.state.get(v) for v in data["drop"]]
            except KeyError:
                bad.append(p["id"])
                continue
            if not all(same_recording(keep, d) for d in drops):
                bad.append(p["id"])
    if bad:
        engine.state.set_ai_status(bad, "rejected", "Not certain enough, so Tidy dropped it")
    return len(bad)


def find(engine: Engine, job: Job) -> int:
    """Ask the model for proposals and store them. Returns how many new ones were stored."""
    if not engine.ai.configured:
        raise ai.AIError(
            "No Anthropic API key found. Put ANTHROPIC_API_KEY=... in a .env file next to "
            f"your .credentials (for example {ai.config_env()}), or paste it in Settings."
        )
    tracks = [
        t
        for t in engine.state.tracks(status="written")
        if t.output_path and Path(t.output_path).exists()
    ]
    new = 0

    # 1. artist spellings
    counts: dict[str, int] = {}
    for t in tracks:
        for name in {t.artist, t.album_artist}:
            if name and name != VARIOUS:
                counts[name] = counts.get(name, 0) + 1
    names = sorted(counts.items(), key=lambda kv: (normalize(kv[0]), kv[0]))
    # names that differ only in capitals need no model: keep the spelling with the most songs
    by_case: dict[str, list[str]] = {}
    for name, _ in names:
        by_case.setdefault(name.casefold(), []).append(name)
    for spellings in by_case.values():
        if len(spellings) > 1:
            keep = max(spellings, key=lambda n: (counts[n], n != n.upper()))
            new += engine.state.add_ai_proposal(
                "artist",
                {"to": keep, "from": sorted(set(spellings) - {keep})},
                "Same name, only the capitals differ",
            )
    chunks = [names[i : i + ai.ARTIST_BATCH] for i in range(0, len(names), ai.ARTIST_BATCH)]
    songs = [tracks[i : i + ai.BATCH] for i in range(0, len(tracks), ai.BATCH)]
    checks = [
        tracks[i : i + ai.CHECK_BATCH]
        for i in range(0, len(tracks), ai.CHECK_BATCH)
        if engine.settings.ai_before_review
    ]
    job.total, job.done, job.unit = len(chunks) + len(songs) + len(checks), 0, "requests"
    job.say(
        f"Checking {len(names)} artist names and {len(tracks)} songs with {engine.ai.model}, "
        f"in {job.total} requests."
    )
    for chunk in chunks:
        job.checkpoint()
        result = _ask(engine, job, ai.artist_prompt(chunk))
        known = {n for n, _ in chunk}
        for g in result.get("artist_groups") or []:
            keep = _clean(g.get("keep"))
            variants = sorted(
                {v for v in g.get("variants") or [] if isinstance(v, str) and v in known} - {keep}
            )
            reason = _clean(g.get("reason")) or "Same artist"
            if keep in known and variants and not _refused(reason):
                new += engine.state.add_ai_proposal(
                    "artist", {"to": keep, "from": variants}, reason
                )
        job.done += 1

    # 2. songs, sorted so look-alikes sit in the same request
    ordered = ai.sorted_by_name(tracks)
    for i in range(0, len(ordered), ai.BATCH):
        job.checkpoint()
        batch = ordered[i : i + ai.BATCH]
        rows = [(n, t, Path(t.output_path).name) for n, t in enumerate(batch, 1)]
        result = _ask(engine, job, ai.song_prompt(rows))
        by_n = dict(enumerate(batch, 1))
        for f in result.get("fixes") or []:
            t = by_n.get(f.get("n"))
            if not t:
                continue
            change = {}
            for field in ("artist", "title", "album"):
                value = _clean(f.get(field))
                if value and value != (getattr(t, field) or ""):
                    change[field] = value
            reason = _clean(f.get("reason")) or "Looks wrong"
            if change and not _refused(reason) and not harmful(t, change):
                payload = {
                    "video_id": t.video_id,
                    "label": _label(t),
                    "song": {"artist": t.artist, "title": t.title or t.yt_title, "album": t.album},
                    "was": {k: getattr(t, k) for k in change},
                    "set": change,
                }
                new += engine.state.add_ai_proposal("fix", payload, reason)
        for d in result.get("duplicates") or []:
            members = []
            for n in d.get("ns") or []:
                if by_n.get(n) and by_n[n] not in members:
                    members.append(by_n[n])
            keep = by_n.get(d.get("keep"))
            reason = _clean(d.get("reason")) or "Same recording"
            if len(members) >= 2 and keep in members and not _refused(reason):
                drop = [t for t in members if t is not keep and same_recording(keep, t)]
                if not drop:
                    continue
                payload = {
                    "keep": keep.video_id,
                    "keep_label": _label(keep),
                    "drop": [t.video_id for t in drop],
                    "drop_labels": [_label(t) for t in drop],
                }
                new += engine.state.add_ai_proposal("duplicate", payload, reason)
        job.done += 1
    # 3. every song checked against its video title: names, covers and genres
    new += _check(engine, job, ai.sorted_by_name(tracks))
    dropped = prune(engine)
    new = max(0, new - dropped)
    if dropped:
        job.say(f"  {dropped} suggestions were not certain enough and were dropped.")
    job.say(f"{new} new proposals. Nothing has changed yet: review them on this page.")
    return new


def _check(engine: Engine, job: Job, tracks: list[Track]) -> int:
    from .metadata.recs import GENRES

    if not engine.settings.ai_before_review:
        return 0
    new = 0
    artist_genres = engine.state.artist_genres()
    names = engine.artist_names()
    for i in range(0, len(tracks), ai.CHECK_BATCH):
        job.checkpoint()
        batch = tracks[i : i + ai.CHECK_BATCH]
        known = sorted({a for t in batch for a in engine._similar_artists(t, 3, names)})
        rows = list(enumerate(batch, 1))
        got = None
        for attempt in (1, 2):
            try:
                got = ai.check_songs(engine.ai, ai.check_prompt(rows, GENRES, known))
                break
            except ai.AIError as e:
                if attempt == 2:
                    job.say(f"  A check request failed twice, so its songs were not checked: {e}")
        if got is None:
            job.done += 1
            continue
        by_n = dict(rows)
        for s in got:
            t = by_n.get(s.get("n"))
            if not t or t.origin == "import" and not t.yt_title:
                continue
            change: dict[str, str] = {}
            artist, title = _clean(s.get("artist")), _clean(s.get("title"))
            if (
                s.get("sure")
                and artist
                and title
                and t.release_type != "mix"
                and engine._allowed(t, artist, title, known)
            ):
                if artist != (t.artist or ""):
                    change["artist"] = artist
                if title != (t.title or t.yt_title or ""):
                    change["title"] = title
            genre = s.get("genre")
            if (
                genre in GENRES
                and genre != "Other"
                and not t.genre
                and not artist_genres.get(normalize(t.artist))
            ):
                change["genre"] = genre
            reason = _clean(s.get("reason")) or "Checked against the video title"
            if change and not _refused(reason) and not harmful(t, change):
                payload = {
                    "video_id": t.video_id,
                    "label": _label(t),
                    "song": {"artist": t.artist, "title": t.title or t.yt_title, "album": t.album},
                    "was": {k: getattr(t, k) for k in change},
                    "set": change,
                }
                new += engine.state.add_ai_proposal("fix", payload, reason)
        job.done += 1
    return new


def apply(engine: Engine, ids: list[int], job: Job | None = None) -> dict[str, int]:
    """Apply approved proposals, then re-file the songs they touched."""
    done = {"applied": 0, "skipped": 0}
    engine.state.backup("before-tidy", min_age=60)
    touched: set[str] = set()
    st = engine.state
    wanted = {p["id"]: p for p in st.ai_proposals(status="proposed")}
    for pid in ids:
        p = wanted.get(pid)
        if not p:
            continue
        data = p["payload"]
        note = None
        if p["kind"] == "artist":
            n = 0
            for t in st.tracks(status="written"):
                fields = {}
                if t.artist in data["from"]:
                    fields["artist"] = data["to"]
                if t.album_artist in data["from"]:
                    fields["album_artist"] = data["to"]
                if fields:
                    engine.update(t.video_id, fields=fields)
                    touched.add(t.video_id)
                    n += 1
            note = f"{n} songs updated"
        elif p["kind"] == "fix":
            try:
                t = st.get(data["video_id"])
            except KeyError:
                t = None
            if not t or any((getattr(t, k) or "") != (v or "") for k, v in data["was"].items()):
                note = "The song changed since this was proposed, so it was left alone"
            elif harmful(t, data["set"]):
                note = "Left alone: it would hand a cover to the original artist or drop cover/live"
            else:
                engine.update(t.video_id, fields=data["set"])
                touched.add(t.video_id)
                note = "updated"
        elif p["kind"] == "duplicate":
            try:
                keep = st.get(data["keep"])
                sure = all(same_recording(keep, st.get(v)) for v in data["drop"])
            except KeyError:
                sure = False
            if not sure:
                st.set_ai_status([pid], "skipped", "Not certainly the same recording, so kept")
                done["skipped"] += 1
                continue
            # keep the copy a playlist holds: a sync would bring a removed one back
            members = [data["keep"], *data["drop"]]
            listed = [v for v in members if st.in_active_playlist(v)]
            keep_id = listed[0] if listed else data["keep"]
            removed = 0
            for vid in [v for v in members if v != keep_id]:
                try:
                    st.get(vid)
                except KeyError:
                    continue
                if st.in_active_playlist(vid):
                    continue  # a sync would just bring it back: leave it for you to decide
                engine.trash_song(vid, "tidy-duplicates")
                removed += 1
            note = (
                f"{removed} moved to the trash"
                if removed
                else "Every copy is in a YouTube playlist, so nothing was removed"
            )
            if not removed:
                st.set_ai_status([pid], "skipped", note)
                done["skipped"] += 1
                continue
        skipped = (note or "").startswith(("The song changed", "Left alone"))
        st.set_ai_status([pid], "skipped" if skipped else "applied", note)
        done["skipped" if skipped else "applied"] += 1
    if touched:
        engine.regroup(job, only=touched)
    return done

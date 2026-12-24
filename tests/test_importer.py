import subprocess
from pathlib import Path

from mutagen.id3 import ID3, TALB, TIT2, TPE1

from trackdigger import audio, importer


def _mp3(path: Path, seconds: float = 4.0, freq: int = 440, **tags) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
         f"sine=frequency={freq}:duration={seconds}", "-c:a", "libmp3lame", str(path)],
        check=True,
    )  # fmt: skip
    if tags:
        t = ID3()
        if "artist" in tags:
            t.add(TPE1(encoding=3, text=tags["artist"]))
        if "title" in tags:
            t.add(TIT2(encoding=3, text=tags["title"]))
        if "album" in tags:
            t.add(TALB(encoding=3, text=tags["album"]))
        t.save(path)
    return path


def _wma(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=330:duration=3",
         "-c:a", "wmav2", str(path)],
        check=True,
    )  # fmt: skip
    return path


def _old_folder(root: Path) -> Path:
    old = root / "old"
    _mp3(old / "a.mp3", artist="Pink Floyd", title="Time", album="The Dark Side of the Moon")
    # the same recording kept twice, in two places
    _mp3(old / "copies" / "a copy.mp3", artist="Pink Floyd", title="Time", album="Dark Side")
    # a live version of the same song is NOT a duplicate (different length too)
    _mp3(old / "b.mp3", seconds=9, artist="Pink Floyd", title="Time (Live)")
    _wma(old / "Radiohead" / "01 Creep.wma")
    _mp3(old / "Radiohead" / "02 Karma Police.mp3", freq=500)
    _mp3(old / "Radiohead" / "03 Airbag.mp3", freq=520)
    _mp3(old / "citypop" / "chill mix" / "Some Song.mp3", freq=600)
    _mp3(old / "citypop" / "chill mix" / "Other Song.mp3", freq=700)
    return old


def test_preview_never_touches_the_folder_and_keeps_live_versions(engine, tmp_path):
    old = _old_folder(tmp_path)
    before = sorted(p.name for p in old.rglob("*"))
    entries = engine.import_preview(old)
    assert sorted(p.name for p in old.rglob("*")) == before
    kinds = {e.path.name: e.kind for e in entries}
    assert list(kinds.values()).count("duplicate") == 1
    assert kinds["b.mp3"] == "artist"  # studio vs live: both kept


def test_import_copies_converts_and_reruns_cleanly(engine, tmp_path):
    old = _old_folder(tmp_path)
    engine.import_folder(old)
    lib = engine.library
    written = engine.state.tracks(status="written")
    assert all(t.origin == "import" for t in written)
    files = sorted(p.relative_to(lib).as_posix() for p in lib.rglob("*.mp3"))
    assert any(f.startswith("Pink Floyd/") and f.endswith("Time.mp3") for f in files)
    assert any(f.startswith("Radiohead/") and "Creep" in f for f in files)  # the WMA became MP3
    assert sum("Time" in f for f in files) == 2  # studio + live, the copy is skipped
    assert old.exists() and len(list(old.rglob("*.wma"))) == 1  # the originals stay put
    tags = ID3(next(lib.rglob("*Creep*.mp3")))
    assert str(tags["TPE1"]) == "Radiohead"
    mixed = [f for f in files if f.startswith("Mixes/")]
    assert len(mixed) == 2 and all("chill mix" in f for f in mixed)
    assert not tags.getall("WOAS")  # no YouTube link for imported songs

    count = len(files)
    engine.import_folder(old)  # a rerun changes nothing
    assert len(list(lib.rglob("*.mp3"))) == count


def test_unclear_songs_wait_in_review(engine, tmp_path):
    root = tmp_path / "old"
    _mp3(root / "mystery.mp3", freq=900)
    engine.import_folder(root)
    assert [t.status for t in engine.state.tracks()] == ["review"]


def test_mp3_is_copied_not_re_encoded(engine, tmp_path):
    root = tmp_path / "old"
    src = _mp3(root / "x.mp3", artist="Artist One", title="Song One")
    engine.import_folder(root)
    out = next(engine.library.rglob("Song One.mp3"))
    assert out.read_bytes()[10:] != b""  # tagged and present
    assert importer.content_id(src) == engine.state.tracks()[0].video_id


def test_preview_choices_keep_duplicates_and_name_mix_artists(engine, tmp_path):
    old = _old_folder(tmp_path)
    entries = engine.import_preview(old)
    dup = next(e for e in entries if e.kind == "duplicate")
    importer.apply_overrides(
        entries, keep={"/".join(dup.rel)}, artists={"citypop/chill mix": "Chill Artist"}
    )
    assert dup.kind == "artist"
    songs = [e for e in entries if e.folder == ("citypop", "chill mix")]
    assert songs and all(e.kind == "artist" and e.artist == "Chill Artist" for e in songs)

    engine.import_folder(
        old, keep={"/".join(dup.rel)}, artists={"citypop/chill mix": "Chill Artist"}
    )
    files = [p.relative_to(engine.library).as_posix() for p in engine.library.rglob("*.mp3")]
    assert any(f.startswith("Chill Artist/") for f in files)
    assert not any(f.startswith("Mixes/") for f in files)
    assert sum("Time" in f for f in files) == 3  # studio, live and the copy you chose to keep


def test_a_song_that_is_only_called_mp3_is_converted(engine, tmp_path):
    old = tmp_path / "old" / "Gretchen Parlato"
    old.mkdir(parents=True)
    codecs = {
        "Butterfly": ("aac", "ipod"),
        "Better Than": ("aac", "adts"),
        "Weak": ("pcm_s16le", "wav"),
        "Circling": ("libopus", "webm"),
    }
    for title, (codec, fmt) in codecs.items():
        subprocess.run(
            ["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "sine=duration=4",
             "-c:a", codec, "-f", fmt, str(old / f"Gretchen Parlato - {title}.mp3")],
            check=True,
        )  # fmt: skip
        assert not audio.is_mp3(old / f"Gretchen Parlato - {title}.mp3")
    real = _mp3(old / "Gretchen Parlato - Real.mp3", title="Real")
    assert audio.is_mp3(real)
    engine.import_folder(tmp_path / "old")
    written = engine.state.tracks(status="written")
    assert len(written) == 5
    for t in written:
        out = Path(t.output_path)
        assert audio.is_mp3(out)
        assert abs(audio.duration(out) - 4) < 0.2
        subprocess.run(
            ["ffmpeg", "-v", "error", "-xerror", "-i", str(out), "-f", "null", "-"], check=True
        )

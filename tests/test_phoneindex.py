import json

from trackdigger import phoneindex

URL = "https://yt.test/list=A"


def test_index_lists_written_songs_and_playlists_and_only_rewrites_on_change(engine, settings):
    settings.auto_approve = 0.0  # file everything straight away
    engine.add_playlist(URL)
    engine.run()
    written = engine.state.tracks(status="written")
    assert written

    keeper = phoneindex.Keeper(engine)
    assert keeper.check() is True
    path = engine.library / phoneindex.INDEX_NAME
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["format"] == 1
    ids = {s["id"] for s in data["songs"]}
    assert ids == {t.video_id for t in written}
    song = data["songs"][0]
    assert not song["path"].startswith("/") and (engine.library / song["path"]).exists()
    assert data["playlists"][0]["id"].startswith("yt:")
    assert set(data["playlists"][0]["songs"]) <= ids

    mtime = path.stat().st_mtime_ns
    assert keeper.check() is False  # nothing changed
    assert phoneindex.write(engine) is False  # same content, file untouched
    assert path.stat().st_mtime_ns == mtime

    t = written[0]
    t.genre = "Jazz"
    engine.state.save(t)
    assert keeper.check() is True
    data = json.loads(path.read_text(encoding="utf-8"))
    assert {s["id"]: s["genre"] for s in data["songs"]}[t.video_id] == "Jazz"

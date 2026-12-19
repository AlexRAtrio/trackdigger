from trackdigger.db import State


def entries(*ids):
    return [{"id": i, "title": f"Song {i}"} for i in ids]


def test_reruns_only_report_new_songs(tmp_path):
    state = State.for_library(tmp_path)
    pl = state.add_playlist("https://yt.test/list=A")

    new, removed = state.sync_items(pl.id, entries("a", "b"))
    assert new == ["a", "b"] and removed == []

    new, removed = state.sync_items(pl.id, entries("a", "b", "c"))
    assert new == ["c"] and removed == []

    new, removed = state.sync_items(pl.id, entries("a", "c"))
    assert new == [] and removed == ["b"]
    assert [t.video_id for t in state.removed_from_playlists()] == ["b"]

    # Re-adding a song to the playlist brings it back without downloading it again.
    new, removed = state.sync_items(pl.id, entries("a", "b", "c"))
    assert new == [] and state.removed_from_playlists() == []


def test_song_in_two_playlists_is_downloaded_once(tmp_path):
    state = State.for_library(tmp_path)
    a = state.add_playlist("https://yt.test/list=A")
    b = state.add_playlist("https://yt.test/list=B")
    assert state.sync_items(a.id, entries("x"))[0] == ["x"]
    assert state.sync_items(b.id, entries("x", "y"))[0] == ["y"]
    assert len(state.tracks(playlist_id=b.id)) == 2


def test_track_round_trip(tmp_path):
    state = State.for_library(tmp_path)
    pl = state.add_playlist("u")
    state.sync_items(pl.id, entries("a"))
    t = state.get("a")
    t.cuts = [[0, 1.5]]
    t.candidates = [{"source": "musicbrainz", "artist": "X", "title": "Y", "score": 0.5}]
    t.status = "review"
    state.save(t)
    again = state.get("a")
    assert again.cuts == [[0, 1.5]]
    assert again.candidates[0]["artist"] == "X"
    assert state.counts()["review"] == 1


def test_add_playlist_is_idempotent(tmp_path):
    state = State.for_library(tmp_path)
    assert state.add_playlist("u").id == state.add_playlist("u").id
    assert len(state.playlists()) == 1


def test_old_automatic_cuts_become_suggestions(tmp_path):
    import json
    import sqlite3

    state = State.for_library(tmp_path)
    pl = state.add_playlist("u")
    state.sync_items(pl.id, entries("a", "b"))
    state.conn.execute(
        "UPDATE tracks SET cuts = ?, status = 'written' WHERE video_id = 'a'",
        (json.dumps([[0, 2.0]]),),
    )
    state.conn.execute("PRAGMA user_version = 0")
    state.conn.commit()
    state.close()

    conn = sqlite3.connect(tmp_path / ".trackdigger" / "state.sqlite")
    conn.execute("ALTER TABLE tracks DROP COLUMN suggestions")
    conn.commit()
    conn.close()

    state = State.for_library(tmp_path)
    a = state.get("a")
    # The cut is gone, and the song is re-named, re-checked for trims and re-written uncut on
    # the next sync.
    assert a.cuts == [] and a.suggestions == []
    assert a.status == "downloaded"
    assert state.get("b").suggestions == []


def test_upgrade_renames_songs_from_their_videos_but_keeps_hand_typed_names(tmp_path):
    import sqlite3

    state = State.for_library(tmp_path)
    pl = state.add_playlist("u")
    state.sync_items(pl.id, entries("a", "b", "c"))
    sql = "UPDATE tracks SET status = 'written', artist = ?, title = ?, match_source = ? "
    state.conn.execute(sql + "WHERE video_id = 'a'", ("Italian Hitmakers", "Karaoke", "itunes"))
    state.conn.execute(sql + "WHERE video_id = 'b'", ("My Artist", "My Title", "manual"))
    state.conn.execute(sql + "WHERE video_id = 'c'", (None, "Song c", "manual"))
    state.conn.execute("PRAGMA user_version = 1")
    state.conn.commit()
    state.close()
    conn = sqlite3.connect(tmp_path / ".trackdigger" / "state.sqlite")
    conn.execute("ALTER TABLE tracks DROP COLUMN edited")
    conn.commit()
    conn.close()

    state = State.for_library(tmp_path)
    assert state.get("a").status == "downloaded"  # matched by a search result: re-name it
    b = state.get("b")
    assert b.status == "written" and b.edited  # typed by hand: keep it
    assert state.get("c").status == "downloaded"  # saved unchanged from the video title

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

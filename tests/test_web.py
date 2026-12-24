import json
import warnings

import pytest

with warnings.catch_warnings():
    warnings.simplefilter("ignore")
    from fastapi.testclient import TestClient

from trackdigger.web.app import create_app

URL = "https://yt.test/list=A"


@pytest.fixture
def client(settings, engine, monkeypatch):
    monkeypatch.setattr("trackdigger.web.app.save_settings", lambda s: None)
    return TestClient(create_app(settings, engine=engine))


def test_pages_render(client):
    for path in ("/", "/review", "/library", "/settings", "/job", "/import"):
        assert client.get(path).status_code == 200


def test_add_playlist_and_sync_flow(client, engine, settings):
    settings.auto_approve = 1.01
    r = client.post("/playlists", data={"url": URL})
    assert r.status_code == 200 and URL in r.text
    engine.run()

    review = client.get("/review").text
    assert "Plastic Love" in review and "vid00000001" in review

    page = client.get("/track/vid00000001").text
    assert "wavesurfer" in page and "/audio/vid00000001" in page
    assert client.get("/audio/vid00000001").status_code == 200

    r = client.post(
        "/track/vid00000001",
        data={
            "action": "approve",
            "artist": "Mariya Takeuchi",
            "title": "Plastic Love",
            "album": "Variety",
            "year": "1984",
            "track_no": "1",
            "album_artist": "",
            "cover_url": "",
            "cuts": json.dumps([[0, 1]]),
        },
    )
    assert r.status_code == 200
    t = engine.state.get("vid00000001")
    assert t.status == "written" and t.cuts == [[0, 1]]
    assert "Plastic Love" in client.get("/library").text


def test_skip(client, engine, settings):
    settings.auto_approve = 1.01
    client.post("/playlists", data={"url": URL})
    engine.run()
    client.post("/track/vid00000002", data={"action": "skip", "cuts": "[]"})
    assert engine.state.get("vid00000002").status == "skipped"


def test_unknown_track_is_404(client):
    assert client.get("/track/nope").status_code == 404


def test_clear_failed_forget_and_suggestions(client, engine, backend):
    client.post("/playlists", data={"url": URL})
    engine.run()
    t = engine.state.get("vid00000001")
    assert t.suggestions
    assert "Suggested trims" in client.get("/review").text

    client.post("/track/vid00000001/suggestions/apply")
    assert engine.state.get("vid00000001").cuts

    t2 = engine.state.get("vid00000002")
    t2.status, t2.error = "failed", "\x1b[0;31mERROR:\x1b[0m [youtube] boom"
    engine.state.save(t2)
    home = client.get("/").text
    assert "[youtube] boom" in home and "[0;31m" not in home
    client.post("/failed/clear")
    assert engine.state.get("vid00000002").status == "skipped"

    client.post("/track/vid00000002/forget", data={"back": "/library"})
    assert engine.state.counts()["skipped"] == 0


def test_finished_run_reloads_the_page_so_counts_are_fresh(client, engine):
    engine.run()
    assert client.get("/job?poll=1").headers.get("HX-Refresh") == "true"
    assert "HX-Refresh" not in client.get("/job").headers


def test_library_browse_play_and_cover(client, engine, settings):
    settings.auto_approve = 0.5
    engine.add_playlist(URL)
    engine.run()
    page = client.get("/library").text
    assert 'id="lib-search"' in page and 'data-sort="title"' in page and "album-card" in page
    t = engine.state.tracks(status="written")[0]
    r = client.get(f"/library/file/{t.video_id}")
    assert r.status_code == 200 and r.headers["content-type"] == "audio/mpeg"
    assert client.get(f"/library/cover/{t.video_id}").headers["content-type"].startswith("image/")
    assert client.get("/library/file/nope").status_code == 404


def test_import_preview_page(client, tmp_path):
    from tests.test_importer import _mp3

    _mp3(tmp_path / "old" / "a.mp3", artist="Pink Floyd", title="Time")
    r = client.post("/import/preview", data={"folder": str(tmp_path / "old")})
    assert r.status_code == 200 and "1 files found" in r.text and "Pink Floyd" in r.text
    assert "Not a folder" in client.post("/import/preview", data={"folder": "/nope"}).text


def test_import_run_takes_your_choices(client, engine, tmp_path):
    import time

    from tests.test_importer import _mp3

    old = tmp_path / "old"
    _mp3(old / "citypop" / "chill mix" / "Some Song.mp3", freq=600)
    _mp3(old / "citypop" / "chill mix" / "Other Song.mp3", freq=700)
    page = client.post("/import/preview", data={"folder": str(old)}).text
    assert "own artist" in page and "citypop/chill mix" in page
    client.post(
        "/import/run",
        data={"folder": str(old), "own": "0", "folder_0": "citypop/chill mix", "name_0": "Nobuo"},
    )
    for _ in range(100):
        if not engine.job.running:
            break
        time.sleep(0.1)
    assert any(
        p.parts[0] == "Nobuo"
        for p in (q.relative_to(engine.library) for q in engine.library.rglob("*.mp3"))
    )


def test_library_rows_have_an_edit_link_and_a_filed_song_can_go_to_review(client, engine, backend):
    engine.add_playlist(URL)
    engine.run()
    vid = engine.state.tracks(status="written")[0].video_id
    assert (
        f'href="/track/{vid}"' in client.get("/library").text
        and ">Edit<" in client.get("/library").text
    )
    page = client.get(f"/track/{vid}").text
    assert "← Library" in page and "Send to review" in page
    r = client.post(
        f"/track/{vid}", data={"action": "review", "cuts": "[]"}, follow_redirects=False
    )
    assert r.status_code == 303 and engine.state.get(vid).status == "review"


def test_genre_per_song_filter_and_various_artists_albums(client, engine, backend):
    engine.add_playlist(URL)
    engine.run()
    t = engine.state.tracks(status="written")[0]
    # A genre chosen for one song wins over the artist's genre, and shows in the filter.
    client.post(
        f"/track/{t.video_id}",
        data={"action": "save", "genre": "Ambient", "cuts": "[]"},
        follow_redirects=False,
    )
    assert engine.state.get(t.video_id).genre == "Ambient"
    page = client.get("/library").text
    assert 'id="lib-genre"' in page and "Ambient (1)" in page
    assert 'data-genre="Ambient"' in page
    # A genre outside the list is ignored.
    client.post(
        f"/track/{t.video_id}",
        data={"action": "save", "genre": "Nonsense", "cuts": "[]"},
        follow_redirects=False,
    )
    assert engine.state.get(t.video_id).genre is None
    # Mixes show as albums under "Various Artists" in the sidebar.
    tt = engine.state.get(t.video_id)
    tt.album_artist, tt.album, tt.release_type = "Various Artists", "Jazz Mix", "mix"
    engine.state.save(tt)
    page = client.get("/library").text
    assert 'class="sub" data-artist="_Various Artists" data-album="Jazz Mix"' in page


def test_recommendations_page_reloads_itself_while_signing_in(client, engine):
    engine.auth.logging_in = True
    assert "location.reload()" in client.get("/recommendations").text
    engine.auth.logging_in = False
    assert "location.reload()" not in client.get("/recommendations").text


def test_recommendations_are_hidden_until_switched_on(settings, engine):
    settings.show_recommendations = False
    client = TestClient(create_app(settings, engine=engine))
    assert "/recommendations" not in client.get("/library").text
    r = client.get("/recommendations", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/"
    settings.show_recommendations = True
    assert 'href="/recommendations"' in client.get("/library").text


def test_open_pages_reload_on_a_new_version_and_show_it(client):
    from trackdigger import __version__

    assert client.get("/alive").json()["version"] == __version__
    page = client.get("/library").text
    assert f"v{__version__}" in page and "j.version !== mine" in page

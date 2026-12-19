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
    for path in ("/", "/review", "/library", "/settings", "/job"):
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

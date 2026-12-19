import json
import sys
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from trackdigger import recommend
from trackdigger.db import Track
from trackdigger.metadata import recs as sources
from trackdigger.pipeline import Job
from trackdigger.recommend import key_of, pick_video
from trackdigger.web.app import create_app
from trackdigger.ytapi import YouTubeAPI
from trackdigger.ytauth import AuthError, YouTubeAuth

URL = "https://yt.test/list=A"


def video(id_, title, channel="Some Channel", duration=200):
    return {"id": id_, "title": title, "channel": channel, "duration": duration}


# --- picking the right video -----------------------------------------------------------------


def test_pick_video_takes_the_real_song_not_a_cover_or_karaoke():
    results = [
        video("karaoke", "Calcutta - Pesto (Karaoke Version)"),
        video("cover", "Pesto - Calcutta (cover by Someone)"),
        video("live", "Calcutta - Pesto (Live)"),
        video("other", "Another Artist - Pesto"),
        video("real", "Calcutta - Pesto (Official Video)", channel="Bomba Dischi", duration=201),
    ]
    assert pick_video(results, "Calcutta", "Pesto", 200)["id"] == "real"


def test_pick_video_rejects_wrong_length_and_prefers_topic_uploads():
    results = [
        video("long", "Calcutta - Pesto", duration=900),
        video("fan", "Calcutta - Pesto", channel="Random Fan", duration=200),
        video("topic", "Pesto", channel="Calcutta - Topic", duration=200),
    ]
    assert pick_video(results, "Calcutta", "Pesto", 200)["id"] == "topic"
    assert pick_video(results[:1], "Calcutta", "Pesto", 200) is None
    assert pick_video([], "Calcutta", "Pesto") is None


# --- the free sources ------------------------------------------------------------------------


def _http(handler, tmp_path):
    from trackdigger.metadata.http import Http

    client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)
    return Http(cache_dir=tmp_path / "c", client=client)


def test_album_tracks_picks_the_original_official_album(tmp_path):
    def handler(request):
        if request.url.path.endswith("/release"):
            return httpx.Response(
                200,
                json={
                    "releases": [
                        {"id": "deluxe", "title": "Mainstream", "date": "2020-01-01",
                         "release-group": {"id": "rg", "primary-type": "Album"}},
                        {"id": "orig", "title": "Mainstream", "date": "2015-05-05",
                         "release-group": {"id": "rg", "primary-type": "Album"}},
                        {"id": "comp", "title": "Mainstream", "date": "2010-01-01",
                         "release-group": {"id": "x", "primary-type": "Album",
                                           "secondary-types": ["Compilation"]}},
                    ]
                },
            )  # fmt: skip
        assert request.url.path.endswith("/release/orig")
        return httpx.Response(
            200,
            json={"media": [{"tracks": [
                {"title": "Gaetano", "position": 1, "length": 200000},
                {"title": "Milano", "position": 2, "length": None},
            ]}]},
        )  # fmt: skip

    info = sources.album_tracks(_http(handler, tmp_path), "Calcutta", "Mainstream")
    assert info["year"] == 2015 and [t["title"] for t in info["tracks"]] == ["Gaetano", "Milano"]
    assert info["tracks"][0]["seconds"] == 200


def test_artist_top_tracks_needs_the_right_artist(tmp_path):
    def handler(request):
        if request.url.path.endswith("/search/artist"):
            return httpx.Response(200, json={"data": [{"id": 1, "name": "Calcutta Kiss"},
                                                      {"id": 2, "name": "Calcutta"}]})  # fmt: skip
        assert request.url.path.endswith("/artist/2/top")
        return httpx.Response(200, json={"data": [
            {"title": "Pesto", "title_short": "Pesto", "duration": 200,
             "album": {"title": "Evergreen"}}
        ]})  # fmt: skip

    top = sources.artist_top_tracks(_http(handler, tmp_path), "Calcutta")
    assert top[0]["title"] == "Pesto" and top[0]["album"] == "Evergreen"


def test_related_artist_songs_come_from_deezer_without_a_key(tmp_path):
    def handler(request):
        path = request.url.path
        if path.endswith("/search/artist"):
            return httpx.Response(200, json={"data": [{"id": 1, "name": "Calcutta"}]})
        if path.endswith("/artist/1/related"):
            return httpx.Response(200, json={"data": [{"id": 7, "name": "Coez"},
                                                      {"id": 8, "name": "Gazzelle"}]})  # fmt: skip
        who = {"/artist/7/top": "Coez Song", "/artist/8/top": "Gaz Song"}
        name = next(v for k, v in who.items() if path.endswith(k))
        return httpx.Response(200, json={"data": [{"title": name, "title_short": name}]})

    songs = sources.related_artist_songs(_http(handler, tmp_path), "Calcutta", per_artist=1)
    assert [(s["artist"], s["title"]) for s in songs] == [
        ("Coez", "Coez Song"), ("Gazzelle", "Gaz Song")]  # fmt: skip
    assert songs[0]["match"] > songs[1]["match"]


def test_similar_tracks_parses_lastfm(tmp_path):
    def handler(request):
        assert request.url.params["method"] == "track.getSimilar"
        return httpx.Response(200, json={"similartracks": {"track": [
            {"name": "Song", "match": "0.8", "artist": {"name": "Band"}}]}})  # fmt: skip

    assert sources.similar_tracks(_http(handler, tmp_path), "k", "A", "B") == [
        {"artist": "Band", "title": "Song", "match": 0.8}
    ]


# --- the recommender -------------------------------------------------------------------------


def _library(engine, backend):
    """Two written Calcutta songs from album Mainstream, in one playlist."""
    backend.playlists[URL] = [
        {"id": "own00000001", "title": "Calcutta - Gaetano", "duration": 200},
        {"id": "own00000002", "title": "Calcutta - Milano", "duration": 200},
    ]
    pid = engine.add_playlist(URL)
    engine.state.mark_run(pid, "ita")
    engine.state.sync_items(pid, backend.playlists[URL])
    for vid, title, no in (("own00000001", "Gaetano", 1), ("own00000002", "Milano", 2)):
        t = engine.state.get(vid)
        t.artist, t.title, t.album, t.track_no, t.status = (
            "Calcutta",
            title,
            "Mainstream",
            no,
            "written",
        )
        engine.state.save(t)
    return pid


@pytest.fixture
def fake_sources(monkeypatch):
    monkeypatch.setattr(
        sources,
        "album_tracks",
        lambda http, artist, album: {
            "title": album,
            "year": 2015,
            "tracks": [
                {"title": "Gaetano", "no": 1, "seconds": 200},
                {"title": "Milano", "no": 2, "seconds": 200},
                {"title": "Limonata", "no": 3, "seconds": 190},
                {"title": "Le Barche", "no": 4, "seconds": 210},
            ],
        },
    )
    monkeypatch.setattr(
        sources,
        "artist_top_tracks",
        lambda http, artist, limit=10: [
            {"title": "Gaetano", "album": "Mainstream", "seconds": 200},  # already owned
            {"title": "Pesto", "album": "Evergreen", "seconds": 200},
        ],
    )
    monkeypatch.setattr(
        sources,
        "related_artist_songs",
        lambda http, artist, artists=3, per_artist=2: [
            {"artist": "Coez", "title": "La musica non c'è", "match": 0.9},
            {"artist": "Calcutta", "title": "Gaetano", "match": 0.95},  # owned
            {"artist": "Nobody", "title": "Weak", "match": 0.05},
        ],
    )


def test_find_proposes_only_missing_songs_and_never_downloads(engine, backend, fake_sources):
    _library(engine, backend)
    engine.recs.find(Job())
    got = {(r["kind"], r["title"]) for r in engine.state.recommendations()}
    assert got == {
        ("album", "Limonata"),
        ("album", "Le Barche"),
        ("artist", "Pesto"),
        ("similar", "La musica non c'è"),  # waits: YouTube isn't connected
    }
    assert backend.downloads == [] and backend.searches == []  # nothing fetched, nothing searched
    assert engine.state.tracks(status="new") == []


def test_a_suggestion_is_never_made_twice(engine, backend, fake_sources):
    _library(engine, backend)
    engine.recs.find(Job())
    first = engine.state.recommendations(kind="album")
    engine.state.set_recommendations([first[0]["id"]], "rejected")
    engine.recs.find(Job())
    assert len(engine.state.recommendations()) == 4
    assert [r["status"] for r in engine.state.recommendations() if r["id"] == first[0]["id"]] == [
        "rejected"
    ]


def test_only_approved_songs_download_and_are_marked_as_recommendations(
    engine, backend, fake_sources
):
    _library(engine, backend)
    engine.recs.find(Job())
    limonata = next(r for r in engine.state.recommendations() if r["title"] == "Limonata")
    backend.search_results["Calcutta Limonata"] = [
        video("karaoke0001", "Calcutta - Limonata (Karaoke)", duration=190),
        video("recvideo001", "Calcutta - Limonata (Official Video)", "Bomba Dischi", 191),
    ]
    engine.state.set_recommendations([limonata["id"]], "approved")
    engine.run()
    assert "recvideo001" in backend.downloads
    assert set(backend.downloads) - {"own00000001", "own00000002"} == {"recvideo001"}
    t = engine.state.get("recvideo001")
    assert t.origin == "recommendation" and (t.artist, t.title) == ("Calcutta", "Limonata")
    assert t.status == "written"
    assert engine.state.get_recommendation(limonata["id"])["status"] == "downloaded"
    # Playlist songs are untouched, the other suggestions are still only suggestions.
    assert {r["status"] for r in engine.state.recommendations() if r["id"] != limonata["id"]} == {
        "proposed"
    }
    assert engine.state.orphans() == []  # a recommendation is not an "orphan"


def test_a_song_not_found_on_youtube_is_reported_not_guessed(engine, backend, fake_sources):
    _library(engine, backend)
    engine.recs.find(Job())
    rec = engine.state.recommendations(kind="artist")[0]
    backend.search_results["Calcutta Pesto"] = [video("wrong000001", "Someone Else - Pesto")]
    engine.state.set_recommendations([rec["id"]], "approved")
    engine.run()
    assert engine.state.get_recommendation(rec["id"])["status"] == "not_found"
    assert not any(t.origin == "recommendation" for t in engine.state.tracks())


# --- the YouTube trial playlist --------------------------------------------------------------


class FakeYouTube:
    def __init__(self):
        self.playlists = []
        self.added = []
        self.created = []

    def __call__(self, request):
        assert request.headers["authorization"] == "Bearer access"
        path = request.url.path
        if path.endswith("/playlists") and request.method == "GET":
            return httpx.Response(200, json={"items": self.playlists})
        if path.endswith("/playlists") and request.method == "POST":
            body = json.loads(request.content)
            self.created.append(body)
            self.playlists.append({"id": "PLTRIAL", "snippet": body["snippet"]})
            return httpx.Response(200, json={"id": "PLTRIAL"})
        if path.endswith("/playlistItems"):
            self.added.append(json.loads(request.content)["snippet"])
            return httpx.Response(200, json={})
        return httpx.Response(404)


def _connect(engine, tmp_path, yt, transport=None):
    path = tmp_path / "token.json"
    path.write_text(json.dumps({"refresh_token": "r", "access_token": "access",
                                "expires_at": time.time() + 3600}))  # fmt: skip
    engine.settings.google_client_id, engine.settings.google_client_secret = "id", "secret"
    engine.auth = YouTubeAuth(engine.settings, token_path=path, transport=transport)
    engine.recs.api = YouTubeAPI(engine.auth, transport=httpx.MockTransport(yt))


def test_similar_songs_go_to_the_recommendations_playlist_and_are_tracked(
    engine, backend, fake_sources, tmp_path
):
    _library(engine, backend)
    yt = FakeYouTube()
    _connect(engine, tmp_path, yt)
    backend.search_results["Coez La musica non c'è"] = [
        video("coez0000001", "Coez - La musica non c'è (Official Video)", "Coez", 200)
    ]
    engine.recs.find(Job())
    assert yt.created[0]["snippet"]["title"] == "ita_recommendations"
    assert yt.created[0]["status"]["privacyStatus"] == "private"
    assert [a["resourceId"]["videoId"] for a in yt.added] == ["coez0000001"]
    [rec] = engine.state.recommendations(kind="similar")
    assert rec["status"] == "in_trial" and backend.downloads == []
    assert (rec["artist"], rec["title"]) == ("Coez", "La musica non c'è")
    assert engine.state.get_playlist(rec["playlist_id"]).rec_playlist_id == "PLTRIAL"

    engine.recs.find(Job())  # again: nothing is added twice
    assert len(yt.added) == 1

    # You move it into the real playlist: the next Sync downloads it like any playlist song
    # and the suggestion is marked as accepted.
    backend.playlists[URL].append({"id": "coez0000001", "title": "Coez - La musica non c'è",
                                   "duration": 200})  # fmt: skip
    engine.run()
    assert engine.state.get_recommendation(rec["id"])["status"] == "accepted"
    assert engine.state.get("coez0000001").origin == "playlist"


def test_similar_songs_wait_when_youtube_is_not_connected(engine, backend, fake_sources):
    _library(engine, backend)
    engine.recs.find(Job())
    [rec] = engine.state.recommendations(kind="similar")
    assert rec["status"] == "proposed" and rec["reason"] == "By an artist similar to Calcutta"
    assert backend.searches == []


# --- signing in ------------------------------------------------------------------------------


def _token_endpoint(calls, fail=False):
    def handler(request):
        form = dict(x.split("=", 1) for x in request.content.decode().split("&"))
        calls.append(form)
        if fail:
            return httpx.Response(400, json={"error": "invalid_grant"})
        if form["grant_type"] == "refresh_token":
            return httpx.Response(200, json={"access_token": "new", "expires_in": 3600})
        return httpx.Response(200, json={
            "access_token": "acc", "refresh_token": "ref", "expires_in": 3600,
            "scope": "https://www.googleapis.com/auth/youtube"})  # fmt: skip

    return httpx.MockTransport(handler)


def test_login_uses_pkce_and_stores_the_tokens(settings, tmp_path):
    from urllib.parse import parse_qs, urlparse

    settings.google_client_id, settings.google_client_secret = "id", "secret"
    calls = []
    auth = YouTubeAuth(settings, tmp_path / "t.json", _token_endpoint(calls))
    url = auth.start_login("http://127.0.0.1:8765/recommendations")
    q = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
    assert q["code_challenge_method"] == "S256" and q["scope"].endswith("/auth/youtube")
    assert q["redirect_uri"].startswith("http://127.0.0.1:")
    httpx.get(q["redirect_uri"], params={"code": "abc", "state": q["state"]})
    for _ in range(50):
        if not auth.logging_in:
            break
        time.sleep(0.1)
    assert auth.connected and not auth.login_error
    assert calls[0]["code"] == "abc" and calls[0]["code_verifier"]
    if sys.platform != "win32":  # Windows has no Unix file modes
        assert oct((tmp_path / "t.json").stat().st_mode & 0o777) == "0o600"


def test_login_refuses_a_wrong_state(settings, tmp_path):
    from urllib.parse import parse_qs, urlparse

    settings.google_client_id, settings.google_client_secret = "id", "secret"
    auth = YouTubeAuth(settings, tmp_path / "t.json", _token_endpoint([]))
    q = parse_qs(urlparse(auth.start_login("http://x")).query)
    httpx.get(q["redirect_uri"][0], params={"code": "abc", "state": "forged"})
    for _ in range(50):
        if not auth.logging_in:
            break
        time.sleep(0.1)
    assert not auth.connected and "state" in auth.login_error


def test_expired_sign_in_asks_to_reconnect(settings, tmp_path):
    settings.google_client_id, settings.google_client_secret = "id", "secret"
    path = tmp_path / "t.json"
    path.write_text(json.dumps({"refresh_token": "r", "access_token": "x", "expires_at": 0}))
    auth = YouTubeAuth(settings, path, _token_endpoint([], fail=True))
    with pytest.raises(AuthError, match="Connect YouTube again"):
        auth.access_token()
    assert not auth.connected


# --- the page --------------------------------------------------------------------------------


def test_recommendations_page_and_actions(engine, backend, fake_sources, settings):
    _library(engine, backend)
    engine.recs.find(Job())
    client = TestClient(create_app(settings, engine=engine))
    page = client.get("/recommendations").text
    assert "Limonata" in page and "Pesto" in page and "Not interested" in page
    ids = [r["id"] for r in engine.state.recommendations(kind="album")]
    r = client.post("/recommendations/act", data={"action": "approve", "ids": ids},
                    follow_redirects=False)  # fmt: skip
    assert r.status_code == 303
    assert {x["status"] for x in engine.state.recommendations(kind="album")} == {"approved"}
    assert "Approved, downloading on the next Sync" in client.get("/recommendations").text
    r = client.post("/recommendations/connect", follow_redirects=False)
    assert "error=" in r.headers["location"]  # no client ID yet
    assert client.post("/recommendations/act", data={"action": "nope"}).status_code == 400


def test_key_normalisation():
    assert key_of("Calcutta", "Gaetano (Live)") == key_of("calcutta", "Gaetano")
    assert recommend.MIN_OWNED_FOR_ALBUM == 2
    assert Track(video_id="x", yt_title="t").origin == "playlist"


def test_google_credentials_are_read_from_the_downloaded_json(settings, tmp_path):
    from trackdigger.ytauth import client_credentials

    f = tmp_path / ".credentials"
    f.write_text(json.dumps({"installed": {"client_id": "cid", "client_secret": "sec",
                                           "redirect_uris": ["http://localhost"]}}))  # fmt: skip
    assert client_credentials(settings, [tmp_path / "nope", f]) == ("cid", "sec", str(f))
    assert client_credentials(settings, [tmp_path / "nope"]) == ("", "", "")
    assert YouTubeAuth(settings, tmp_path / "t.json").configured is (
        client_credentials(settings)[0] != ""
    )


def test_genres_are_scanned_and_recommendations_can_be_asked_for_one_genre(
    engine, backend, fake_sources, monkeypatch
):
    _library(engine, backend)
    monkeypatch.setattr(
        sources, "artist_genres", lambda http, artist: ["japanese city pop", "seen live"]
    )
    engine.scan_genres(Job())
    assert engine.state.artist_genres() == {"calcutta": "City Pop"}
    assert engine.recs.genre_summary() == [{"genre": "City Pop", "artists": 1, "songs": 2}]

    engine.recommend(Job(), genre="Rock")  # nobody here plays rock
    assert engine.state.recommendations() == []
    engine.recommend(Job(), genre="City Pop")
    assert {r["title"] for r in engine.state.recommendations()} >= {"Limonata", "Pesto"}


def test_scanning_genres_tags_the_library_files(
    engine, backend, fake_sources, tmp_path, monkeypatch
):
    from mutagen.id3 import ID3

    from trackdigger import library

    _library(engine, backend)
    f = tmp_path / "song.mp3"
    f.write_bytes(b"")
    library.write_tags(f, artist="Calcutta", title="Gaetano", album="Mainstream",
                       album_artist=None, year=2015, track_no=1, cover_jpeg=None,
                       video_id="own00000001")  # fmt: skip
    t = engine.state.get("own00000001")
    t.output_path = str(f)
    engine.state.save(t)
    monkeypatch.setattr(sources, "artist_genres", lambda http, artist: ["indie pop"])
    engine.scan_genres(Job())
    assert [str(g) for g in ID3(f).getall("TCON")] == ["Indie & Alternative"]
    assert library.set_genre(f, "Indie & Alternative") is False  # already there


def test_broad_genre_maps_tags_and_drops_non_genres():
    assert sources.broad_genre("Japanese City Pop") == "City Pop"
    assert sources.broad_genre("seen live") is None
    assert sources.broad_genre("shoegaze") == "Indie & Alternative"
    assert len(sources.GENRES) <= 20
    assert sources.genre_of_tags(["seen live", "italian", "obscure thing"]) == "Other"
    assert sources.genre_of_tags(["seen live", "indie pop"]) == "Indie & Alternative"


def test_artist_genres_reads_musicbrainz_tags(tmp_path):
    def handler(request):
        return httpx.Response(
            200,
            json={
                "artists": [
                    {
                        "name": "Calcutta",
                        "tags": [
                            {"name": "indie pop", "count": 3},
                            {"name": "italian", "count": 1},
                        ],
                    }
                ]
            },
        )

    assert sources.artist_genres(_http(handler, tmp_path), "Calcutta")[0] == "indie pop"


def test_page_shows_genre_buttons_and_headings(
    engine, backend, fake_sources, settings, monkeypatch
):
    _library(engine, backend)
    monkeypatch.setattr(sources, "artist_genres", lambda http, artist: ["city pop"])
    engine.scan_genres(Job())
    engine.recommend(Job(), genre="City Pop")
    client = TestClient(create_app(settings, engine=engine))
    page = client.get("/recommendations").text
    assert "City Pop" in page and "1 artists, 2 songs" in page and "Limonata" in page


def test_login_url_carries_the_client_id_from_the_credentials_file(settings, tmp_path, monkeypatch):
    from urllib.parse import parse_qs, urlparse

    cred = tmp_path / ".credentials"
    cred.write_text('{"installed": {"client_id": "file-id", "client_secret": "file-secret"}}')
    monkeypatch.setenv("TRACKDIGGER_CREDENTIALS", str(cred))
    assert settings.google_client_id == ""
    auth = YouTubeAuth(settings, tmp_path / "t.json", _token_endpoint([]))
    q = parse_qs(urlparse(auth.start_login("http://x")).query)
    assert q["client_id"] == ["file-id"]

import json
from pathlib import Path

import httpx
import pytest

from trackdigger import ai, tidy
from trackdigger.pipeline import Job

URL = "https://yt.test/list=A"


def fake_client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def reply(payload):
    return httpx.Response(
        200, json={"content": [{"type": "tool_use", "name": "propose", "input": payload}]}
    )


@pytest.fixture
def filed(engine, settings):
    settings.auto_approve = 0.5
    engine.add_playlist(URL)
    engine.run()
    return engine.state.tracks(status="written")


def test_find_key_reads_env_file_and_environment(tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    env = tmp_path / ".env"
    env.write_text("OTHER=1\nexport ANTHROPIC_API_KEY='sk-test'\n")
    assert ai.find_key([env]) == ("sk-test", str(env))
    assert ai.find_key([tmp_path / "missing"]) == ("", "")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-env")
    assert ai.find_key([env]) == ("sk-env", "environment")


def test_no_key_means_a_clear_error(engine, monkeypatch, tmp_path):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr(ai, "env_paths", lambda: [tmp_path / ".env"])
    job = engine.ai_tidy(Job())
    assert any("No Anthropic API key" in line for line in job.lines)


def test_proposals_are_stored_but_change_nothing_until_applied(engine, filed):
    a = filed[0]
    before = [Path(t.output_path) for t in filed]
    seen = []

    def handler(request):
        body = json.loads(request.content)
        seen.append(body["messages"][0]["content"])
        assert request.headers["x-api-key"] == "sk-test" and body["model"] == ai.MODEL
        if "artist names" in body["messages"][0]["content"]:
            return reply(
                {
                    "artist_groups": [
                        {"keep": a.artist, "variants": [a.artist, "Not In Library"], "reason": "x"},
                        {
                            "keep": "Unknown Name",
                            "variants": [a.artist],
                            "reason": "bad: keep unknown",
                        },
                    ]
                }
            )
        return reply(
            {
                "fixes": [{"n": 1, "title": "Fixed Title", "reason": "typo"}],
                "duplicates": [{"ns": [1, 2], "keep": 1, "reason": "same"}],
            }
        )

    engine.ai = ai.AIClient(key="sk-test", client=fake_client(handler))
    job = engine.ai_tidy(Job())
    assert job.total == 3 and job.unit == "requests" and len(seen) == 3
    kinds = sorted(p["kind"] for p in engine.state.ai_proposals())
    # the artist group had no real variant besides "keep", and songs 1 and 2 are different songs
    assert kinds == ["fix"]
    assert all(p.exists() for p in before)
    # running again never stores the same proposal twice
    engine.ai_tidy(Job())
    assert len(engine.state.ai_proposals()) == 1


def test_only_certain_duplicates_and_no_self_refused_suggestions(engine, filed):
    from dataclasses import replace

    a = filed[0]
    twin = replace(a, video_id="twin", duration=(a.duration or 200) + 2)
    a = replace(a, duration=a.duration or 200)
    assert tidy.same_recording(a, twin)
    assert not tidy.same_recording(a, replace(twin, duration=a.duration + 40))
    assert not tidy.same_recording(a, replace(twin, title="Libre"))
    assert not tidy.same_recording(a, replace(twin, title=f"{a.title} (Live)"))
    assert not tidy.same_recording(a, replace(twin, duration=None))
    assert tidy._refused("Not the same artist, not reported")
    assert tidy._refused("Placeholder name")
    assert not tidy._refused("Same band, different case")
    st = engine.state
    b = filed[1]
    st.add_ai_proposal("artist", {"to": a.artist, "from": [b.artist]}, "not the same artist")
    st.add_ai_proposal(
        "duplicate",
        {"keep": a.video_id, "drop": [b.video_id], "keep_label": "", "drop_labels": [""]},
        "same song",
    )
    st.add_ai_proposal("artist", {"to": "HEART", "from": ["Heart"]}, "case")
    assert tidy.prune(engine) == 2
    left = st.ai_proposals(status="proposed")
    assert [p["reason"] for p in left] == ["case"]


def test_apply_fix_renames_the_file_and_duplicate_removes_the_other(engine, filed):
    t = filed[0]
    old = Path(t.output_path)
    st = engine.state
    st.add_ai_proposal(
        "fix",
        {
            "video_id": t.video_id,
            "label": "x",
            "was": {"title": t.title},
            "set": {"title": "Fixed Title"},
        },
        "typo",
    )
    fix_id = st.ai_proposals()[0]["id"]
    assert tidy.apply(engine, [fix_id]) == {"applied": 1, "skipped": 0}
    after = st.get(t.video_id)
    assert after.title == "Fixed Title" and Path(after.output_path).exists() and not old.exists()
    assert "Fixed Title" in Path(after.output_path).name
    # stale proposal is skipped
    st.add_ai_proposal(
        "fix",
        {"video_id": t.video_id, "label": "x", "was": {"title": "Old"}, "set": {"title": "Zzz"}},
        "typo",
    )
    stale = [p for p in st.ai_proposals(status="proposed")][0]["id"]
    assert tidy.apply(engine, [stale]) == {"applied": 0, "skipped": 1}
    assert st.get(t.video_id).title == "Fixed Title"


def test_artist_merge_updates_every_matching_song(engine, filed):
    a, b = filed[0], filed[1]
    engine.state.add_ai_proposal("artist", {"to": a.artist, "from": [b.artist]}, "same")
    pid = engine.state.ai_proposals()[0]["id"]
    tidy.apply(engine, [pid])
    assert engine.state.get(b.video_id).artist == a.artist
    assert Path(engine.state.get(b.video_id).output_path).exists()


def test_tidy_page_and_actions(engine, filed, settings, monkeypatch):
    from fastapi.testclient import TestClient

    from trackdigger.web.app import create_app

    client = TestClient(create_app(settings, engine=engine))
    t = filed[0]
    engine.state.add_ai_proposal(
        "fix",
        {"video_id": t.video_id, "label": "L", "was": {"title": "a"}, "set": {"title": "b"}},
        "typo",
    )
    page = client.get("/tidy").text
    assert "Tidy with AI" in page and "typo" in page
    pid = engine.state.ai_proposals()[0]["id"]
    client.post("/tidy/act", data={"ids": [pid], "action": "reject"})
    assert engine.state.ai_proposals(status="proposed") == []


def test_state_backups_are_consistent_rate_limited_and_pruned(engine):
    st = engine.state
    folder = st.path.parent / "backups"
    assert len(list(folder.glob("state-*.sqlite"))) == 1  # the one made when the app started
    assert st.backup("again", min_age=3600) is None  # too soon after the last one
    first = st.backup("manual")
    assert first and first.exists()
    import sqlite3

    check = sqlite3.connect(first)
    try:
        assert check.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        check.close()  # Windows can't delete an open file
    for i in range(25):
        st.backup(f"n{i}", keep=5)
    assert len(list(folder.glob("state-*.sqlite"))) == 5


def _namer(answer):
    def handler(request):
        song = {"n": 1, "genre": "Country", **answer}
        body = {"type": "tool_use", "name": "check_songs", "input": {"songs": [song]}}
        return httpx.Response(200, json={"content": [body]})

    return handler


def test_ai_names_a_song_before_review_only_from_the_video_title(settings, engine):
    url = "https://yt.test/list=A"
    engine.backend.playlists[url] = [{"id": "zzzzzzzzzzz", "title": "Toes HD Zac Brown Band"}]
    settings.auto_approve = 2.0  # nothing passes by itself: everything would go to Review
    sure = {"artist": "Zac Brown Band", "title": "Toes", "sure": True, "reason": "clear"}
    engine.ai = ai.AIClient(key="k", client=fake_client(_namer(sure)))
    engine.add_playlist(url)
    engine.run()
    t = engine.state.get("zzzzzzzzzzz")
    assert (t.artist, t.title, t.status) == ("Zac Brown Band", "Toes", "written")
    assert "AI" in t.match_source


def test_ai_unsure_or_inventing_still_goes_to_review(settings, engine):
    url = "https://yt.test/list=A"
    engine.backend.playlists[url] = [
        {"id": "yyyyyyyyyyy", "title": "untitled jam 3"},
        {"id": "xxxxxxxxxxx", "title": "best song ever live"},
    ]
    settings.auto_approve = 2.0
    answers = iter(
        [
            {"artist": "?", "title": "untitled jam 3", "sure": False, "reason": "no artist"},
            # sure, but the artist is not written anywhere in the video title: refused
            {"artist": "Queen", "title": "Best Song Ever (live)", "sure": True, "reason": "x"},
        ]
    )
    engine.ai = ai.AIClient(key="k", client=fake_client(lambda r: _namer(next(answers))(r)))
    engine.add_playlist(url)
    engine.run()
    assert {engine.state.get(v).status for v in ("yyyyyyyyyyy", "xxxxxxxxxxx")} == {"review"}


def test_ai_check_fixes_a_cover_by_itself_logs_it_and_sets_a_genre(settings, engine):
    settings.small_artist_songs = 3
    url = "https://yt.test/list=A"
    vid = "cccccccccc1"
    title = "Runnin' Down a Dream (cover by First to Eleven)"
    engine.backend.playlists[url] = [{"id": vid, "title": title}]
    answer = {
        "artist": "First to Eleven",
        "title": "Runnin' Down a Dream (Tom Petty cover)",
        "genre": "Rock",
        "sure": True,
        "reason": "cover",
    }
    engine.ai = ai.AIClient(key="k", client=fake_client(_namer(answer)))
    engine.add_playlist(url)
    engine.run()
    t = engine.state.get(vid)
    assert (t.artist, t.title, t.genre) == answer_tuple(answer)
    assert t.status == "written"
    fix = engine.state.ai_fixes(vid)[0]
    assert fix["after"]["artist"] == "First to Eleven"
    # one song by this artist: filed in the Rock mix, its own album details kept aside
    assert t.release_type == "mix" and t.album == "Rock Mix" and t.album_artist == "Various Artists"
    assert Path(t.output_path).parent.name == "Rock Mix"


def answer_tuple(a):
    return (a["artist"], a["title"], a["genre"])


def test_small_artists_leave_the_genre_mix_when_they_grow(engine, filed, settings):
    settings.small_artist_songs = 3
    t = filed[0]
    engine.update(t.video_id, fields={"genre": "Jazz"})
    engine.regroup()
    t = engine.state.get(t.video_id)
    assert t.album_artist == "Various Artists" and "Mixes" in Path(t.output_path).parts
    settings.small_artist_songs = 0  # e.g. the artist now has more songs than the limit
    engine.regroup()
    t = engine.state.get(t.video_id)
    assert t.pre_mix is None and t.release_type != "mix"
    assert "Mixes" not in Path(t.output_path).parts


def test_undoing_an_ai_fix_puts_the_old_name_back(settings, engine):
    from fastapi.testclient import TestClient

    from trackdigger.web.app import create_app

    url = "https://yt.test/list=A"
    vid = "cccccccccc2"
    engine.backend.playlists[url] = [{"id": vid, "title": "Toes HD Zac Brown Band"}]
    answer = {"artist": "Zac Brown Band", "title": "Toes", "sure": True, "reason": "clear"}
    engine.ai = ai.AIClient(key="k", client=fake_client(_namer(answer)))
    engine.add_playlist(url)
    engine.run()
    fix = engine.state.ai_fixes(vid)[0]
    client = TestClient(create_app(settings, engine=engine))
    assert "Claude changed this song" in client.get(f"/track/{vid}").text
    client.post(f"/track/{vid}/undo-ai/{fix['id']}")
    t = engine.state.get(vid)
    assert t.artist in (fix["before"]["artist"], "Unknown Artist") and t.edited
    assert engine.state.ai_fixes(vid) == []


def test_more_than_a_thousand_ticked_proposals_can_be_applied(engine, settings):
    from fastapi.testclient import TestClient

    from trackdigger.web.app import create_app

    client = TestClient(create_app(settings, engine=engine))
    ids = [("ids", str(i)) for i in range(1, 1500)] + [("action", "reject")]
    r = client.post("/tidy/act", data=ids, follow_redirects=False)
    assert r.status_code == 303


def test_file_all_names_and_files_every_song_waiting_in_review(settings, engine):
    url = "https://yt.test/list=A"
    engine.backend.playlists[url] = [
        {"id": "rrrrrrrrrr1", "title": "St. Paul And The Broken Bones: NPR Music Tiny Desk"},
        {"id": "rrrrrrrrrr2", "title": "Anri - Kimamani Reflection (New Version"},
    ]
    settings.auto_approve = 2.0
    settings.ai_before_review = False  # both wait in Review
    engine.add_playlist(url)
    engine.run()
    assert {t.status for t in engine.state.tracks(status="review")} == {"review"}

    def handler(request):
        songs = [
            {
                "n": 1,
                "artist": "St. Paul and the Broken Bones",
                "title": "Tiny Desk Concert",
                "genre": "Soul & R&B",
                "sure": True,
                "reason": "NPR is the channel",
            },
            {
                "n": 2,
                "artist": "Anri",
                "title": "Kimamani Reflection (New Version",
                "genre": "City Pop",
                "sure": True,
                "reason": "album by Anri",
            },
        ]
        body = {"type": "tool_use", "name": "check_songs", "input": {"songs": songs}}
        return httpx.Response(200, json={"content": [body]})

    engine.ai = ai.AIClient(key="k", client=fake_client(handler))
    job = engine.file_all()
    assert not job.running and job.done == 2
    a, b = engine.state.get("rrrrrrrrrr1"), engine.state.get("rrrrrrrrrr2")
    assert (a.artist, a.title, a.status) == (
        "St. Paul and the Broken Bones",
        "Tiny Desk Concert",
        "written",
    )
    assert b.title == "Kimamani Reflection (New Version)" and b.status == "written"
    assert engine.state.ai_fixes("rrrrrrrrrr1")  # can be undone on the song's page
    assert engine.state.tracks(status="review") == []


def test_fix_small_artists_swaps_names_sets_genres_and_files_them_in_genre_mixes(
    engine, filed, settings
):
    settings.small_artist_songs = 3
    import json as _json

    t = filed[0]
    engine.update(t.video_id, fields={"artist": "Billie Jean", "title": "Michael Jackson"})
    t = engine.state.get(t.video_id)

    def handler(request):
        prompt = _json.loads(request.content)["messages"][0]["content"]
        lines = [x for x in prompt.splitlines() if " | " in x and x.split(" | ")[0].isdigit()]
        songs = []
        for line in lines:
            n = int(line.split(" | ")[0])
            if "Billie Jean" in line:
                songs.append(
                    {
                        "n": n,
                        "artist": "Michael Jackson",
                        "title": "Billie Jean",
                        "genre": "Pop",
                        "sure": True,
                        "reason": "swapped",
                    }
                )
            else:
                cols = line.split(" | ")
                songs.append(
                    {
                        "n": n,
                        "artist": cols[3] or "X",
                        "title": cols[4] or "Y",
                        "genre": "Rock",
                        "sure": True,
                        "reason": "ok",
                    }
                )
        body = {"type": "tool_use", "name": "check_songs", "input": {"songs": songs}}
        return httpx.Response(200, json={"content": [body]})

    engine.ai = ai.AIClient(key="k", client=fake_client(handler))
    job = engine.fix_small_artists()
    assert not job.running
    t = engine.state.get(t.video_id)
    assert (t.artist, t.title, t.genre) == ("Michael Jackson", "Billie Jean", "Pop")
    assert t.album == "Pop Mix" and t.album_artist == "Various Artists"
    assert Path(t.output_path).parent.name == "Pop Mix"
    assert engine.state.ai_fixes(t.video_id)


def test_an_artist_written_nowhere_is_refused_and_old_guesses_are_put_back(engine, filed):
    t = filed[0]
    old_artist = t.artist
    # an earlier run guessed an artist that appears nowhere in the song's source
    engine.state.add_ai_fix(
        t.video_id,
        {"artist": old_artist, "title": t.title, "genre": None},
        {"artist": "Jay & The Americans", "title": t.title, "genre": "Pop"},
        "guess",
    )
    t.artist = "Jay & The Americans"
    engine.state.save(t)

    def handler(request):
        songs = [
            {
                "n": n,
                "artist": "Nine Inch Nails",
                "title": "Hurt",
                "genre": "Rock",
                "sure": True,
                "reason": "guess",
            }
            for n in range(1, 30)
        ]
        body = {"type": "tool_use", "name": "check_songs", "input": {"songs": songs}}
        return httpx.Response(200, json={"content": [body]})

    engine.ai = ai.AIClient(key="k", client=fake_client(handler))
    engine.fix_small_artists()
    assert engine.state.get(t.video_id).artist == old_artist


def test_fixes_never_undo_covers_and_duplicates_go_to_the_trash(engine, filed):
    from dataclasses import replace

    t = replace(filed[0], artist="Pomplamoose", title="Mr. Blue Sky (ELO cover)", yt_title="x")
    assert tidy.harmful(t, {"artist": "ELO"})
    assert tidy.harmful(t, {"title": "Mr. Blue Sky"})
    assert not tidy.harmful(t, {"artist": "POMPLAMOOSE"})
    named = replace(t, title="Mr. Blue Sky", yt_title="Mr. Blue Sky - Pomplamoose")
    assert tidy.harmful(named, {"artist": "Electric Light Orchestra"})
    a = filed[0]
    out = Path(a.output_path)
    engine.trash_song(a.video_id, "tidy-duplicates")
    assert not out.exists()
    trash = engine.library / ".trackdigger" / "trash" / "tidy-duplicates"
    assert (trash / out.relative_to(engine.library)).exists()


def test_a_cover_can_move_to_the_singer_the_video_names(engine, filed):
    from dataclasses import replace

    t = replace(
        filed[0],
        artist="The Beatles",
        title="Blackbird",
        yt_title="Blackbird - The Beatles (cover)",
        yt_channel="Sara Niemietz",
    )
    assert not tidy.harmful(t, {"artist": "Sara Niemietz", "title": "Blackbird (Beatles cover)"})


def test_phone_index_joins_artists_that_differ_only_in_capitals(engine, filed):
    from trackdigger import phoneindex

    a, b = filed[0], filed[1]
    engine.update(a.video_id, fields={"artist": "Luar na Lubre", "album_artist": "Luar na Lubre"})
    engine.update(b.video_id, fields={"artist": "LUAR NA LUBRE", "album_artist": "LUAR NA LUBRE"})
    songs = phoneindex.build(engine)["songs"]
    assert {s["album_artist"] for s in songs if s["id"] in (a.video_id, b.video_id)} == {
        "Luar na Lubre"
    }


def test_every_nobody_is_one_unknown_artist_and_every_song_has_a_genre(engine, filed):
    a, b = filed[0], filed[1]
    for t, name in ((a, "<UNKNOWN>"), (b, "Various Artists")):
        song = engine.state.get(t.video_id)
        song.artist, song.genre = name, None
        engine.state.save(song)
    engine.regroup()
    for vid in (a.video_id, b.video_id):
        song = engine.state.get(vid)
        assert song.artist == "Unknown Artist" and song.genre
        assert Path(song.output_path).exists() and "Unknown Artist" in Path(song.output_path).parts


def test_genre_questions_page_sets_genres_and_files_songs(engine, filed, settings):
    from fastapi.testclient import TestClient

    from trackdigger.web.app import create_app

    t = filed[0]
    song = engine.state.get(t.video_id)
    song.genre = "Other"
    engine.state.save(song)
    client = TestClient(create_app(settings, engine=engine))
    page = client.get("/genres/ask").text
    assert t.artist in page
    r = client.post("/genres/ask", data={f"g:{t.artist}": "Jazz"}, follow_redirects=False)
    assert r.status_code == 303
    assert engine.state.get(t.video_id).genre == "Jazz"
    assert t.artist not in client.get("/genres/ask").text


def test_a_genre_never_takes_over_a_mix_named_after_something_else(engine, filed, settings):
    settings.small_artist_songs = 3
    a, b = filed[0], filed[1]
    own = engine.state.get(a.video_id)
    own.album, own.album_artist, own.release_type = (
        "Spanish & Catalan Mix",
        "Various Artists",
        "mix",
    )
    own.genre, own.pre_mix = "Folk", {"album": None}
    engine.state.save(own)
    engine.update(b.video_id, fields={"genre": "Folk"})
    engine.regroup()
    assert engine.state.get(a.video_id).album == "Spanish & Catalan Mix"  # stays where it was
    assert engine.state.get(b.video_id).album == "Folk Mix"
    assert engine._mix_genre("Citypop Mix") == "City Pop"


def test_the_title_track_sits_in_its_album_but_a_lone_one_is_a_single(engine, filed):
    a, b = filed[0], filed[1]
    engine.update(
        a.video_id, fields={"artist": "X", "title": "Tokyo Sniper", "album": "Tokyo Sniper"}
    )
    engine.regroup()
    assert Path(engine.state.get(a.video_id).output_path).parent.name == "X"
    engine.update(b.video_id, fields={"artist": "X", "title": "Other", "album": "Tokyo Sniper"})
    for v in (a.video_id, b.video_id):
        t = engine.state.get(v)
        t.album_artist, t.release_type, t.year = "X", None, None
        engine.state.save(t)
    engine.regroup()
    folders = {Path(engine.state.get(v).output_path).parent.name for v in (a.video_id, b.video_id)}
    assert folders == {"Tokyo Sniper"}


def _as_single(engine, video_id, **values):
    t = engine.state.get(video_id)
    t.release_type = "single"
    for k, v in values.items():
        setattr(t, k, v)
    engine.state.save(t)


def test_a_single_joins_the_album_you_give_it(engine, filed):
    ids = [t.video_id for t in filed[:2]]
    for v in ids:
        _as_single(engine, v)
        engine.update(v, fields={"artist": "X", "album_artist": "X", "album": "Live in Rome"})
    engine.regroup()
    folders = {Path(engine.state.get(v).output_path).parent.name for v in ids}
    assert len(folders) == 1 and folders.pop().startswith("Live in Rome")


def test_a_part_of_a_split_concert_is_never_a_single(engine, filed):
    ids = [t.video_id for t in filed[:2]]
    values = {"artist": "X", "album_artist": "X", "album": "Live in Rome", "year": None}
    _as_single(engine, ids[0], segment=[0.0, 10.0], **values)
    _as_single(engine, ids[1], segment=[10.0, 20.0], **values)
    engine.regroup()
    folders = {Path(engine.state.get(v).output_path).parent.name for v in ids}
    assert folders == {"Live in Rome"}


def test_an_album_given_inside_a_genre_mix_is_kept_when_the_artist_grows(engine, filed, settings):
    settings.small_artist_songs = 3
    vid = filed[0].video_id
    engine.update(vid, fields={"genre": "Jazz"})
    engine.regroup()
    assert engine.state.get(vid).pre_mix
    engine.update(vid, fields={"album": "Tiny Desk", "album_artist": "X", "track_no": 2})
    settings.small_artist_songs = 0
    engine.regroup()
    t = engine.state.get(vid)
    assert (t.album, t.album_artist, t.track_no) == ("Tiny Desk", "X", 2)
    assert t.pre_mix is None and t.release_type is None

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from trackdigger import audio, mixsplit
from trackdigger.web.app import create_app

from .conftest import FakeBackend, make_tone  # noqa: F401

URL = "https://yt.test/list=MIX"


def test_chapters_become_parts_with_names():
    ch = [
        {"start_time": 0, "title": "Intro"},
        {"start_time": 30, "title": "01. Mark Knopfler - Privateering"},
        {"start_time": 200, "title": "Just a title"},
    ]
    parts = mixsplit.from_chapters(ch, 400)
    assert [(p["start"], p["end"]) for p in parts] == [(0, 30), (30, 200), (200, 400)]
    assert parts[1]["artist"] == "Mark Knopfler" and parts[1]["title"] == "Privateering"
    assert parts[2]["artist"] is None and parts[2]["title"] == "Just a title"
    assert mixsplit.from_chapters(ch[:2], 400) == []  # two chapters is not a tracklist


def test_description_tracklist_needs_three_ordered_stamps():
    text = "Mix!\n0:00 A - One\n[3:10] B - Two\n1:02:05 C - Three\nsee you at 9:30 tomorrow"
    parts = mixsplit.from_text(text, 4000)
    assert [p["title"] for p in parts] == ["One", "Two", "Three"]
    assert parts[2]["start"] == 3725
    assert mixsplit.from_text("0:00 A\n1:00 B", 4000) == []


def test_silence_gaps_make_parts_and_drop_the_silence():
    parts = mixsplit.from_silence([[100.0, 102.0], [250.0, 251.0]], 400.0)
    assert [(p["start"], p["end"]) for p in parts] == [(0, 100), (102, 250), (251, 400)]
    assert mixsplit.from_silence([[5.0, 6.0]], 400.0) == []


def test_clean_parts_sorts_clips_and_removes_overlap():
    got = mixsplit.clean_parts(
        [
            {"start": "50", "end": "120", "artist": " X  Y ", "title": "b"},
            {"start": 0, "end": 60, "title": "a"},
            {"start": "x", "end": 1},
        ],
        100,
    )
    assert [(p["start"], p["end"]) for p in got] == [(0, 50), (50, 100)]
    assert got[1]["artist"] == "X Y"


class MixBackend(FakeBackend):
    def download_audio(self, video_id, dest_dir, cookies=None, progress=None):
        dl = super().download_audio(video_id, dest_dir, cookies, progress)
        dl.info["chapters"] = [
            {"start_time": 0, "title": "Mariya Takeuchi - Plastic Love"},
            {"start_time": 3, "title": "Some Band - Obscure Song"},
            {"start_time": 6, "title": "Nameless"},
        ]
        dl.info["duration"] = 9.5
        return dl


@pytest.fixture
def mix_engine(engine, settings):
    settings.mix_min_minutes = 0.05  # 3 s: the test audio is short
    engine.backend = MixBackend(
        {URL: [{"id": "mixvid00001", "title": "Great Mix", "duration": 9.5}]}
    )
    engine.add_playlist(URL)
    engine.run()
    return engine


def test_a_long_video_waits_in_review_as_a_mix_and_nothing_is_cut(mix_engine):
    e = mix_engine
    t = e.state.get("mixvid00001")
    assert t.status == "mix" and Path(t.source_path).exists()
    mix = e.state.get_mix("mixvid00001")
    assert mix["source"] == "chapters" and len(mix["parts"]) == 3
    assert e.state.tracks(status="written") == []
    assert e.state.counts()["mix"] == 1


def test_approving_a_mix_files_named_parts_and_sends_nameless_ones_to_review(mix_engine, settings):
    e = mix_engine
    parts = e.state.get_mix("mixvid00001")["parts"]
    made = e.split_mix("mixvid00001", parts)
    assert [t.status for t in made] == ["written", "written", "review"]
    first = Path(made[0].output_path)
    assert first.exists() and 2.5 < audio.duration(first) < 3.5
    assert made[0].artist == "Mariya Takeuchi" and made[0].origin == "mix"
    assert e.state.get("mixvid00001").status == "split"
    assert e.state.get_mix("mixvid00001")["status"] == "done"
    # forgetting one part must not delete the mix audio the others use
    src = Path(made[0].source_path)
    e.forget(made[0].video_id, delete_file=True)
    assert src.exists() and not first.exists()


def test_mix_pages_and_keeping_a_mix_whole(mix_engine, settings):
    e = mix_engine
    client = TestClient(create_app(settings, engine=e))
    assert (
        "Great Mix" in client.get("/review").text
        and "Check and split" in client.get("/review").text
    )
    page = client.get("/mix/mixvid00001").text
    assert "Split into songs" in page and "Plastic Love" in page
    assert client.get("/mix/nope").status_code == 404
    parts = e.state.get_mix("mixvid00001")["parts"]
    r = client.post(
        "/mix/mixvid00001/split", data={"parts": json.dumps(parts)}, follow_redirects=False
    )
    assert r.status_code == 303 and r.headers["location"] == "/review"  # one part had no name
    assert len(e.state.tracks(status="written")) == 2


def test_keep_as_one_song(mix_engine, settings):
    e = mix_engine
    client = TestClient(create_app(settings, engine=e))
    r = client.post("/mix/mixvid00001/keep", follow_redirects=False)
    assert r.status_code == 303
    assert e.state.get_mix("mixvid00001")["status"] == "dismissed"
    assert e.state.get("mixvid00001").status in {"review", "approved", "written"}


def test_nameless_parts_get_names_from_a_web_tracklist_only_if_the_count_matches(engine):
    import httpx

    from trackdigger import ai

    def tavily(request):
        assert request.headers["authorization"] == "Bearer tvly-x"
        return httpx.Response(200, json={"results": [{"title": "t", "url": "u", "content": "c"}]})

    songs = [{"artist": "A", "title": "One"}, {"artist": "B", "title": "Two"}]

    def claude(request):
        body = {"content": [{"type": "tool_use", "name": "tracklist", "input": {"songs": songs}}]}
        return httpx.Response(200, json=body)

    engine.web = ai.WebSearch(
        key="tvly-x", client=httpx.Client(transport=httpx.MockTransport(tavily))
    )
    engine.ai = ai.AIClient(key="k", client=httpx.Client(transport=httpx.MockTransport(claude)))
    from trackdigger.db import Track

    t = Track(video_id="v", yt_title="Some Mix", yt_channel="DJ")
    parts = [
        {"start": 0, "end": 5, "artist": None, "title": ""},
        {"start": 5, "end": 9, "artist": None, "title": ""},
    ]
    hint = engine._name_from_web(t, parts)
    assert "check them" in hint and parts[1]["artist"] == "B" and parts[0]["title"] == "One"
    three = parts + [{"start": 9, "end": 12, "artist": None, "title": ""}]
    three[0]["artist"] = three[0]["title"] = None
    hint = engine._name_from_web(t, [dict(p, artist=None, title="") for p in three])
    assert "2 songs but there are 3 parts" in hint


def test_bare_no_browser_flag_means_the_ui_command(monkeypatch):
    from trackdigger import cli

    seen = {}
    monkeypatch.setattr(cli, "load_settings", lambda: cli.Settings())
    monkeypatch.setattr(
        "trackdigger.web.app.serve",
        lambda s, host, port, open_browser, with_mcp: seen.update(b=open_browser, m=with_mcp),
    )
    assert cli.main(["--no-browser"]) == 0 and seen == {"b": False, "m": True}
    assert cli.main(["--no-mcp"]) == 0 and seen == {"b": True, "m": False}


COMMENT = """Just so I don't have to look for this every time I'm back:
0:17 BOOM BAP
2:57 BOILED PEANUTS
4:37 DENIAL IS A RIVER
6:46 CATFISH
9:37 NISSAN ALTIMA
12:31 BULLFROG
14:24 HIDE N SEEK
18:00 Black Girl Memoir"""


def test_a_comment_with_a_tracklist_is_used():
    source, parts = mixsplit.propose({}, 1420, ["nice", "first!", COMMENT])
    assert source == "comments" and len(parts) == 9  # an unnamed intro, then the 8 songs
    assert parts[0]["start"] == 0 and parts[0]["title"] == ""
    assert parts[1]["start"] == 17 and parts[1]["title"] == "BOOM BAP"
    assert parts[-1]["end"] == 1420 and parts[-1]["title"] == "Black Girl Memoir"


def test_looking_again_replaces_silence_cuts_with_the_comment_tracklist(mix_engine, settings):
    e = mix_engine
    e.state.save_mix(
        "mixvid00001", "silence", [{"start": 0, "end": 9, "artist": None, "title": ""}]
    )
    e.backend.video_info = lambda vid, cookies=None: {"chapters": None, "description": ""}
    e.backend.fetch_comments = lambda vid, cookies=None: ["0:00 A\n0:03 B\n0:06 C\n0:08 D"]
    mix = e.redetect_mix("mixvid00001")
    assert mix["source"] == "comments" and len(mix["parts"]) == 4
    client = TestClient(create_app(settings, engine=e))
    r = client.post("/mix/mixvid00001/redetect", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/mix/mixvid00001"


def test_a_forgotten_mix_video_does_not_break_review(mix_engine, settings):
    e = mix_engine
    e.forget("mixvid00001")
    assert e.state.mixes(status="review") == []
    client = TestClient(create_app(settings, engine=e))
    assert client.get("/review").status_code == 200


def test_claude_can_replace_a_mix_proposal_without_cutting(mix_engine):
    from trackdigger.mcp_server import LibraryTools

    tools = LibraryTools(mix_engine)
    got = tools.propose_mix_cuts(
        "mixvid00001",
        [
            {"start": 0, "end": 4, "artist": "A", "title": "One"},
            {"start": 4, "end": 9, "title": "Two"},
        ],
        note="From a comment",
    )
    assert got["parts"] == 2
    mix = mix_engine.state.get_mix("mixvid00001")
    assert mix["source"] == "Claude" and mix["status"] == "review"
    assert mix["hint"] == "From a comment"
    assert mix_engine.state.get("mixvid00001").status == "mix"


def test_a_mix_with_no_list_borrows_one_from_another_upload_of_the_same_length(mix_engine):
    e = mix_engine
    e.state.save_mix(
        "mixvid00001", "silence", [{"start": 0, "end": 9, "artist": None, "title": ""}]
    )
    other = "otherupload"

    def info(vid, cookies=None):
        if vid == other:
            return {"description": "0:00 A - One\n0:03 B - Two\n0:06 C - Three"}
        return {"chapters": None, "description": ""}

    e.backend.video_info = info
    e.backend.fetch_comments = lambda vid, cookies=None: []
    e.backend.search_results["Great Mix"] = [
        {"id": "mixvid00001", "duration": 9.5},
        {"id": "shortclip01", "duration": 3},  # not the same length: ignored
        {"id": other, "duration": 9.5},
    ]
    mix = e.redetect_mix("mixvid00001")
    assert mix["source"] == "another upload's description" and len(mix["parts"]) == 3
    assert other in mix["hint"]


def test_another_uploads_times_are_moved_to_fit_this_copy():
    from trackdigger.mixsplit import fit

    parts = [
        {"start": 0.0, "end": 52.0, "artist": None, "title": ""},
        {"start": 52.0, "end": 300.0, "artist": "S", "title": "One"},
        {"start": 300.0, "end": 600.0, "artist": "S", "title": "Two"},
        {"start": 600.0, "end": 900.0, "artist": "S", "title": "Three"},
    ]
    got = fit(parts, -100.0, 780.0)  # the other upload has 100 s more at the start
    assert [p["title"] for p in got] == ["One", "Two", "Three"]
    assert got[0]["start"] == 0.0 and got[1]["start"] == 200.0 and got[-1]["end"] == 780.0
    assert fit(parts, 0.0, 900.0) == parts


def test_two_copies_of_a_recording_are_lined_up_by_their_loudness():
    import random

    from trackdigger.audio import best_lag

    rnd = random.Random(1)
    theirs = [rnd.random() * 1000 for _ in range(3000)]
    ours = theirs[150:]  # ours starts 150 steps later in their recording
    lag, score, runner_up = best_lag(ours, theirs, 300)
    assert lag == -150 and score > 0.9 and runner_up < 0.5


def _noise_wav(path, loudness, rate=8000, block=0.2):
    import random
    import struct
    import wave

    rnd = random.Random(7)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        frames = bytearray()
        for level in loudness:
            for _ in range(int(rate * block)):
                frames += struct.pack("<h", int(level * (rnd.random() * 2 - 1)))
        w.writeframes(bytes(frames))


def test_a_longer_upload_with_a_list_is_lined_up_by_sound(mix_engine, tmp_path):
    import random

    e = mix_engine
    rnd = random.Random(3)
    levels = [rnd.choice([200, 2000, 9000, 20000]) for _ in range(600)]  # 120 s
    extra = 50  # the other upload has 10 s more at the start
    ours, theirs = tmp_path / "ours.wav", tmp_path / "theirs.wav"
    _noise_wav(ours, levels[extra:])
    _noise_wav(theirs, levels)
    track = e.state.get("mixvid00001")
    track.source_path, track.duration = str(ours), 110.0
    e.state.save(track)
    e.state.save_mix("mixvid00001", "silence", [{"start": 0, "end": 110, "title": ""}])
    other = "otherupload"
    e.backend.video_info = lambda vid, cookies=None: (
        {"description": "0:00 Intro\n0:30 A - One\n1:10 B - Two\n1:40 C - Three"}
        if vid == other
        else {"chapters": None, "description": ""}
    )
    e.backend.fetch_comments = lambda vid, cookies=None: []
    e.backend.audio_start = lambda vid, seconds, dest, cookies=None: theirs
    e.backend.search_results["Great Mix"] = [{"id": other, "duration": 120.0}]
    mix = e.redetect_mix("mixvid00001")
    assert mix["source"] == "another upload's description"
    starts = {p["title"]: p["start"] for p in mix["parts"]}
    assert abs(starts["One"] - 20) < 0.5 and abs(starts["Three"] - 90) < 0.5


def test_file_all_splits_a_mix_that_has_a_track_list_with_ai_names(mix_engine):
    import json

    import httpx

    from trackdigger import ai

    verdict = {"ok": True}

    def handler(request):
        if json.loads(request.content)["tool_choice"]["name"] == "judge_list":
            ok = verdict["ok"]
            body = {
                "type": "tool_use",
                "name": "judge_list",
                "input": {"is_track_list": ok, "reason": "fans' comments"},
            }
            return httpx.Response(200, json={"content": [body]})
        songs = [
            {
                "n": n,
                "artist": "Anri",
                "title": f"Song {n}",
                "genre": "City Pop",
                "sure": True,
                "reason": "album",
            }
            for n in range(1, 4)
        ]
        body = {"type": "tool_use", "name": "check_songs", "input": {"songs": songs}}
        return httpx.Response(200, json={"content": [body]})

    e = mix_engine
    e.ai = ai.AIClient(key="k", client=httpx.Client(transport=httpx.MockTransport(handler)))
    m = e.state.get("mixvid00001")
    m.yt_title = "Anri - Great Mix"
    e.state.save(m)
    e.file_all()
    assert e.state.get("mixvid00001").status == "split"
    parts = [e.state.get(f"mixvid00001~0{i}") for i in (1, 2, 3)]
    assert all(p.status == "written" and p.artist == "Anri" for p in parts)
    assert all(p.genre == "City Pop" for p in parts)
    assert e.state.ai_fixes("mixvid00001~01")  # renamed parts can be undone


def test_file_all_leaves_a_mix_cut_at_fans_comments(mix_engine):
    import json

    import httpx

    from trackdigger import ai

    def handler(request):
        body = {
            "type": "tool_use",
            "name": "judge_list",
            "input": {"is_track_list": False, "reason": "reactions"},
        }
        assert json.loads(request.content)["tool_choice"]["name"] == "judge_list"
        return httpx.Response(200, json={"content": [body]})

    e = mix_engine
    e.ai = ai.AIClient(key="k", client=httpx.Client(transport=httpx.MockTransport(handler)))
    e.file_all()
    assert e.state.get("mixvid00001").status == "mix"
    assert e.state.get_mix("mixvid00001")["status"] == "review"


def test_undoing_a_split_trashes_the_parts_and_keeps_the_recording_whole(mix_engine):
    e = mix_engine
    made = e.split_mix("mixvid00001", e.state.get_mix("mixvid00001")["parts"])
    files = [Path(t.output_path) for t in made if t.output_path]
    assert files and all(f.exists() for f in files)
    whole = e.unsplit_mix("mixvid00001")
    assert whole.video_id == "mixvid00001" and whole.status in {"written", "review"}
    assert not any(f.exists() for f in files)
    assert list((e.library / ".trackdigger" / "trash" / "unsplit-mixvid00001").rglob("*.mp3"))
    assert not [t for t in e.state.tracks() if t.video_id.startswith("mixvid00001~")]

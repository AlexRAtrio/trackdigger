from trackdigger import replace

URL = "https://yt.test/list=A"


def test_judge_wants_the_same_recording():
    name = "Dire Straits - Sultans of Swing"
    same = {"id": "x1", "title": "Sultans of Swing", "channel": "Dire Straits - Topic"}
    live = {"id": "x2", "title": "Dire Straits - Sultans of Swing (Live)", "channel": "Fan"}
    cover = {"id": "x3", "title": "Sultans of Swing guitar cover", "channel": "Dire Straits fan"}
    assert replace.judge(name, None, same)["sure"]
    assert not replace.judge(name, None, live)["sure"]
    assert not replace.judge(name, None, cover)["sure"]
    # with a known length, an unofficial upload of the same length is fine
    fan = {"id": "x4", "title": "Dire Straits - Sultans Of Swing", "duration": 345}
    assert replace.judge(name, 343, fan)["sure"]
    assert not replace.judge(name, 300, fan)["sure"]


def test_lost_video_is_replaced_but_keeps_its_name(engine, backend):
    backend.playlists[URL] = [{"id": "gone0000001", "title": "Dire Straits - Sultans of Swing"}]
    original = backend.download_audio

    def download(video_id, *a, **k):
        if video_id == "gone0000001":
            raise RuntimeError("[youtube] gone0000001: Video unavailable. This video is private")
        return original(video_id, *a, **k)

    backend.download_audio = download
    backend.search_results["Dire Straits - Sultans of Swing"] = [
        {"id": "live0000001", "title": "Dire Straits - Sultans of Swing (Live at Wembley)"},
        {"id": "topic000001", "title": "Sultans of Swing", "channel": "Dire Straits - Topic"},
    ]
    engine.add_playlist(URL)
    engine.run()
    t = engine.state.get("gone0000001")
    assert backend.downloads == ["topic000001"]
    assert t.status in ("written", "review") and t.artist == "Dire Straits"
    assert t.title == "Sultans of Swing"
    # it is looked for only once
    engine.run()
    assert backend.searches == ["Dire Straits - Sultans of Swing"]


def test_unsure_uploads_wait_for_you(engine, backend):
    backend.playlists[URL] = [{"id": "gone0000002", "title": "Triana - Abre la puerta"}]

    def download(video_id, *a, **k):
        raise RuntimeError(f"[youtube] {video_id}: Video unavailable. This video is not available")

    backend.download_audio = download
    backend.search_results["Triana - Abre la puerta"] = [
        {"id": "maybe000001", "title": "TRIANA - ABRE LA PUERTA (1975)", "channel": "Rock fan"},
    ]
    engine.add_playlist(URL)
    engine.run()
    (x,) = replace.to_check(engine)
    assert [c["id"] for c in x["candidates"]] == ["maybe000001"]
    replace.choose(engine, "gone0000002", None)
    assert replace.to_check(engine) == []
    assert engine.state.get("gone0000002").status == "failed"

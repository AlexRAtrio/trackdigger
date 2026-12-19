from pathlib import Path

from mutagen.id3 import ID3

from trackdigger import audio, library

URL = "https://yt.test/list=A"


def test_first_run_files_confident_songs_and_queues_the_rest(engine, backend):
    engine.add_playlist(URL)
    engine.run()

    plastic = engine.state.get("vid00000001")
    assert plastic.status == "written"
    out = Path(plastic.output_path)
    assert out == engine.library / "Mariya Takeuchi" / "Variety (1984)" / "01 - Plastic Love.mp3"
    tags = ID3(out)
    assert str(tags["TALB"]) == "Variety" and tags.getall("APIC")
    assert (out.parent / "cover.jpg").exists()
    # The 1.5 s of leading silence was pre-marked and cut.
    assert plastic.cuts and plastic.cuts[0][0] == 0
    assert audio.duration(out) < 6.6

    obscure = engine.state.get("vid00000002")
    assert obscure.match_source == "deezer"
    assert obscure.status in ("written", "review")
    assert sorted(backend.downloads) == ["vid00000001", "vid00000002"]


def test_rerun_only_processes_the_new_song(engine, backend):
    engine.add_playlist(URL)
    engine.run()
    backend.downloads.clear()

    backend.playlists[URL].append({"id": "vid00000003", "title": "Mariya Takeuchi - Plastic Love"})
    job = engine.run()
    assert backend.downloads == ["vid00000003"]
    assert any("1 new" in line for line in job.lines)

    backend.downloads.clear()
    engine.run()
    assert backend.downloads == []


def test_review_edit_trim_and_approve(engine, backend, settings):
    settings.auto_approve = 1.01  # force everything into review
    engine.add_playlist(URL)
    engine.run()
    t = engine.state.get("vid00000002")
    assert t.status == "review"

    engine.update(
        t.video_id,
        fields={"artist": "Some Band", "title": "Obscure Song", "album": "", "year": "x"},
        cuts=[[0, 3]],
    )
    t = engine.approve(t.video_id)
    assert t.status == "written"
    out = Path(t.output_path)
    assert out == engine.library / "Some Band" / "Singles" / "Obscure Song.mp3"
    assert abs(audio.duration(out) - 4.5) < 0.3

    # Editing a written song moves its file and cleans up the old folder.
    engine.update(t.video_id, fields={"album": "Deep Cuts", "track_no": "3", "year": "2001"})
    t = engine.approve(t.video_id)
    new = Path(t.output_path)
    assert new == engine.library / "Some Band" / "Deep Cuts (2001)" / "03 - Obscure Song.mp3"
    assert not out.exists() and not out.parent.exists()
    assert library.read_video_id(new) == "vid00000002"


def test_choose_another_candidate(engine, settings):
    settings.auto_approve = 1.01
    engine.add_playlist(URL)
    engine.run()
    t = engine.state.get("vid00000001")
    idx = next(i for i, c in enumerate(t.candidates) if c["source"] == "musicbrainz")
    t = engine.update(t.video_id, candidate=idx)
    assert t.album == "Variety" and t.match_source == "musicbrainz"


def test_sponsorblock_segments_are_premarked(engine, backend):
    backend.sponsor["vid00000002"] = [[5.0, 7.5]]
    engine.add_playlist(URL)
    engine.run()
    cuts = engine.state.get("vid00000002").cuts
    assert [5.0, 7.5] in cuts


def test_a_failed_download_is_recorded_and_retried(engine, backend):
    original = backend.download_audio
    calls = {"n": 0}

    def flaky(video_id, *a, **k):
        calls["n"] += 1
        if video_id == "vid00000001" and calls["n"] == 1:
            raise RuntimeError("network down")
        return original(video_id, *a, **k)

    backend.download_audio = flaky
    engine.add_playlist(URL)
    engine.run()
    assert engine.state.get("vid00000001").status == "failed"
    engine.run()
    assert engine.state.get("vid00000001").status == "written"


def test_rematch_with_corrected_names(engine, settings):
    settings.auto_approve = 1.01
    engine.add_playlist(URL)
    engine.run()
    t = engine.rematch("vid00000002", "Mariya Takeuchi", "Plastic Love")
    assert t.album == "Variety"


def test_pause_holds_the_run_until_resumed(engine, backend):
    import threading
    import time

    from trackdigger.pipeline import Job

    engine.add_playlist(URL)
    job = Job(running=True)
    job.pause()
    worker = threading.Thread(target=engine.run, kwargs={"job": job})
    worker.start()
    time.sleep(0.6)
    assert backend.downloads == []
    assert job.paused
    job.resume()
    worker.join(30)
    assert sorted(backend.downloads) == ["vid00000001", "vid00000002"]


def test_stop_keeps_progress_and_the_next_run_continues(engine, backend):
    original = backend.download_audio

    def stop_on_second(video_id, *a, **k):
        if len(backend.downloads) == 1:
            engine.job.stop()
        return original(video_id, *a, **k)

    backend.download_audio = stop_on_second
    engine.add_playlist(URL)
    job = engine.run()
    assert "Stopped." in job.lines
    assert engine.state.get("vid00000001").status == "written"
    assert engine.state.get("vid00000002").status == "new"

    backend.download_audio = original
    engine.run()
    assert engine.state.get("vid00000002").status in ("written", "review")


def test_a_setup_problem_stops_the_run_once(engine, backend):
    from trackdigger.youtube import SOLVER_HINT, EnvironmentProblem

    def broken(video_id, *a, **k):
        backend.downloads.append(video_id)
        raise EnvironmentProblem(SOLVER_HINT)

    backend.download_audio = broken
    engine.add_playlist(URL)
    job = engine.run()
    assert len(backend.downloads) == 1
    assert any("Run stopped" in line and "Deno" in line for line in job.lines)
    assert engine.state.get("vid00000001").error == SOLVER_HINT

from pathlib import Path

from mutagen.id3 import ID3

from trackdigger import audio, library

URL = "https://yt.test/list=A"


def test_first_run_files_confident_songs_and_queues_the_rest(engine, backend, settings):
    settings.min_album_songs = 1
    engine.add_playlist(URL)
    engine.run()

    plastic = engine.state.get("vid00000001")
    assert plastic.status == "written"
    out = Path(plastic.output_path)
    assert out == engine.library / "Mariya Takeuchi" / "Variety (1984)" / "01 - Plastic Love.mp3"
    tags = ID3(out)
    assert str(tags["TALB"]) == "Variety" and tags.getall("APIC")
    assert (out.parent / "cover.jpg").exists()
    # The leading silence is only suggested: nothing is cut without the user's say-so.
    assert plastic.cuts == []
    assert plastic.suggestions and plastic.suggestions[0]["start"] == 0
    assert "silence at the start" in plastic.suggestions[0]["reason"]
    assert audio.duration(out) > 7.2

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
    settings.min_album_songs = 1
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
    assert out == engine.library / "Some Band" / "Obscure Song.mp3"
    assert abs(audio.duration(out) - 6.5) < 0.3  # 3.5 s silence + 6 s tone, 3 s cut

    # Editing a written song moves its file and cleans up the old folder.
    engine.update(t.video_id, fields={"album": "Deep Cuts", "track_no": "3", "year": "2001"})
    t = engine.approve(t.video_id)
    new = Path(t.output_path)
    assert new == engine.library / "Some Band" / "Deep Cuts (2001)" / "03 - Obscure Song.mp3"
    assert not out.exists() and out.parent.exists()  # the artist folder stays, the song moved
    assert library.read_video_id(new) == "vid00000002"


def test_choose_another_candidate(engine, settings):
    settings.auto_approve = 1.01
    engine.add_playlist(URL)
    engine.run()
    t = engine.state.get("vid00000001")
    idx = next(i for i, c in enumerate(t.candidates) if c["source"] == "musicbrainz")
    t = engine.update(t.video_id, candidate=idx)
    assert t.album == "Variety" and t.match_source == "musicbrainz"


def test_sponsorblock_segments_are_suggested_not_cut(engine, backend):
    backend.sponsor["vid00000002"] = [[5.0, 7.5]]
    engine.add_playlist(URL)
    engine.run()
    t = engine.state.get("vid00000002")
    assert t.cuts == []
    assert any(s["start"] == 5.0 and "SponsorBlock" in s["reason"] for s in t.suggestions)


def test_applying_suggestions_rewrites_the_file(engine, backend):
    engine.add_playlist(URL)
    engine.run()
    t = engine.state.get("vid00000001")
    assert t.status == "written" and t.suggestions
    t = engine.apply_suggestions(t.video_id)
    assert t.suggestions == [] and t.cuts
    assert audio.duration(Path(t.output_path)) < 6.6

    t2 = engine.dismiss_suggestions("vid00000002")
    assert t2.suggestions == [] and t2.cuts == []


def test_short_silence_is_not_suggested(engine, backend):
    backend.lead_silence = 0.9
    engine.add_playlist(URL)
    engine.run()
    assert engine.state.get("vid00000001").suggestions == []


def test_clear_failed_and_removed_playlists(engine, backend, tmp_path):
    original = backend.download_audio

    def fail_second(video_id, *a, **k):
        if video_id == "vid00000002":
            raise RuntimeError("gone")
        return original(video_id, *a, **k)

    backend.download_audio = fail_second
    pid = engine.add_playlist(URL)
    engine.run()
    cached = Path(engine.state.get("vid00000001").source_path)

    # Still in the playlist: clearing skips it so syncs stop retrying.
    assert engine.clear_failed() == 1
    assert engine.state.get("vid00000002").status == "skipped"

    # Removing the playlist forgets what never reached the library and keeps the rest.
    engine.remove_playlist(pid)
    assert [t.video_id for t in engine.state.tracks()] == ["vid00000001"]

    out = Path(engine.state.get("vid00000001").output_path)
    engine.forget("vid00000001", delete_file=True)
    assert not out.exists() and not cached.exists()
    assert engine.state.tracks() == []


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
    engine.settings.parallel_downloads = 1  # one at a time, so "the second" is well defined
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
    engine.settings.parallel_downloads = 1
    engine.add_playlist(URL)
    job = engine.run()
    assert len(backend.downloads) == 1
    assert any("Run stopped" in line and "Deno" in line for line in job.lines)
    assert engine.state.get("vid00000001").error == SOLVER_HINT


def test_album_editions_share_a_folder_once_two_songs_arrive(engine, backend, settings):
    settings.auto_approve = 1.01
    engine.add_playlist(URL)
    engine.run()
    a, b = "vid00000001", "vid00000002"
    engine.update(
        a,
        fields={
            "artist": "Band",
            "album_artist": "",
            "title": "One",
            "album": "Mainstream",
            "year": "2015",
            "track_no": "1",
        },
    )
    t = engine.approve(a)
    # Only one song from the album so far: it waits in Singles, album tag intact.
    assert Path(t.output_path) == engine.library / "Band" / "One.mp3"
    assert str(ID3(t.output_path)["TALB"]) == "Mainstream"

    engine.update(
        b,
        fields={
            "artist": "Band",
            "album_artist": "",
            "title": "Two",
            "album": "Mainstream (Deluxe Edition)",
            "year": "2016",
            "track_no": "2",
        },
    )
    t2 = engine.approve(b)
    album_dir = engine.library / "Band" / "Mainstream (2015)"
    assert Path(t2.output_path) == album_dir / "02 - Two.mp3"
    assert str(ID3(t2.output_path)["TALB"]) == "Mainstream"

    # The next run's tidy-up moves the first song in beside it.
    engine.regroup()
    t = engine.state.get(a)
    assert Path(t.output_path) == album_dir / "01 - One.mp3"
    assert (album_dir / "cover.jpg").exists()
    assert library.read_cover(album_dir / "01 - One.mp3")
    assert not (engine.library / "Band" / "One.mp3").exists()


def test_singles_never_get_an_album_folder(engine, settings):
    settings.auto_approve = 1.01
    settings.min_album_songs = 1
    engine.add_playlist(URL)
    engine.run()
    engine.update(
        "vid00000001",
        fields={
            "artist": "Calcutta",
            "title": "Sorriso (Milano Dateo)",
            "album": "Sorriso (Milano Dateo)",
            "year": "2019",
        },
    )
    t = engine.approve("vid00000001")
    assert Path(t.output_path).parent == engine.library / "Calcutta"


def test_old_single_suffix_counts_as_single(engine, settings):
    settings.auto_approve = 1.01
    settings.min_album_songs = 1
    engine.add_playlist(URL)
    engine.run()
    engine.update(
        "vid00000001",
        fields={
            "artist": "Calcutta",
            "album_artist": "",
            "title": "Oroscopo",
            "album": "Oroscopo (feat. Takagi & Ketra) - Single",
            "year": "2016",
        },
    )
    t = engine.approve("vid00000001")
    assert Path(t.output_path) == engine.library / "Calcutta" / "Oroscopo.mp3"


def test_a_filed_song_can_be_edited_and_re_written_or_sent_to_review(engine, backend, settings):
    settings.min_album_songs = 1
    engine.add_playlist(URL)
    engine.run()
    t = engine.state.get("vid00000001")
    old = Path(t.output_path)
    assert t.status == "written" and old.exists()

    engine.update("vid00000001", fields={"title": "Plastic Love (Fixed)"})
    t = engine.approve("vid00000001")
    new = Path(t.output_path)
    assert t.status == "written" and "Fixed" in new.name and new.exists() and not old.exists()

    t = engine.send_to_review("vid00000001")
    assert t.status == "review" and new.exists()  # the file stays until you approve again


def test_regroup_lifts_old_singles_folder_songs_into_the_artist_folder(engine, settings):
    settings.auto_approve = 1.01
    engine.add_playlist(URL)
    engine.run()
    t = engine.state.get("vid00000002")
    t.status = "approved"
    t = engine.write(t)
    new = Path(t.output_path)
    # Put it where older versions filed it, then run the tidy-up.
    old = new.parent / "Singles" / new.name
    old.parent.mkdir()
    new.rename(old)
    t.output_path = str(old)
    engine.state.save(t)
    assert engine.regroup() == 1
    assert Path(engine.state.get("vid00000002").output_path) == new
    assert new.exists() and not old.parent.exists()

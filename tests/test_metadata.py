from trackdigger.metadata import match
from trackdigger.metadata.sources import Candidate, musicbrainz, score


def test_musicbrainz_prefers_the_original_album_over_compilations(http):
    [c] = musicbrainz(http, "Mariya Takeuchi", "Plastic Love")
    assert c.album == "Variety"
    assert c.year == 1984
    assert c.track_no == 1
    assert c.cover_url == "https://coverartarchive.org/release-group/rg-1/front-500"
    assert c.duration == 7.4


def test_score_uses_duration_and_handles_swapped_titles():
    c = Candidate(source="x", artist="Mariya Takeuchi", title="Plastic Love", duration=300)
    assert score(c, "Mariya Takeuchi", "Plastic Love", 301) == 1.0
    assert score(c, "Mariya Takeuchi", "Plastic Love", 400) < 0.9
    assert score(c, "Plastic Love", "Mariya Takeuchi", None) >= 0.9


def test_chain_uses_musicbrainz_when_it_matches(http):
    r = match(http, "Mariya Takeuchi - Plastic Love (Official Audio)", duration=7.5)
    assert r.best.source == "musicbrainz"
    assert r.confidence >= 0.9
    assert r.best.album == "Variety"


def test_chain_falls_back_to_deezer_and_fills_track_number(http):
    r = match(http, "Some Band – Obscure Song [HD]", duration=7.5)
    assert r.best.source == "deezer"
    assert r.best.album == "Deep Cuts"
    assert r.best.track_no == 3
    assert r.best.year == 2001
    assert r.best.cover_url == "https://covers.test/deep.jpg"


def test_youtube_topic_hints_drive_the_query(http):
    r = match(
        http,
        "Plastic Love",
        channel="Mariya Takeuchi - Topic",
        hints={"artist": "Mariya Takeuchi", "title": "Plastic Love", "album": "Variety"},
    )
    assert r.parsed.artist == "Mariya Takeuchi"
    assert any(c.source == "youtube" for c in r.candidates)


def test_no_match_gives_zero_confidence(http):
    r = match(http, "Nobody - Nothing At All")
    assert r.best is None and r.confidence == 0


def test_responses_are_cached(http, tmp_path):
    match(http, "Mariya Takeuchi - Plastic Love")
    assert list((tmp_path / "http-cache").rglob("*.json"))


def test_release_types_are_recorded(http):
    [c] = musicbrainz(http, "Mariya Takeuchi", "Plastic Love")
    assert c.release_type == "album"

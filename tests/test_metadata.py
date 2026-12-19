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
    assert r.parsed.artist == "Mariya Takeuchi" and r.parsed.how == "hints"
    assert r.confidence == 1.0


def test_no_album_match_still_names_the_song_from_its_title(http):
    r = match(http, "Nobody - Nothing At All")
    assert r.best is None
    assert (r.artist, r.title) == ("Nobody", "Nothing At All")
    assert r.confidence == 0.9  # "Artist - Song" is clear enough to file as a single


def test_only_the_uploader_name_needs_review_unless_a_source_confirms(http):
    r = match(http, "Some obscure thing", channel="Bomba Dischi")
    assert r.artist == "Bomba Dischi" and r.confidence < 0.85
    r = match(http, "Plastic Love", channel="Mariya Takeuchi", duration=7.5)
    assert r.best.album == "Variety" and r.confidence == 1.0


def test_responses_are_cached(http, tmp_path):
    match(http, "Mariya Takeuchi - Plastic Love")
    assert list((tmp_path / "http-cache").rglob("*.json"))


def test_release_types_are_recorded(http):
    [c] = musicbrainz(http, "Mariya Takeuchi", "Plastic Love")
    assert c.release_type == "album"


# Real mix-ups from a first library run: the song in the video must keep its own name.


def _fixed(*cands):
    def source(http, artist, title):
        return [Candidate(**c) for c in cands]

    return (source,)


def test_a_karaoke_cover_is_never_taken_for_the_song(http):
    karaoke = dict(
        source="itunes",
        artist="Italian Hitmakers",
        title="Me so 'mbriacato [Stilo Alessandro Mannarino] [Karaoke Version]",
        album="Basi Musicale (Instrumental Karaoke Tracks) Vol. 4",
    )
    r = match(http, "Mannarino | Me so'mbriacato", "leavemusicofficial", source_fns=_fixed(karaoke))
    assert (r.artist, r.title) == ("Mannarino", "Me so'mbriacato")
    assert r.best is None


def test_another_artist_with_a_similar_name_is_rejected(http):
    other = dict(
        source="itunes", artist="Imaad Shah & Saba Azad", title="Calcutta Kiss", album="OST"
    )
    r = match(http, "Calcutta - Kiwi", "Bomba Dischi", source_fns=_fixed(other))
    assert (r.artist, r.title) == ("Calcutta", "Kiwi")
    assert r.best is None


def test_a_live_version_is_not_used_for_the_studio_song(http):
    live = dict(source="itunes", artist="Calcutta", title="Gaetano (Live)", album="Mainstream +")
    studio = dict(source="deezer", artist="Calcutta", title="Gaetano", album="Mainstream")
    r = match(http, "Calcutta - Gaetano", source_fns=_fixed(live, studio))
    assert r.title == "Gaetano" and r.best.album == "Mainstream"
    r = match(http, "Calcutta - Gaetano", source_fns=_fixed(live))
    assert r.title == "Gaetano" and r.best is None


def test_compilations_are_skipped(http):
    comp = dict(
        source="musicbrainz",
        artist="Calcutta",
        title="Pesto",
        album="Radio Italia Summer Hits 2018",
        release_type="compilation",
    )
    various = dict(
        source="itunes",
        artist="Calcutta",
        title="Pesto",
        album="Hits",
        album_artist="Various Artists",
    )
    real = dict(source="itunes", artist="Calcutta", title="Pesto", album="Evergreen", year=2018)
    r = match(http, "Calcutta - Pesto", source_fns=_fixed(comp, various))
    assert r.best is None and r.title == "Pesto"
    r = match(http, "Calcutta - Pesto", source_fns=_fixed(comp, various, real))
    assert r.best.album == "Evergreen"


def test_spelling_is_tidied_only_when_it_is_the_same_name(http):
    src = dict(
        source="itunes",
        artist="Calcutta",
        title="Oroscopo (feat. Takagi & Ketra)",
        album="Oroscopo",
    )
    r = match(http, "CALCUTTA - OROSCOPO (feat. Takagi & Ketra)", source_fns=_fixed(src))
    assert (r.artist, r.title) == ("Calcutta", "Oroscopo (feat. Takagi & Ketra)")


def test_italian_video_labels_and_dated_tv_brackets_are_dropped(http):
    r = match(http, "Calcutta - Frosinone (Video Ufficiale)", source_fns=())
    assert r.title == "Frosinone"
    r = match(http, "Al Bano & Romina Power - Felicità (Musikladen 11.03.1982)", source_fns=())
    assert (r.artist, r.title) == ("Al Bano & Romina Power", "Felicità")

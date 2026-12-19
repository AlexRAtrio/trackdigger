from trackdigger import audio

from .conftest import make_tone


def test_merge_cuts():
    assert audio.merge_cuts([[5, 6], [0, 1], [0.5, 2], [10, 10.01]], total=8) == [[0, 2], [5, 6]]
    assert audio.merge_cuts([[7, 20]], total=8) == [[7, 8]]
    assert audio.merge_cuts([[3, 1]]) == [[1, 3]]


def test_cut_filter():
    assert audio.cut_filter([]) is None
    f = audio.cut_filter([[0, 1.5], [4, 5]])
    assert f == "aselect='not(between(t\\,0\\,1.5)+between(t\\,4\\,5))',asetpts=N/SR/TB"


def test_edge_silence_is_detected(tmp_path):
    src = make_tone(tmp_path / "a.m4a", seconds=3, lead_silence=1.5, tail_silence=1.5)
    total = audio.duration(src)
    edges = audio.edge_silence(audio.detect_silence(src), total)
    assert len(edges) == 2
    assert edges[0][0] == 0 and 1.3 < edges[0][1] < 1.7
    assert edges[1][1] == round(total, 2)


def test_render_applies_cuts(tmp_path):
    src = make_tone(tmp_path / "a.m4a", seconds=6)
    full = audio.render_mp3(src, tmp_path / "full.mp3")
    cut = audio.render_mp3(src, tmp_path / "cut.mp3", cuts=[[0, 2], [4, 5]])
    assert abs(audio.duration(full) - 6) < 0.2
    assert abs(audio.duration(cut) - 3) < 0.2
    assert not list(tmp_path.glob("*.part.mp3"))

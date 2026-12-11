import pymupdf
import pytest

from app.agent.normalizer import normalize_analyzer
from app.retrieval.figure_retriever import rrf_fuse
from scripts.ingest_figures import _merge_rects


def test_rrf_rewards_agreement_between_signals():
    scores = rrf_fuse({"caption": ["a", "b", "c"], "image": ["b", "d", "a"]})
    ranked = sorted(scores, key=lambda k: -scores[k])
    # "b" is 2nd + 1st, "a" is 1st + 3rd -> both beat single-list hits.
    assert ranked[:2] == ["b", "a"]
    assert scores["d"] < scores["a"]
    assert scores["c"] == pytest.approx(1 / 63)


def test_rrf_single_list_preserves_order():
    scores = rrf_fuse({"caption": ["x", "y", "z"]})
    assert sorted(scores, key=lambda k: -scores[k]) == ["x", "y", "z"]


@pytest.mark.parametrize("query,expected", [
    ("how do I read a positive mono test", "MONO"),
    ("Sure-Vue result interpretation", "MONO"),
    ("monoclonal antibody reagents", None),          # no partial-word match
    ("hCG cassette procedure", "HCG"),
    ("AU680 reagent probe", "AU680"),
    ("the 5812 wash solution", "AU5812"),
    ("DxI 800 maintenance", "DXI800"),
    ("what is a cuvette", None),
])
def test_normalize_analyzer(query, expected):
    assert normalize_analyzer(query) == expected


def test_merge_rects_joins_neighbours_only():
    rects = [(0, 0, 10, 10), (20, 0, 30, 10), (200, 200, 210, 210)]
    merged = sorted((tuple(r) for r in _merge_rects(rects, gap=12)), key=lambda r: r[0])
    assert merged == [(0, 0, 30, 10), (200, 200, 210, 210)]
    assert all(isinstance(r, tuple) for r in merged)
    assert isinstance(_merge_rects(rects, 12)[0], pymupdf.Rect)

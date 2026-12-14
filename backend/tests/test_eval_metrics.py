from eval import metrics as M


def test_first_hit_rank_matches_by_file_name():
    got = [("data/AU680-IFU.pdf", 10), ("data/AU680-IFU.pdf", 176)]
    assert M.first_hit_rank(got, [("AU680-IFU.pdf", 176)]) == 2
    assert M.first_hit_rank(got, [("5812IFU.pdf", 176)]) is None


def test_recall_and_mrr():
    ranks = [1, 3, None, 6]
    assert M.recall_at_k(ranks, 1) == 0.25
    assert M.recall_at_k(ranks, 5) == 0.5
    assert abs(M.mrr(ranks) - (1 + 1 / 3 + 1 / 6) / 4) < 1e-9
    assert M.recall_at_k([], 5) == 0.0


def test_first_id_rank():
    assert M.first_id_rank(["a", "b", "c"], ["c", "z"]) == 3
    assert M.first_id_rank(["a"], ["z"]) is None


def test_figure_ids_in_answer_deduplicated():
    ans = "![x](/figures/0123456789abcdef0123.jpg) and again ![y](/figures/0123456789abcdef0123.jpg)"
    assert M.figure_ids_in(ans) == ["0123456789abcdef0123"]


def test_cited_pages_ranges_and_forms():
    text = "Source: AU680 IFU, Page 176. Also pp. 0–2 and p. 9"
    assert M.cited_pages(text) == {176, 0, 1, 2, 9}


def test_percentile_and_agreement():
    assert M.percentile([1, 2, 3, 4], 0.5) == 2.5
    a = M.agreement([(5, 5), (4, 3), (2, 5)])
    assert a["n"] == 3 and abs(a["exact"] - 1 / 3) < 1e-9 and abs(a["within_1"] - 2 / 3) < 1e-9


def test_spearman():
    assert abs(M.spearman([1, 2, 3, 4], [10, 20, 30, 40]) - 1) < 1e-9
    assert abs(M.spearman([1, 2, 3, 4], [4, 3, 2, 1]) + 1) < 1e-9
    assert M.spearman([1, 1, 1], [1, 2, 3]) is None
    assert M.spearman([1, 2], [1, 2]) is None

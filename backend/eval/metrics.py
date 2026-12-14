"""Pure metric functions (unit-tested in tests/test_eval_metrics.py)."""
import re
from typing import Iterable, List, Optional, Sequence

FIGURE_ID_RE = re.compile(r"/figures/([0-9a-f]{20})\.jpg")
# "Page 176", "Pages 0-2", "p. 12", "pp. 0–1", "page: 5"
_PAGE_RE = re.compile(r"\b(?:pages?|pp?\.)\s*:?\s*(\d+)(?:\s*[-–]\s*(\d+))?", re.IGNORECASE)


def _doc(source: str | None) -> str:
    return (source or "").split("/")[-1].lower()


def first_hit_rank(retrieved: Sequence[tuple], expected: Sequence[tuple]) -> Optional[int]:
    """1-based rank of the first retrieved (source, page) that matches an expected one, else None.
    Sources compare by file name so 'data/X.pdf' and 'X.pdf' match."""
    want = {(_doc(s), p) for s, p in expected}
    for rank, (s, p) in enumerate(retrieved, 1):
        if (_doc(s), p) in want:
            return rank
    return None


def first_id_rank(retrieved_ids: Sequence[str], expected_ids: Iterable[str]) -> Optional[int]:
    want = set(expected_ids)
    for rank, fid in enumerate(retrieved_ids, 1):
        if fid in want:
            return rank
    return None


def recall_at_k(ranks: List[Optional[int]], k: int) -> float:
    return sum(1 for r in ranks if r is not None and r <= k) / len(ranks) if ranks else 0.0


def mrr(ranks: List[Optional[int]]) -> float:
    return sum(1.0 / r for r in ranks if r) / len(ranks) if ranks else 0.0


def percentile(values: List[float], q: float) -> float:
    if not values:
        return 0.0
    xs = sorted(values)
    idx = (len(xs) - 1) * q
    lo, hi = int(idx), min(int(idx) + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (idx - lo)


def figure_ids_in(text: str) -> List[str]:
    return list(dict.fromkeys(FIGURE_ID_RE.findall(text or "")))


def cited_pages(text: str) -> set:
    pages = set()
    for a, b in _PAGE_RE.findall(text or ""):
        lo = int(a)
        hi = int(b) if b else lo
        if hi - lo <= 20:
            pages.update(range(lo, hi + 1))
        else:
            pages.update({lo, hi})
    return pages


def agreement(pairs: List[tuple]) -> dict:
    """pairs of (judge_score, human_score) -> exact, within-1, mean absolute difference."""
    if not pairs:
        return {"n": 0, "exact": 0.0, "within_1": 0.0, "mae": 0.0}
    n = len(pairs)
    return {
        "n": n,
        "exact": sum(1 for j, h in pairs if j == h) / n,
        "within_1": sum(1 for j, h in pairs if abs(j - h) <= 1) / n,
        "mae": sum(abs(j - h) for j, h in pairs) / n,
    }


def spearman(xs: Sequence[float], ys: Sequence[float]) -> Optional[float]:
    """Spearman rank correlation (average ranks for ties). None if fewer than 3 points or no variance."""
    if len(xs) != len(ys) or len(xs) < 3:
        return None

    def ranks(v):
        order = sorted(range(len(v)), key=lambda i: v[i])
        r = [0.0] * len(v)
        i = 0
        while i < len(order):
            j = i
            while j + 1 < len(order) and v[order[j + 1]] == v[order[i]]:
                j += 1
            for k in range(i, j + 1):
                r[order[k]] = (i + j) / 2 + 1
            i = j + 1
        return r

    rx, ry = ranks(xs), ranks(ys)
    mx, my = sum(rx) / len(rx), sum(ry) / len(ry)
    cov = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    vx = sum((a - mx) ** 2 for a in rx) ** 0.5
    vy = sum((b - my) ** 2 for b in ry) ** 0.5
    return None if vx == 0 or vy == 0 else cov / (vx * vy)

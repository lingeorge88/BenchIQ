"""Figure retrieval over the `medical_figures` collection.

Two independent signals per figure, fused with Reciprocal Rank Fusion (RRF):
  - caption:  query -> gemini-embedding-001 (2048-d)   vs  caption_embedding  (text -> text)
  - image:    query -> multimodalembedding text encoder (1408-d) vs image_embedding (text -> pixels)
The caption signal is strong on names/codes the VLM read off the figure; the image signal
catches visual matches the caption missed. `mode` lets the evaluation ablate each one.
"""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import List
import json
import logging
import time

from google.cloud.firestore_v1.base_query import FieldFilter
from google.cloud.firestore_v1.base_vector_query import DistanceMeasure
from google.cloud.firestore_v1.vector import Vector

from app import config
from app.retrieval.legacy_retriever import _get_firestore_client, embed_query
from app.retrieval.multimodal import embed_text_multimodal

logger = logging.getLogger("medical_chat")

RRF_K = 60
LINKED_MIN_SIM = 0.60      # calibrated: relevant same-page figures scored 0.65-0.74, tangential ones <0.58
TEXT_LAYER_TYPES = {"table", "scanned_page"}
CANDIDATES_PER_SIGNAL = 10
_FIELDS = ["figure_id", "source", "page", "kind", "figure_type", "figure_label", "caption", "visible_text",
           "image_url"]


@dataclass
class FigureResult:
    figure_id: str
    source: str
    page: int | None
    caption: str
    image_url: str
    figure_type: str = ""
    figure_label: str = ""
    visible_text: str = ""
    score: float = 0.0          # fused RRF score (or 1 - cosine distance for single-signal modes)
    caption_rank: int | None = None
    image_rank: int | None = None


def _nearest(field: str, vector: List[float], k: int) -> List[dict]:
    col = _get_firestore_client().collection(config.FIRESTORE_FIGURES_COLLECTION)
    q = col.select(_FIELDS).find_nearest(
        vector_field=field,
        query_vector=Vector(vector),
        distance_measure=DistanceMeasure.COSINE,
        limit=k,
        distance_result_field="_distance",
    )
    return [d.to_dict() for d in q.stream(timeout=config.RETRIEVAL_TIMEOUT)]


def rrf_fuse(ranked_lists: dict[str, List[str]], k: int = RRF_K) -> dict[str, float]:
    """score(d) = sum over lists of 1 / (k + rank(d)), rank starting at 1."""
    scores: dict[str, float] = {}
    for ids in ranked_lists.values():
        for rank, fid in enumerate(ids, 1):
            scores[fid] = scores.get(fid, 0.0) + 1.0 / (k + rank)
    return scores


def _cos(a: List[float], b: List[float]) -> float:
    num = sum(x * y for x, y in zip(a, b))
    na = sum(x * x for x in a) ** 0.5
    nb = sum(y * y for y in b) ** 0.5
    return num / (na * nb) if na and nb else 0.0


class FigureRetriever:
    def figures_for_pages(self, pages: List[tuple], query_embedding: List[float], limit: int = 2,
                          min_sim: float = LINKED_MIN_SIM) -> List[FigureResult]:
        """Figures printed on the same (source, page) as retrieved text chunks, ranked by caption
        similarity to the query. Links text evidence to its figures without relying on the agent
        to call search_figures. Vector-drawn tables are skipped: their text is already in the chunk."""
        col = _get_firestore_client().collection(config.FIRESTORE_FIGURES_COLLECTION)
        by_source: dict[str, set] = {}
        for src, page in pages:
            if src and page is not None:
                by_source.setdefault(src, set()).add(page)
        rows = []
        for src, pset in by_source.items():
            q = (col.where(filter=FieldFilter("source", "==", src))
                    .where(filter=FieldFilter("page", "in", sorted(pset)[:10]))
                    .select(_FIELDS + ["caption_embedding"]))
            rows.extend(d.to_dict() for d in q.stream(timeout=config.RETRIEVAL_TIMEOUT))
        scored = []
        for r in rows:
            if r.get("kind") == "vector" and r.get("figure_type") in TEXT_LAYER_TYPES:
                continue
            sim = _cos(query_embedding, list(r["caption_embedding"]))
            if sim >= min_sim:
                scored.append((sim, r))
        scored.sort(key=lambda x: -x[0])
        return [FigureResult(figure_id=r["figure_id"], source=r.get("source", ""), page=r.get("page"),
                             caption=r.get("caption", ""), image_url=r.get("image_url", ""),
                             figure_type=r.get("figure_type", ""), figure_label=r.get("figure_label", ""),
                             visible_text=r.get("visible_text", ""), score=sim)
                for sim, r in scored[:limit]]

    def search_figures(self, query: str, top_k: int = 3, mode: str = "fused",
                       source_filter: str | None = None) -> List[FigureResult]:
        if mode not in ("caption", "image", "fused"):
            raise ValueError(f"unknown mode {mode}")
        t0 = time.time()
        k = CANDIDATES_PER_SIGNAL if mode == "fused" else max(top_k, CANDIDATES_PER_SIGNAL)

        jobs = {}
        with ThreadPoolExecutor(max_workers=2) as pool:
            if mode in ("caption", "fused"):
                jobs["caption"] = pool.submit(lambda: _nearest("caption_embedding", embed_query(query), k))
            if mode in ("image", "fused"):
                jobs["image"] = pool.submit(lambda: _nearest("image_embedding", embed_text_multimodal(query), k))
            hits = {}
            for name, fut in jobs.items():
                try:
                    hits[name] = fut.result()
                except Exception as e:  # one signal failing should not sink the other
                    logger.error(f"figure search ({name}) failed: {type(e).__name__}: {e}")
                    hits[name] = []

        docs = {}
        ranked = {}
        filtered = {}
        for name, rows in hits.items():
            if source_filter:
                rows = [r for r in rows if source_filter in (r.get("source") or "")] or rows
            filtered[name] = rows
            ranked[name] = [r["figure_id"] for r in rows]
            for r in rows:
                docs.setdefault(r["figure_id"], r)

        if mode == "fused":
            scores = rrf_fuse(ranked)
        else:
            scores = {r["figure_id"]: 1.0 - float(r.get("_distance", 1.0)) for r in filtered[mode]}

        order = sorted(scores, key=lambda fid: -scores[fid])[:top_k]
        results = []
        for fid in order:
            d = docs[fid]
            results.append(FigureResult(
                figure_id=fid,
                source=d.get("source", ""),
                page=d.get("page"),
                caption=d.get("caption", ""),
                image_url=d.get("image_url", ""),
                figure_type=d.get("figure_type", ""),
                figure_label=d.get("figure_label", ""),
                visible_text=d.get("visible_text", ""),
                score=float(scores[fid]),
                caption_rank=(ranked.get("caption", []).index(fid) + 1) if fid in ranked.get("caption", []) else None,
                image_rank=(ranked.get("image", []).index(fid) + 1) if fid in ranked.get("image", []) else None,
            ))

        logger.info(json.dumps({
            "stage": "figure_retrieval",
            "mode": mode,
            "caption_hits": len(hits.get("caption", [])),
            "image_hits": len(hits.get("image", [])),
            "returned": len(results),
            "total_ms": round((time.time() - t0) * 1000),
        }))
        return results

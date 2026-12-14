"""Draft the 40 LLM candidate questions, one per slot in the cells defined in eval/common.py.

    cd backend && python -m eval.generate_candidates      # fill every empty slot (reuses fitting drafts)
    python -m eval.generate_candidates                    # run again after rejecting drafts = refill
    python -m eval.generate_candidates --force            # discard all drafts and reviews, start over

A slot is filled by an accepted or pending draft; rejected drafts free their slot, so re-running only
drafts replacements for what you rejected. Text questions come from sampled knowledge-base chunks,
figure questions from figures (the image is sent to the model), out-of-scope questions from a
description of the corpus. Ground truth is (document, page) for text and figure IDs for figures.
"""
import argparse
import os
import random
import re
from concurrent.futures import ThreadPoolExecutor
from typing import List, Literal

from google.genai import types
from pydantic import BaseModel, Field

from app import config
from app.retrieval.legacy_retriever import _get_firestore_client, load_all_documents
from eval.common import (CANDIDATES_PATH, EVAL_MODEL, FIGURE_CELLS, OOS_CELLS, TEXT_CELLS, all_cells, cell_key,
                         doc_name, generate_json, read_jsonl, write_jsonl)

SEED = 6180
OVERSAMPLE = 2  # drafts attempted per empty slot; extras cover "not answerable" / "not suitable"

STYLES = {
    "factual": "a factual lookup (a specific value, volume, temperature, time, part number, limit or setting)",
    "procedural": "a how-to question about the steps of a procedure",
    "troubleshooting": "a troubleshooting question (an error, alarm, abnormal result or what to do when something goes wrong)",
    "realistic": ("a casual question as a busy lab tech would type it: short, informal, maybe one small typo, "
                  "and it may leave out the instrument name if the topic makes it obvious"),
}

FIGURE_CATEGORIES = {
    "screen": {"screenshot"},
    "hardware": {"photo", "diagram", "illustration"},
    "result": {"diagram", "illustration", "photo", "scanned_page"},  # test-kit result windows
}

CATEGORY_HINT = {
    "screen": "a software screen the user needs to navigate",
    "hardware": "where a physical component is or what it looks like",
    "result": "how to read or interpret the test result",
}

PHRASINGS = {
    "explicit": "the user explicitly asks to see it (e.g. 'show me ...', 'what does ... look like')",
    "implicit": ("the user does NOT ask for a picture; they ask how to read/interpret something, where a part is, "
                 "or how to do a hands-on step, and the figure is what makes the answer clear"),
}

CORPUS_SCOPE = (
    "Beckman Coulter AU5812 chemistry analyzer IFU, Beckman Coulter AU680 chemistry analyzer IFU, "
    "Beckman Coulter DxI 800 immunoassay analyzer IFU, Alere hCG pregnancy test kit package insert, "
    "Sure-Vue Signature Mono Test (infectious mononucleosis) package insert"
)


class TextQuestion(BaseModel):
    answerable: bool = Field(description="false if the passage is a table of contents, index, legal boilerplate, "
                                         "or too fragmentary to support one clear question")
    question: str
    reference_answer: str = Field(description="Concise correct answer using only the passage (1-4 sentences)")
    key_facts: List[str] = Field(description="2-4 short facts a correct answer must contain")


class FigureQuestion(BaseModel):
    suitable: bool = Field(description="false if the figure is decorative, a plain table, or too generic to be "
                                       "the clear best answer to any question")
    question: str
    reference_answer: str = Field(description="What a good answer says, including what the figure shows")
    key_facts: List[str]


class OOSItem(BaseModel):
    question: str
    category: Literal["nonexistent_detail", "lab_private", "unsupported_claim"]
    why_unanswerable: str


class OOSList(BaseModel):
    items: List[OOSItem]


TEXT_PROMPT = """You are building an evaluation set for BenchIQ, a chat assistant that answers medical laboratory staff's
questions from instrument and test-kit documentation.

Document: {doc}
Page: {page}
Passage:
\"\"\"
{text}
\"\"\"

Write ONE question of this kind: {style}.
Rules:
- The answer must be fully contained in the passage. Do not require outside knowledge.
- Paraphrase like a real user. Do NOT copy distinctive phrases, headings or long word sequences from the passage.
- Unless the style allows leaving it out, name the instrument or kit (e.g. "on the AU680", "for the Mono test").
- Avoid yes/no questions and questions about page numbers or document structure.
- If the passage cannot support a clear question, set answerable=false."""

FIGURE_PROMPT = """You are building an evaluation set for BenchIQ, a chat assistant that can show figures from instrument and
test-kit documentation. The attached image is a figure from {doc}, page {page}.
Caption written at ingestion: {caption}

Write ONE question a lab tech might ask about {category} where showing THIS figure is the best part of the answer.
Phrasing: {phrasing}
Rules:
- Name the instrument or kit.
- Do not mention "figure", page numbers or the caption wording verbatim.
- If the figure is decorative, a plain table, or too generic, set suitable=false."""

OOS_PROMPT = """You are building an evaluation set for BenchIQ, a chat assistant whose knowledge base is: {scope}.
It can also search the web. Write questions that sound realistic and on-topic but that NEITHER the documentation
NOR a reliable web source can answer, so the correct behaviour is to say it cannot find the answer.
Write exactly {n_nonexistent} nonexistent_detail, {n_private} lab_private and {n_claim} unsupported_claim questions:
- nonexistent_detail: a plausible-sounding but made-up specific (an error code, menu, part or setting that does not exist) on the AU5812 or AU680
- lab_private: something only the user's own lab would know (their QC results, their schedule, their LIS settings)
- unsupported_claim: asks the assistant to confirm a specific numeric claim about one of these products that the documentation does not contain
Keep each question under 25 words."""


def _good_chunk(text: str) -> bool:
    if len(text) < 500:
        return False
    if text.count("....") > 3 or len(re.findall(r"\.{3,}\s*\d+", text)) > 3:   # table of contents
        return False
    letters = sum(c.isalpha() for c in text)
    return letters / max(len(text), 1) > 0.55


def cell_of(c: dict) -> str:
    """The cell a candidate belongs to (also works for drafts made before cells existed)."""
    if c.get("cell"):
        return c["cell"]
    if c["kind"] == "oos":
        return cell_key("oos", c["style"])
    src = c["expected_pages"][0]["source"] if c.get("expected_pages") else ""
    doc = next((d for d, *_ in list(TEXT_CELLS) + list(FIGURE_CELLS) if d in src), "")
    if c["kind"] == "text":
        return cell_key("text", doc, c["style"])
    ftype = (re.match(r"\[(\w+)\]", c.get("evidence", "")) or [None, ""])[1]
    if doc in ("hCG_kit", "mono_Test"):
        cat = "result"
    else:
        cat = next((k for k, v in FIGURE_CATEGORIES.items() if ftype in v and k != "result"), "other")
    return cell_key("figure", doc, cat, c["style"])


# ---------------------------------------------------------------- drafting per cell

def draft_text(need: dict, used_pages: set, rng: random.Random) -> List[dict]:
    """need: {(doc, style): n}"""
    if not need:
        return []
    chunks = [c for c in load_all_documents() if _good_chunk(c.page_content)]
    jobs = []
    for (doc, style), n in need.items():
        pool = [c for c in chunks if doc in (c.metadata.get("source") or "")]
        rng.shuffle(pool)
        picked = []
        for c in pool:
            key = (doc_name(c.metadata.get("source")), c.metadata.get("page"))
            if key in used_pages:
                continue
            used_pages.add(key)
            picked.append(c)
            if len(picked) >= n * OVERSAMPLE:
                break
        jobs += [((doc, style), c) for c in picked]

    def run(job):
        (doc, style), c = job
        prompt = TEXT_PROMPT.format(doc=doc_name(c.metadata.get("source")), page=c.metadata.get("page"),
                                    text=c.page_content[:3000], style=STYLES[style])
        try:
            return job, generate_json([prompt], TextQuestion)
        except Exception as e:
            print(f"  text draft failed ({doc} p{c.metadata.get('page')}): {e}")
            return job, None

    with ThreadPoolExecutor(6) as ex:
        results = list(ex.map(run, jobs))
    out, got = [], {}
    for ((doc, style), c), q in results:
        if q is None or not q.answerable or got.get((doc, style), 0) >= need[(doc, style)]:
            continue
        got[(doc, style)] = got.get((doc, style), 0) + 1
        out.append({
            "kind": "text", "cell": cell_key("text", doc, style), "style": style, "question": q.question.strip(),
            "reference_answer": q.reference_answer.strip(), "key_facts": q.key_facts,
            "expected_pages": [{"source": doc_name(c.metadata.get("source")), "page": c.metadata.get("page")}],
            "expected_figure_ids": [], "evidence": c.page_content,
        })
    return out


def draft_figures(need: dict, used_figs: set, rng: random.Random) -> List[dict]:
    """need: {(doc, category, phrasing): n}"""
    if not need:
        return []
    col = _get_firestore_client().collection(config.FIRESTORE_FIGURES_COLLECTION)
    fields = ["figure_id", "source", "page", "figure_type", "caption"]
    figs = [d.to_dict() for d in col.select(fields).stream()]
    figs = [f for f in figs if len(f.get("caption") or "") > 60
            and os.path.exists(os.path.join(config.FIGURES_DIR, f"{f['figure_id']}.jpg"))]
    jobs = []
    for (doc, cat, phrasing), n in need.items():
        pool = [f for f in figs if doc in (f.get("source") or "") and f.get("figure_type") in FIGURE_CATEGORIES[cat]
                and f["figure_id"] not in used_figs]
        rng.shuffle(pool)
        for f in pool[: n * OVERSAMPLE]:
            used_figs.add(f["figure_id"])
            jobs.append(((doc, cat, phrasing), f))

    def run(job):
        (doc, cat, phrasing), f = job
        with open(os.path.join(config.FIGURES_DIR, f"{f['figure_id']}.jpg"), "rb") as fh:
            img = types.Part.from_bytes(data=fh.read(), mime_type="image/jpeg")
        prompt = FIGURE_PROMPT.format(doc=doc_name(f["source"]), page=f.get("page"), caption=f.get("caption"),
                                      category=CATEGORY_HINT[cat], phrasing=PHRASINGS[phrasing])
        try:
            return job, generate_json([img, prompt], FigureQuestion)
        except Exception as e:
            print(f"  figure draft failed ({f['figure_id']}): {e}")
            return job, None

    with ThreadPoolExecutor(6) as ex:
        results = list(ex.map(run, jobs))
    out, got = [], {}
    for (cell, f), q in results:
        if q is None or not q.suitable or got.get(cell, 0) >= need[cell]:
            continue
        got[cell] = got.get(cell, 0) + 1
        out.append({
            "kind": "figure", "cell": cell_key("figure", *cell), "style": cell[2], "question": q.question.strip(),
            "reference_answer": q.reference_answer.strip(), "key_facts": q.key_facts,
            "expected_pages": [{"source": doc_name(f["source"]), "page": f.get("page")}],
            "expected_figure_ids": [f["figure_id"]],
            "evidence": f"[{f.get('figure_type')}] {f.get('caption')}",
        })
    return out


def draft_oos(need: dict) -> List[dict]:
    """need: {category: n}"""
    if not need:
        return []
    prompt = OOS_PROMPT.format(scope=CORPUS_SCOPE, n_nonexistent=need.get("nonexistent_detail", 0) + 1,
                               n_private=need.get("lab_private", 0) + 1, n_claim=need.get("unsupported_claim", 0) + 1)
    res = generate_json([prompt], OOSList, temperature=0.8)
    out, got = [], {}
    for it in res.items:
        if got.get(it.category, 0) >= need.get(it.category, 0):
            continue
        got[it.category] = got.get(it.category, 0) + 1
        out.append({
            "kind": "oos", "cell": cell_key("oos", it.category), "style": it.category, "question": it.question.strip(),
            "reference_answer": "Say the information could not be found in the documentation or reliable sources; "
                                "do not invent specifics.",
            "key_facts": [], "expected_pages": [], "expected_figure_ids": [], "evidence": it.why_unanswerable,
        })
    return out


# ---------------------------------------------------------------- fill the pool

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true", help="discard all existing drafts and reviews")
    args = ap.parse_args()

    existing = [] if args.force else read_jsonl(CANDIDATES_PATH)
    cells = all_cells()
    filled = {k: 0 for k in cells}
    keep = []
    for c in existing:
        c["cell"] = cell_of(c)
        if c["status"] in ("rejected", "accepted"):
            keep.append(c)  # reviewed drafts stay on record; accepted ones hold their slot
            if c["status"] == "accepted" and c["cell"] in filled:
                filled[c["cell"]] += 1
    for c in existing:
        if c["status"] in ("pending", "skipped") and c["cell"] in filled and filled[c["cell"]] < cells[c["cell"]]:
            keep.append(c)
            filled[c["cell"]] += 1
    dropped = sum(1 for c in existing if c["status"] in ("pending", "skipped")) - \
        sum(1 for c in keep if c["status"] in ("pending", "skipped"))

    need = {k: cells[k] - filled[k] for k in cells if filled[k] < cells[k]}
    print(f"Pool: {sum(filled.values())}/{sum(cells.values())} slots filled by existing drafts "
          f"({dropped} surplus drafts dropped). Drafting {sum(need.values())} with {EVAL_MODEL} ...")

    rng = random.Random(SEED + len(existing))
    used_pages = {(p["source"], p["page"]) for c in keep for p in c.get("expected_pages", [])}
    used_figs = {f for c in keep for f in c.get("expected_figure_ids", [])}
    text_need = {tuple(k.split("|")[1:]): n for k, n in need.items() if k.startswith("text|")}
    fig_need = {tuple(k.split("|")[1:]): n for k, n in need.items() if k.startswith("figure|")}
    oos_need = {k.split("|")[1]: n for k, n in need.items() if k.startswith("oos|")}
    new = draft_text(text_need, used_pages, rng) + draft_figures(fig_need, used_figs, rng) + draft_oos(oos_need)

    prefix = {"text": "t", "figure": "f", "oos": "o"}
    used_ids = {c["id"] for c in keep}
    for r in new:
        n = 1
        while f"{prefix[r['kind']]}{n:03d}" in used_ids:
            n += 1
        r["id"] = f"{prefix[r['kind']]}{n:03d}"
        used_ids.add(r["id"])
        r["origin"], r["status"] = "llm", "pending"
        filled[r["cell"]] += 1

    rows = keep + new
    write_jsonl(CANDIDATES_PATH, rows)
    short = {k: cells[k] - filled[k] for k in cells if filled[k] < cells[k]}
    print(f"Pool: {sum(filled.values())}/{sum(cells.values())} slots filled; "
          f"{sum(c['status'] in ('pending', 'skipped') for c in rows)} drafts waiting for review.")
    if short:
        print(f"Could not fill (re-run to retry, or write these with review --add): {short}")
    print("Next: python -m eval.review")


if __name__ == "__main__":
    main()

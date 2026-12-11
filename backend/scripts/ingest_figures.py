"""Multimodal figure ingestion. Run from the backend/ directory:

    python -m scripts.ingest_figures --source mono_Test.pdf --limit 5 --dry-run   # preview captions
    python -m scripts.ingest_figures --source mono_Test.pdf --source hCG_kit_Test.pdf
    python -m scripts.ingest_figures                                             # every PDF in data/

Pipeline per PDF page:
  1. Candidate extraction (PyMuPDF)
     - raster:    embedded bitmaps (photos, screenshots). Rendered from the page *clip* so callout
                  labels drawn on top of the bitmap are kept.
     - vector:    clusters of vector drawings (line-art diagrams, e.g. the mono kit procedure).
     - page_scan: a page that is basically one big image with no text layer (scanned brochure).
     Filters: tiny images, images repeated on >3 pages (logos/icons), duplicate pixels (SHA-256).
  2. VLM captioning (Gemini): image + nearby page text -> JSON {is_figure, figure_type, caption,
     visible_text, transcription}. The VLM also acts as a filter: logos, blank boxes and plain
     text tables come back with is_figure=false and are dropped.
  3. Two embeddings: caption text -> gemini-embedding-001 (2048-d), and pixels ->
     multimodalembedding@001 (1408-d, shared text/image space).
  4. Storage: Firestore `medical_figures` (keyed by image hash, so re-runs are idempotent) and a
     JPEG in backend/static/figures/ which FastAPI serves at /figures/<id>.jpg.
  5. Scanned pages have no text layer, so their VLM transcription is also written to the text
     collection `medical_chunks` (append-only) and the BM25 cache is rebuilt.
"""
import argparse
import hashlib
import io
import json
import os
import re
import sys
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.stdout.reconfigure(line_buffering=True)  # show progress live even when piped through grep/tee

from dotenv import load_dotenv

load_dotenv()

import pymupdf  # noqa: E402
from google import genai  # noqa: E402
from google.cloud.firestore_v1.vector import Vector  # noqa: E402
from google.genai import types  # noqa: E402
from pydantic import BaseModel, Field  # noqa: E402

from app import config  # noqa: E402
from app.retrieval.legacy_retriever import (  # noqa: E402
    _get_firestore_client,
    embed_texts,
    ingest_documents,
    load_all_documents,
    save_bm25_cache,
)
from app.retrieval.multimodal import embed_image  # noqa: E402

DATA_DIR = os.path.join(os.path.dirname(__file__), "..", "..", "data")
# IDs the VLM rejected (logos, text tables...). Remembered so re-runs don't pay to caption them again.
REJECTS_PATH = os.path.join(os.path.dirname(__file__), "..", "figure_rejects.json")


def load_rejects() -> set[str]:
    try:
        with open(REJECTS_PATH) as f:
            return set(json.load(f))
    except FileNotFoundError:
        return set()


def save_rejects(ids: set[str]):
    with open(REJECTS_PATH, "w") as f:
        json.dump(sorted(ids), f)

MIN_NATIVE_PX = 150          # raster: native pixel size on both sides
MIN_CLIP_PT = 72             # on-page size (points) on both sides (1 inch)
MAX_REPEAT_PAGES = 3         # a bitmap on more pages than this is a logo/header
MIN_VECTOR_W, MIN_VECTOR_H = 60, 60   # after merging neighbouring clusters
VECTOR_MERGE_GAP = 16                 # points; line-art figures are often many small disjoint clusters
SCAN_COVERAGE = 0.6          # one image covering >= 60% of the page...
SCAN_MAX_TEXT = 300          # ...and almost no text layer => scanned page
DISPLAY_MAX_PX = 1024        # stored JPEG for the UI
SCAN_DISPLAY_MAX_PX = 1400   # scans need more pixels to stay legible
VLM_MAX_PX = 1600            # what Gemini sees


class FigureAnnotation(BaseModel):
    is_figure: bool = Field(description="False for logos, decorative art, blank/near-empty boxes, page "
                                        "headers/banners, regulatory symbol strips, or plain text tables. True for diagrams, photos, screenshots, flowcharts, "
                                        "charts, labelled illustrations and scanned document pages.")
    figure_type: str = Field(description="One of: diagram, photo, screenshot, flowchart, chart, illustration, "
                                         "scanned_page, table, other")
    caption: str = Field(description="2-4 sentence technical description a lab technician could search for: what "
                                     "is shown, named components, the procedure step or result it illustrates.")
    visible_text: str = Field(description="Up to 30 of the most important labels, part names, error codes or "
                                          "headings readable in the image, separated by ' | ' (max ~400 characters). "
                                          "For tables or text-heavy screens list only headers and key codes, never "
                                          "every cell. Empty if none.")
    transcription: str = Field(description="Only when the extraction kind is page_scan: the full readable text "
                                           "in reading order. Otherwise empty.")


CAPTION_PROMPT = """You are indexing figures from medical laboratory documentation (analyzer IFU manuals and \
point-of-care test kit inserts) so technicians can find them by search.

Document: {source} (page {page_label})
Extraction kind: {kind}
Text printed near the figure on the page:
\"\"\"{nearby}\"\"\"

Describe the image. Be specific and technical; use the exact names, codes and labels that appear. Use the nearby \
text only to identify what the figure shows; do not describe text that is not in the image. Use \
figure_type=scanned_page and fill transcription ONLY if the extraction kind is page_scan."""


@dataclass
class Candidate:
    source: str            # "data/<file>.pdf", same convention as medical_chunks
    page: int              # 0-based, same convention as medical_chunks (PyPDFLoader)
    kind: str              # raster | vector | page_scan
    bbox: tuple
    vlm_png: bytes
    display_jpeg: bytes
    width: int
    height: int
    nearby_text: str
    figure_label: str
    figure_id: str = ""
    annotation: dict = field(default_factory=dict)


# ---------------------------------------------------------------- extraction

def _render(page, rect, max_px: int):
    long_side_pt = max(rect.width, rect.height)
    zoom = min(4.0, max(1.0, max_px / long_side_pt))
    pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), clip=rect, alpha=False)
    return pix


def _to_jpeg(pix, max_px: int) -> tuple[bytes, int, int]:
    from PIL import Image  # pillow ships with the aiplatform/vertex deps

    img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    img.thumbnail((max_px, max_px))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85, optimize=True)
    return buf.getvalue(), img.width, img.height


_FIG_LABEL = re.compile(r"\b(Fig(?:ure)?\.?\s*[A-Z]?\d+(?:[-.]\d+)*)", re.IGNORECASE)


def _nearby_text(page, rect, max_chars: int = 600) -> tuple[str, str]:
    blocks = [b for b in page.get_text("blocks") if b[6] == 0 and b[4].strip()]

    def dist(b):
        br = pymupdf.Rect(b[:4])
        dx = max(rect.x0 - br.x1, br.x0 - rect.x1, 0)
        dy = max(rect.y0 - br.y1, br.y0 - rect.y1, 0)
        return (dx * dx + dy * dy) ** 0.5

    nearest = sorted(blocks, key=dist)[:4]
    text = " ".join(re.sub(r"\s+", " ", b[4]).strip() for b in nearest)[:max_chars]
    label = ""
    for b in sorted(blocks, key=dist)[:6]:
        m = _FIG_LABEL.search(b[4])
        if m:
            label = m.group(1)
            break
    return text, label


def _overlap_ratio(a, b) -> float:
    inter = pymupdf.Rect(a) & pymupdf.Rect(b)
    if inter.is_empty:
        return 0.0
    return inter.get_area() / max(1e-6, min(pymupdf.Rect(a).get_area(), pymupdf.Rect(b).get_area()))


def _merge_rects(rects: list, gap: float) -> list:
    """Union rectangles whose gap-expanded boxes touch, until nothing changes."""
    rects = [pymupdf.Rect(r) for r in rects]
    changed = True
    while changed:
        changed = False
        out = []
        while rects:
            cur = rects.pop()
            grown = cur + (-gap, -gap, gap, gap)
            i = 0
            while i < len(rects):
                if grown.intersects(rects[i]):
                    cur |= rects.pop(i)
                    grown = cur + (-gap, -gap, gap, gap)
                    changed = True
                else:
                    i += 1
            out.append(cur)
        rects = out
    return rects


def extract_candidates(pdf_path: str) -> list[Candidate]:
    source = f"data/{os.path.basename(pdf_path)}"
    doc = pymupdf.open(pdf_path)

    xref_pages = Counter()
    for page in doc:
        for xref in {im[0] for im in page.get_images(full=True)}:
            xref_pages[xref] += 1

    out: list[Candidate] = []
    seen_hashes = set()

    def add(page, rect, kind):
        vlm_max = VLM_MAX_PX
        disp_max = SCAN_DISPLAY_MAX_PX if kind == "page_scan" else DISPLAY_MAX_PX
        pix = _render(page, rect, vlm_max)
        png = pix.tobytes("png")
        digest = hashlib.sha256(pix.samples).hexdigest()
        if digest in seen_hashes:
            return
        seen_hashes.add(digest)
        jpeg, w, h = _to_jpeg(pix, disp_max)
        nearby, label = _nearby_text(page, rect)
        out.append(Candidate(source=source, page=page.number, kind=kind, bbox=tuple(rect), vlm_png=png,
                             display_jpeg=jpeg, width=w, height=h, nearby_text=nearby, figure_label=label,
                             figure_id=digest[:20]))

    for page in doc:
        page_area = page.rect.get_area()
        text_len = len(page.get_text().strip())
        raster_rects = []

        for info in page.get_image_info(xrefs=True):
            xref = info.get("xref", 0)
            rect = pymupdf.Rect(info["bbox"]) & page.rect
            if rect.is_empty:
                continue
            if info["width"] < MIN_NATIVE_PX or info["height"] < MIN_NATIVE_PX:
                continue
            if rect.width < MIN_CLIP_PT or rect.height < MIN_CLIP_PT:
                continue
            if xref and xref_pages[xref] > MAX_REPEAT_PAGES:
                continue
            is_scan = rect.get_area() / page_area >= SCAN_COVERAGE and text_len <= SCAN_MAX_TEXT
            raster_rects.append(rect)
            add(page, rect, "page_scan" if is_scan else "raster")

        try:
            clusters = _merge_rects(page.cluster_drawings(), VECTOR_MERGE_GAP)
        except Exception:
            clusters = []
        for rect in clusters:
            rect = (pymupdf.Rect(rect) + (-6, -6, 6, 6)) & page.rect
            if rect.width < MIN_VECTOR_W or rect.height < MIN_VECTOR_H:
                continue
            if rect.get_area() / page_area > 0.9:   # page border / background frame
                continue
            if any(_overlap_ratio(rect, r) > 0.5 for r in raster_rects):
                continue
            add(page, rect, "vector")

    return out


# ---------------------------------------------------------------- VLM + embeddings

_genai = None
_genai_lock = threading.Lock()


def _client():
    # Created once under a lock: racing threads would otherwise build several clients and the
    # discarded ones get garbage-collected (closed) while still in use.
    global _genai
    with _genai_lock:
        if _genai is None:
            _genai = genai.Client(vertexai=True, project=config.GOOGLE_CLOUD_PROJECT,
                                  location=config.GOOGLE_CLOUD_LOCATION)
    return _genai


def _thinking(model: str):
    if model.startswith("gemini-3"):
        return types.ThinkingConfig(thinking_level="MINIMAL")  # thinking tokens bill as output
    if model.startswith("gemini-2.5-flash"):
        return types.ThinkingConfig(thinking_budget=0)
    return None


def annotate(c: Candidate, retries: int = 3) -> dict:
    prompt = CAPTION_PROMPT.format(source=os.path.basename(c.source), page_label=c.page + 1, kind=c.kind,
                                   nearby=c.nearby_text or "(none)")
    cfg = types.GenerateContentConfig(
        temperature=0.1,
        max_output_tokens=4096 if c.kind == "page_scan" else 2048,
        response_mime_type="application/json",
        response_schema=FigureAnnotation,
        thinking_config=_thinking(config.CAPTION_MODEL),
        # LOW resolution halves image tokens with no visible caption loss on diagrams; scanned pages
        # keep the default so small print stays legible for transcription.
        media_resolution=None if c.kind == "page_scan" else types.MediaResolution.MEDIA_RESOLUTION_LOW,
    )
    for attempt in range(retries):
        try:
            r = _client().models.generate_content(
                model=config.CAPTION_MODEL,
                contents=[types.Part.from_bytes(data=c.vlm_png, mime_type="image/png"), prompt],
                config=cfg,
            )
            parsed = r.parsed if r.parsed is not None else FigureAnnotation.model_validate_json(r.text)
            return parsed.model_dump()
        except Exception as e:
            if attempt == retries - 1:
                raise
            time.sleep(2 ** attempt * 2)
            print(f"    retry {attempt + 1} for {c.figure_id}: {type(e).__name__}: {e}")
    return {}


def caption_text_for_embedding(c: Candidate) -> str:
    a = c.annotation
    parts = [a.get("caption", "")]
    if c.figure_label:
        parts.insert(0, c.figure_label)
    if a.get("visible_text"):
        parts.append(f"Visible text: {a['visible_text']}")
    if c.kind == "page_scan" and a.get("transcription"):
        parts.append(a["transcription"][:1500])
    return "\n".join(p for p in parts if p)


# Vector-drawn tables are rendered from the PDF's own text layer, which the text pipeline already indexes;
# as "figures" they would only crowd real diagrams out of figure search.
TEXT_LAYER_TYPES = {"table", "scanned_page"}


def process(c: Candidate) -> Candidate | None:
    c.annotation = annotate(c)
    if not c.annotation.get("is_figure"):
        return None
    if c.kind == "vector" and c.annotation.get("figure_type") in TEXT_LAYER_TYPES:
        return None
    if c.kind != "page_scan":
        c.annotation["transcription"] = ""
    c.annotation["visible_text"] = (c.annotation.get("visible_text") or "")[:600]
    return c


# ---------------------------------------------------------------- storage

def existing_ids() -> set[str]:
    db = _get_firestore_client()
    return {d.id for d in db.collection(config.FIRESTORE_FIGURES_COLLECTION).select([]).stream()}


def store(figs: list[Candidate]):
    os.makedirs(config.FIGURES_DIR, exist_ok=True)
    db = _get_firestore_client()
    col = db.collection(config.FIRESTORE_FIGURES_COLLECTION)

    for i in range(0, len(figs), 20):
        batch = figs[i:i + 20]
        cap_vecs = embed_texts([caption_text_for_embedding(c) for c in batch])
        with ThreadPoolExecutor(max_workers=8) as pool:
            img_vecs = list(pool.map(lambda c: embed_image(c.display_jpeg), batch))

        fb = db.batch()
        for c, cap_vec, img_vec in zip(batch, cap_vecs, img_vecs):
            path = os.path.join(config.FIGURES_DIR, f"{c.figure_id}.jpg")
            with open(path, "wb") as f:
                f.write(c.display_jpeg)
            a = c.annotation
            fb.set(col.document(c.figure_id), {
                "figure_id": c.figure_id,
                "source": c.source,
                "page": c.page,
                "kind": c.kind,
                "figure_type": a.get("figure_type", ""),
                "figure_label": c.figure_label,
                "caption": a.get("caption", ""),
                "visible_text": a.get("visible_text", ""),
                "transcription": a.get("transcription", ""),
                "nearby_text": c.nearby_text,
                "image_url": f"{config.FIGURES_URL_PREFIX}/{c.figure_id}.jpg",
                "width": c.width,
                "height": c.height,
                "caption_model": config.CAPTION_MODEL,
                "caption_embedding": Vector(cap_vec),
                "image_embedding": Vector(img_vec),
            })
        fb.commit()
        print(f"  stored {min(i + 20, len(figs))}/{len(figs)} figures")


def index_scan_transcriptions(figs: list[Candidate]) -> int:
    """Scanned pages have no PDF text layer, so the text pipeline never saw them. Append their
    VLM transcription to medical_chunks (no clearing) and rebuild the BM25 cache."""
    from langchain.schema import Document
    from langchain.text_splitter import RecursiveCharacterTextSplitter

    docs = [
        Document(page_content=c.annotation["transcription"], metadata={"source": c.source, "page": c.page})
        for c in figs
        if c.kind == "page_scan" and len(c.annotation.get("transcription", "")) > 50
    ]
    if not docs:
        return 0
    splitter = RecursiveCharacterTextSplitter(chunk_size=1500, chunk_overlap=200,
                                              separators=["\n\n", "\n", ". ", " ", ""])
    chunks = splitter.split_documents(docs)
    n = ingest_documents(chunks)
    save_bm25_cache(load_all_documents())
    return n


# ---------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--source", action="append", help="PDF filename in data/ (repeatable). Default: all PDFs.")
    ap.add_argument("--limit", type=int, default=0, help="Max candidates per PDF (for quick previews).")
    ap.add_argument("--dry-run", action="store_true", help="Extract + caption only; print, write nothing.")
    ap.add_argument("--force", action="store_true", help="Re-caption figures already in Firestore.")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--no-scan-text", action="store_true", help="Don't add scanned-page transcriptions to "
                                                                "medical_chunks.")
    args = ap.parse_args()

    files = args.source or sorted(f for f in os.listdir(DATA_DIR) if f.lower().endswith(".pdf"))
    rejects = load_rejects()
    skip = set() if (args.force or args.dry_run) else existing_ids() | rejects
    if skip:
        print(f"{len(skip)} candidates already indexed or rejected; skipping them (use --force to redo).")

    all_figs: list[Candidate] = []
    for fname in files:
        path = os.path.join(DATA_DIR, fname)
        t0 = time.time()
        cands = [c for c in extract_candidates(path) if c.figure_id not in skip]
        if args.limit:
            cands = cands[: args.limit]
        kinds = Counter(c.kind for c in cands)
        print(f"\n== {fname}: {len(cands)} new candidates {dict(kinds)} ({time.time() - t0:.1f}s)")

        kept, dropped, failed = [], 0, 0
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            futs = {pool.submit(process, c): c for c in cands}
            for i, fut in enumerate(as_completed(futs), 1):
                c = futs[fut]
                try:
                    res = fut.result()
                except Exception as e:
                    failed += 1
                    print(f"  ! p{c.page + 1} {c.kind} failed: {type(e).__name__}: {e}")
                    continue
                if res is None:
                    dropped += 1
                    rejects.add(c.figure_id)
                else:
                    kept.append(res)
                if i % 25 == 0:
                    print(f"  captioned {i}/{len(cands)}")
        print(f"  kept {len(kept)}, dropped by VLM {dropped}, failed {failed}")

        if not args.dry_run:
            save_rejects(rejects)

        if args.dry_run:
            for c in kept:
                a = c.annotation
                print(f"\n  [{c.figure_id}] p{c.page + 1} {c.kind}/{a['figure_type']} {c.figure_label}")
                print(f"    caption: {a['caption']}")
                if a.get("visible_text"):
                    print(f"    visible: {a['visible_text'][:200]}")
                if a.get("transcription"):
                    print(f"    transcription: {a['transcription'][:300]}...")
            preview = os.path.join(os.path.dirname(__file__), "..", "..", ".figure_preview")
            os.makedirs(preview, exist_ok=True)
            for c in kept:
                with open(os.path.join(preview, f"{c.figure_id}.jpg"), "wb") as f:
                    f.write(c.display_jpeg)
            print(f"\n  preview images written to {os.path.abspath(preview)}")
        else:
            store(kept)
        all_figs.extend(kept)

    if not args.dry_run and not args.no_scan_text:
        n = index_scan_transcriptions(all_figs)
        if n:
            print(f"\nAppended {n} scanned-page transcription chunks to {config.FIRESTORE_CHUNKS_COLLECTION} "
                  f"and rebuilt the BM25 cache.")

    summary = Counter(c.annotation.get("figure_type") for c in all_figs)
    print(f"\nDone. {len(all_figs)} figures {'previewed' if args.dry_run else 'indexed'}: {json.dumps(summary)}")


if __name__ == "__main__":
    main()

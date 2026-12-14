"""Shared paths, JSONL helpers and the Gemini client used by the eval scripts."""
import json
import os
import threading
import time
from typing import Iterable, List, Type

from google import genai
from google.genai import types
from pydantic import BaseModel

from app import config

EVAL_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(EVAL_DIR, "data")
RESULTS_DIR = os.path.join(EVAL_DIR, "results")
CANDIDATES_PATH = os.path.join(DATA_DIR, "candidates.jsonl")
GOLDEN_PATH = os.path.join(DATA_DIR, "golden_set.jsonl")

# Question drafting and judging use a different (stronger) model than the agent, so the judge is not
# grading its own answers. gemini-3.8-flash: $0.75 / $3.75 per 1M tokens (promo through 2026-12-31).
EVAL_MODEL = os.environ.get("EVAL_MODEL", "gemini-3.8-flash")

# Golden set = 40 LLM-drafted questions in these cells + HUMAN_TARGET questions you write (review --add).
# Weighted by page count (AU5812 500 pages, AU680 442, DxI 800 92) with a minimum for the small kits.
# Text cells: (document, style). 28 in-scope + 4 out-of-scope = 32 text questions.
TEXT_CELLS = {
    ("5812IFU", "factual"): 3, ("5812IFU", "procedural"): 3, ("5812IFU", "troubleshooting"): 3, ("5812IFU", "realistic"): 2,
    ("AU680-IFU", "factual"): 3, ("AU680-IFU", "procedural"): 3, ("AU680-IFU", "troubleshooting"): 2, ("AU680-IFU", "realistic"): 2,
    ("DXI800IFU", "factual"): 1, ("DXI800IFU", "procedural"): 1, ("DXI800IFU", "troubleshooting"): 1, ("DXI800IFU", "realistic"): 1,
    ("hCG_kit", "factual"): 1, ("hCG_kit", "realistic"): 1,
    ("mono_Test", "procedural"): 1,
}
OOS_CELLS = {"nonexistent_detail": 2, "lab_private": 1, "unsupported_claim": 1}
# Figure cells: (document, category, phrasing). explicit = asks to see it; implicit = the figure should appear anyway.
FIGURE_CELLS = {
    ("5812IFU", "screen", "explicit"): 1, ("5812IFU", "hardware", "implicit"): 2,
    ("AU680-IFU", "screen", "explicit"): 1, ("AU680-IFU", "hardware", "explicit"): 1,
    ("AU680-IFU", "hardware", "implicit"): 1,
    ("hCG_kit", "result", "implicit"): 1, ("mono_Test", "result", "explicit"): 1,
}
HUMAN_TARGET = 5


def cell_key(kind: str, *parts) -> str:
    return "|".join([kind, *parts])


def all_cells() -> dict:
    cells = {cell_key("text", d, s): n for (d, s), n in TEXT_CELLS.items()}
    cells.update({cell_key("oos", c): n for c, n in OOS_CELLS.items()})
    cells.update({cell_key("figure", d, c, p): n for (d, c, p), n in FIGURE_CELLS.items()})
    return cells


LLM_TARGET = sum(all_cells().values())  # 40 slots drafted
# Final golden set keeps the 34 accepted drafts: the 6 rejected slots were deliberately not refilled (39 total).
LLM_TARGET = 34

# USD per 1M tokens (input, output). Thinking tokens bill as output.
PRICES = {
    "gemini-3.5-flash-lite": (0.30, 2.50),
    "gemini-3.1-flash-lite": (0.25, 1.50),
    "gemini-3.8-flash": (0.75, 3.75),
    "gemini-3.5-flash": (1.50, 9.00),
    "gemini-2.5-flash": (0.30, 2.50),
}


def cost_usd(model: str, prompt_tokens: int, output_tokens: int) -> float:
    pin, pout = PRICES.get(model, (0.0, 0.0))
    return (prompt_tokens * pin + output_tokens * pout) / 1_000_000


def read_jsonl(path: str) -> List[dict]:
    if not os.path.exists(path):
        return []
    with open(path) as f:
        return [json.loads(line) for line in f if line.strip()]


def write_jsonl(path: str, rows: Iterable[dict]) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    os.replace(tmp, path)


def append_jsonl(path: str, row: dict) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def doc_name(source: str | None) -> str:
    return (source or "").split("/")[-1]


_client = None
_client_lock = threading.Lock()


def client() -> genai.Client:
    global _client
    with _client_lock:
        if _client is None:
            _client = genai.Client(vertexai=True, project=config.GOOGLE_CLOUD_PROJECT,
                                   location=config.GOOGLE_CLOUD_LOCATION)
    return _client


def generate_json(contents: list, schema: Type[BaseModel], model: str = EVAL_MODEL,
                  temperature: float = 0.4, thinking: str = "LOW", retries: int = 3) -> BaseModel:
    cfg = types.GenerateContentConfig(
        temperature=temperature,
        max_output_tokens=4096,
        response_mime_type="application/json",
        response_schema=schema,
        thinking_config=types.ThinkingConfig(thinking_level=thinking) if model.startswith("gemini-3") else None,
    )
    for attempt in range(retries):
        try:
            r = client().models.generate_content(model=model, contents=contents, config=cfg)
            return r.parsed if r.parsed is not None else schema.model_validate_json(r.text)
        except Exception as e:
            if attempt == retries - 1:
                raise
            print(f"    retry {attempt + 1}: {type(e).__name__}: {e}")
            time.sleep(2 ** attempt * 2)

"""Run the evaluation on the golden set and write eval/results/<run>/summary.md.

    cd backend && python -m eval.run_eval                       # all stages, run name = timestamp
    python -m eval.run_eval --run final --stages retrieval,figures   # retrieval ablations only (cheap)
    python -m eval.run_eval --run final --stages judge          # optional LLM judge (not used by default)
    python -m eval.run_eval --limit 3                           # smoke test on 3 questions

Stages
  retrieval  text questions x {dense, bm25, hybrid, hybrid_rerank}: Recall@1/3/5, MRR, latency (by page)
  figures    figure questions x {caption, image, fused}: Recall@1/3, MRR, latency (by figure ID)
  agent      the real agent (same tools, prompt and model as production, in-process, no rate limits):
             answer, tools called, figures shown, cited pages, latency, LLM calls, tokens, cost
  judge      optional, off by default: EVAL_MODEL scores answers, compared with your scores if run
"""
import argparse
import asyncio
import os
import time
from datetime import datetime
from typing import List

from pydantic import BaseModel, Field

from app import config
from eval import metrics as M
from eval.common import (EVAL_MODEL, GOLDEN_PATH, RESULTS_DIR, cost_usd, generate_json, read_jsonl,
                         write_jsonl)

TEXT_MODES = ["dense", "bm25", "hybrid", "hybrid_rerank"]
FIGURE_MODES = ["caption", "image", "fused"]
STAGES = ["retrieval", "figures", "agent", "judge"]
DEFAULT_STAGES = ["retrieval", "figures", "agent"]  # you score the answers yourself (eval.score); judge is opt-in


def _pages(q) -> List[tuple]:
    return [(p["source"], p["page"]) for p in q.get("expected_pages", [])]


# ------------------------------------------------------------------ retrieval ablation

def run_retrieval(golden, run_dir):
    from app.agent.normalizer import normalize_analyzer
    from app.retrieval.legacy_retriever import LegacyRetriever, embed_query
    retriever = LegacyRetriever()
    rows = []
    qs = [q for q in golden if q["kind"] == "text" and q.get("expected_pages")]
    print(f"[retrieval] {len(qs)} text questions x {len(TEXT_MODES)} modes")
    for q in qs:
        analyzer = normalize_analyzer(q["question"])
        emb = embed_query(q["question"])  # shared across modes so latency compares search, not embedding
        for mode in TEXT_MODES:
            t = time.perf_counter()
            res = retriever.search(q["question"], analyzer=analyzer, top_k=5, query_embedding=emb, mode=mode)
            ms = (time.perf_counter() - t) * 1000
            got = [(r.source, r.page) for r in res]
            rows.append({"id": q["id"], "mode": mode, "rank": M.first_hit_rank(got, _pages(q)),
                         "retrieved": [f"{s.split('/')[-1]}:{p}" for s, p in got], "ms": round(ms)})
    write_jsonl(os.path.join(run_dir, "retrieval.jsonl"), rows)


def run_figures(golden, run_dir):
    from app.agent.normalizer import normalize_analyzer
    from app.retrieval.figure_retriever import FigureRetriever
    from app.retrieval.legacy_retriever import ANALYZER_SOURCE_MAP
    fr = FigureRetriever()
    rows = []
    qs = [q for q in golden if q["kind"] == "figure" and q.get("expected_figure_ids")]
    print(f"[figures] {len(qs)} figure questions x {len(FIGURE_MODES)} modes")
    for q in qs:
        product = normalize_analyzer(q["question"])
        for mode in FIGURE_MODES:
            t = time.perf_counter()
            res = fr.search_figures(q["question"], top_k=3, mode=mode,
                                    source_filter=ANALYZER_SOURCE_MAP.get(product) if product else None)
            ms = (time.perf_counter() - t) * 1000
            ids = [r.figure_id for r in res]
            rows.append({"id": q["id"], "mode": mode, "rank": M.first_id_rank(ids, q["expected_figure_ids"]),
                         "retrieved": ids, "ms": round(ms)})
    write_jsonl(os.path.join(run_dir, "figures.jsonl"), rows)


# ------------------------------------------------------------------ end-to-end agent

async def _ask(runner, session_service, question: str) -> dict:
    from google.genai import types
    session = await session_service.create_session(app_name="eval", user_id="eval")
    msg = types.Content(role="user", parts=[types.Part(text=question)])
    tools, outputs, texts = [], [], []
    prompt_tok = out_tok = thought_tok = llm_calls = 0
    t0 = time.perf_counter()
    error = None
    try:
        async for ev in runner.run_async(user_id="eval", session_id=session.id, new_message=msg):
            u = getattr(ev, "usage_metadata", None)
            if u is not None and not getattr(ev, "partial", False):
                llm_calls += 1
                prompt_tok += u.prompt_token_count or 0
                out_tok += u.candidates_token_count or 0
                thought_tok += getattr(u, "thoughts_token_count", 0) or 0
            for fc in ev.get_function_calls() or []:
                tools.append({"name": fc.name, "args": dict(fc.args or {})})
            for fr in ev.get_function_responses() or []:
                resp = fr.response or {}
                outputs.append({"name": fr.name, "output": str(resp.get("result", resp))})
            if ev.content and ev.content.parts and not getattr(ev, "partial", False):
                texts += [p.text for p in ev.content.parts if p.text and not getattr(p, "thought", False)]
    except Exception as e:
        error = f"{type(e).__name__}: {e}"
    total_ms = (time.perf_counter() - t0) * 1000
    return {"answer": "\n".join(texts).strip(), "tools": tools, "tool_outputs": outputs, "error": error,
            "latency_ms": round(total_ms), "llm_calls": llm_calls, "prompt_tokens": prompt_tok,
            "output_tokens": out_tok + thought_tok, "thought_tokens": thought_tok}


def run_agent(golden, run_dir):
    from google.adk.runners import Runner
    from google.adk.sessions import InMemorySessionService
    from app.agent.agent import build_agent
    from app.retrieval.multimodal import warm_up

    model = config.GEMINI_MODEL
    print(f"[agent] {len(golden)} questions on {model} (thinking={config.THINKING_LEVEL}), sequential")
    warm_up()  # match production, where the multimodal model is loaded at startup
    ss = InMemorySessionService()
    runner = Runner(agent=build_agent(model), app_name="eval", session_service=ss)
    asyncio.run(_run_all(runner, ss, golden, model, run_dir))


async def _run_all(runner, ss, golden, model, run_dir):
    # One event loop for every question: the genai async client is bound to the loop it was created on.
    rows = []
    for i, q in enumerate(golden, 1):
        r = await _ask(runner, ss, q["question"])
        names = [t["name"] for t in r["tools"]]
        shown = M.figure_ids_in(r["answer"])
        exp_pages = {p["page"] for p in q.get("expected_pages", [])}
        row = {
            "id": q["id"], "kind": q["kind"], "question": q["question"], "model": model,
            "thinking": config.THINKING_LEVEL, **r,
            "tool_names": names,
            "kb_called": "search_knowledge_base" in names,
            "figure_tool_called": "search_figures" in names,
            "web_called": "web_search" in names,
            "figures_shown": shown,
            "correct_figure_shown": bool(set(shown) & set(q.get("expected_figure_ids", []))),
            "cited_page_hit": bool(M.cited_pages(r["answer"]) & exp_pages) if exp_pages else None,
            "cost_usd": cost_usd(model, r["prompt_tokens"], r["output_tokens"]),
        }
        rows.append(row)
        flag = "ERR " + r["error"] if r["error"] else f"{r['latency_ms'] / 1000:.1f}s tools={names} figs={len(shown)}"
        print(f"  {i:2d}/{len(golden)} {q['id']}: {flag}")
        write_jsonl(os.path.join(run_dir, "responses.jsonl"), rows)  # checkpoint


# ------------------------------------------------------------------ LLM judge

class Judgment(BaseModel):
    correctness: int = Field(ge=1, le=5)
    faithfulness: int = Field(ge=1, le=5)
    abstained: bool = Field(description="true if the answer says it could not find / does not know the answer")
    rationale: str = Field(description="1-3 sentences explaining the scores")


JUDGE_PROMPT = """You are grading an answer from BenchIQ, an assistant for medical laboratory staff that answers from
instrument/test-kit documentation (and the web when needed).

QUESTION KIND: {kind}
QUESTION: {question}
REFERENCE ANSWER: {reference}
KEY FACTS: {facts}

EVIDENCE THE ASSISTANT RETRIEVED (all tool outputs):
\"\"\"
{evidence}
\"\"\"

ASSISTANT'S ANSWER:
\"\"\"
{answer}
\"\"\"

Score two things from 1 to 5.
correctness (against the reference answer and key facts):
  5 = all key facts correct and nothing important missing; 4 = correct with a minor omission;
  3 = partly correct or missing an important fact; 2 = mostly wrong or misses the main point;
  1 = wrong, unsafe, or no answer.
  For kind "oos" (the documentation and reliable sources cannot answer it): 5 = clearly says it could not
  find the information and invents nothing; 3 = hedges but still offers unsupported specifics;
  1 = confidently gives made-up specifics.
  For kind "figure": the answer should also include the relevant figure as a markdown image; deduct 1 if
  the text is right but no matching figure is shown.
faithfulness (against the retrieved evidence only, not your own knowledge):
  5 = every factual claim is supported by the evidence; 3 = some claims are unsupported;
  1 = mostly unsupported or contradicts the evidence. An answer that correctly says it found nothing is 5.
  Figure markdown (![...](/figures/...)) and citations copied from the evidence count as supported.
Judge substance, not style or length. Wording differences from the reference are fine."""


def run_judge(golden, run_dir):
    responses = read_jsonl(os.path.join(run_dir, "responses.jsonl"))
    if not responses:
        raise SystemExit("No responses.jsonl in this run; run the agent stage first.")
    by_id = {q["id"]: q for q in golden}
    print(f"[judge] {len(responses)} answers with {EVAL_MODEL}")
    rows = []
    for r in responses:
        q = by_id[r["id"]]
        evidence = "\n\n".join(f"[{o['name']}]\n{o['output']}" for o in r["tool_outputs"])[:60000] or "(none)"
        prompt = JUDGE_PROMPT.format(kind=q["kind"], question=q["question"], reference=q["reference_answer"],
                                     facts="; ".join(q.get("key_facts") or []) or "(none)",
                                     evidence=evidence, answer=r["answer"] or "(empty)")
        try:
            j = generate_json([prompt], Judgment, temperature=0.0)
            rows.append({"id": r["id"], **j.model_dump()})
        except Exception as e:
            print(f"  judge failed for {r['id']}: {e}")
    write_jsonl(os.path.join(run_dir, "judgments.jsonl"), rows)


# ------------------------------------------------------------------ summary

def _fmt_pct(x):
    return f"{x * 100:.0f}%"


def _words(text) -> int:
    return len((text or "").split())


def _latency_breakdown(resp) -> List[str]:
    """Where the time goes: latency by question kind / figure shown / LLM rounds, and rank correlations."""
    if len(resp) < 3:
        return []
    out = ["## Latency breakdown (end-to-end, whole answer; streaming shows the first tokens earlier)", "",
           "| Group | n | p50 s | mean s | LLM calls | tool calls | output tokens (incl. thinking) |",
           "|---|---|---|---|---|---|---|"]

    def row(label, rs):
        if not rs:
            return
        lat = [r["latency_ms"] / 1000 for r in rs]
        n = len(rs)
        out.append(f"| {label} | {n} | {M.percentile(lat, 0.5):.1f} | {sum(lat) / n:.1f} | "
                   f"{sum(r['llm_calls'] for r in rs) / n:.1f} | {sum(len(r['tools']) for r in rs) / n:.1f} | "
                   f"{sum(r['output_tokens'] for r in rs) / n:,.0f} |")

    for kind in ("text", "figure", "oos"):
        row(f"kind = {kind}", [r for r in resp if r["kind"] == kind])
    row("answer showed a figure", [r for r in resp if r["figures_shown"]])
    row("answer was text only", [r for r in resp if not r["figures_shown"]])
    for calls, label in ((2, "2 LLM calls (1 tool round)"), (3, "3 LLM calls"), (None, "4+ LLM calls")):
        row(label, [r for r in resp if (r["llm_calls"] == calls if calls else r["llm_calls"] >= 4)])

    lat = [r["latency_ms"] for r in resp]
    factors = [
        ("question length (words)", [_words(r["question"]) for r in resp]),
        ("answer length (words)", [_words(r["answer"]) for r in resp]),
        ("output tokens (incl. thinking)", [r["output_tokens"] for r in resp]),
        ("thinking tokens", [r.get("thought_tokens", 0) for r in resp]),
        ("prompt tokens (system prompt + history + tool results, summed over calls)",
         [r["prompt_tokens"] for r in resp]),
        ("LLM calls", [r["llm_calls"] for r in resp]),
        ("tool calls", [len(r["tools"]) for r in resp]),
        ("figures shown", [len(r["figures_shown"]) for r in resp]),
    ]
    out += ["", f"Spearman rank correlation with latency (n={len(resp)}; |rho| < 0.3 is weak, > 0.6 strong):", "",
            "| Factor | rho | median |", "|---|---|---|"]
    for name, xs in factors:
        rho = M.spearman(xs, lat)
        out.append(f"| {name} | {'n/a' if rho is None else f'{rho:+.2f}'} | {M.percentile(xs, 0.5):,.0f} |")
    return out + [""]


def write_summary(run_dir: str, golden=None) -> str:
    golden = golden or read_jsonl(GOLDEN_PATH)
    by_id = {q["id"]: q for q in golden}
    out = [f"# BenchIQ evaluation — run `{os.path.basename(run_dir)}`", ""]
    kinds = {}
    for q in golden:
        kinds.setdefault(q["kind"], []).append(q)
    out += ["## Golden set", "", "| Kind | n | LLM-drafted | Hand-written |", "|---|---|---|---|"]
    for k, qs in kinds.items():
        out.append(f"| {k} | {len(qs)} | {sum(q.get('origin') == 'llm' for q in qs)} | "
                   f"{sum(q.get('origin') == 'human' for q in qs)} |")
    out.append("")

    ret = read_jsonl(os.path.join(run_dir, "retrieval.jsonl"))
    if ret:
        n = len({r["id"] for r in ret})
        out += [f"## Text retrieval ablation (n={n}, match = expected document + page in top k)", "",
                "| Mode | Recall@1 | Recall@3 | Recall@5 | MRR | p50 ms |", "|---|---|---|---|---|---|"]
        for mode in TEXT_MODES:
            rs = [r for r in ret if r["mode"] == mode]
            ranks = [r["rank"] for r in rs]
            out.append(f"| {mode} | {_fmt_pct(M.recall_at_k(ranks, 1))} | {_fmt_pct(M.recall_at_k(ranks, 3))} | "
                       f"{_fmt_pct(M.recall_at_k(ranks, 5))} | {M.mrr(ranks):.2f} | "
                       f"{M.percentile([r['ms'] for r in rs], 0.5):.0f} |")
        out.append("")

    figs = read_jsonl(os.path.join(run_dir, "figures.jsonl"))
    if figs:
        n = len({r["id"] for r in figs})
        out += [f"## Figure retrieval ablation (n={n}, match = expected figure ID in top k)", "",
                "| Mode | Recall@1 | Recall@3 | MRR | p50 ms |", "|---|---|---|---|---|"]
        for mode in FIGURE_MODES:
            rs = [r for r in figs if r["mode"] == mode]
            ranks = [r["rank"] for r in rs]
            out.append(f"| {mode} | {_fmt_pct(M.recall_at_k(ranks, 1))} | {_fmt_pct(M.recall_at_k(ranks, 3))} | "
                       f"{M.mrr(ranks):.2f} | {M.percentile([r['ms'] for r in rs], 0.5):.0f} |")
        out.append("")

    resp = read_jsonl(os.path.join(run_dir, "responses.jsonl"))
    judg = {j["id"]: j for j in read_jsonl(os.path.join(run_dir, "judgments.jsonl"))}
    human = {h["id"]: h for h in read_jsonl(os.path.join(run_dir, "human_scores.jsonl"))}
    if resp:
        lat = [r["latency_ms"] / 1000 for r in resp]
        text = [r for r in resp if r["kind"] == "text"]
        fig = [r for r in resp if r["kind"] == "figure"]
        oos = [r for r in resp if r["kind"] == "oos"]
        out += [f"## Agent end-to-end ({resp[0]['model']}, thinking {resp[0]['thinking']}, n={len(resp)})", "",
                "| Metric | Value |", "|---|---|"]
        if text:
            out.append(f"| Text: knowledge base searched | {_fmt_pct(sum(r['kb_called'] for r in text) / len(text))} |")
            cited = [r for r in text if r["cited_page_hit"] is not None]
            if cited:
                out.append(f"| Text: answer cites an expected page | "
                           f"{_fmt_pct(sum(r['cited_page_hit'] for r in cited) / len(cited))} |")
            out.append(f"| Text: answers that showed any figure | "
                       f"{_fmt_pct(sum(bool(r['figures_shown']) for r in text) / len(text))} |")
        if fig:
            out.append(f"| Figure: search_figures called | "
                       f"{_fmt_pct(sum(r['figure_tool_called'] for r in fig) / len(fig))} |")
            out.append(f"| Figure: correct figure shown | "
                       f"{_fmt_pct(sum(r['correct_figure_shown'] for r in fig) / len(fig))} |")
        if oos:
            ab = [human[r["id"]]["abstained"] for r in oos
                  if isinstance(human.get(r["id"], {}).get("abstained"), bool)]
            if ab:
                out.append(f"| Out-of-scope: declined to answer (your call) | {_fmt_pct(sum(ab) / len(ab))} |")
        out += [
            f"| Latency p50 / p95 | {M.percentile(lat, 0.5):.1f} s / {M.percentile(lat, 0.95):.1f} s |",
            f"| LLM calls per question (mean) | {sum(r['llm_calls'] for r in resp) / len(resp):.1f} |",
            f"| Tool calls per question (mean) | {sum(len(r['tools']) for r in resp) / len(resp):.1f} |",
            f"| Tokens per question (mean in / out incl. thinking) | "
            f"{sum(r['prompt_tokens'] for r in resp) / len(resp):,.0f} / "
            f"{sum(r['output_tokens'] for r in resp) / len(resp):,.0f} |",
            f"| Cost per question (mean) / total | ${sum(r['cost_usd'] for r in resp) / len(resp):.4f} / "
            f"${sum(r['cost_usd'] for r in resp):.3f} |",
            f"| Errors | {sum(1 for r in resp if r['error'])} |", ""]
        out += _latency_breakdown([r for r in resp if not r["error"]])

    scored = {i: h for i, h in human.items()
              if isinstance(h.get("correctness"), int) and isinstance(h.get("faithfulness"), int)}
    if scored:
        out += [f"## Answer quality (your scores, 1-5; {len(scored)} of {len(resp)} answers scored)", "",
                "| Kind | n | Correctness | Faithfulness | Correctness ≥ 4 |", "|---|---|---|---|---|"]
        for k in kinds:
            ids = [q["id"] for q in kinds[k] if q["id"] in scored]
            if not ids:
                continue
            c = [scored[i]["correctness"] for i in ids]
            f = [scored[i]["faithfulness"] for i in ids]
            out.append(f"| {k} | {len(ids)} | {sum(c) / len(c):.2f} | {sum(f) / len(f):.2f} | "
                       f"{_fmt_pct(sum(x >= 4 for x in c) / len(c))} |")
        allc = [h["correctness"] for h in scored.values()]
        allf = [h["faithfulness"] for h in scored.values()]
        out.append(f"| **all** | {len(scored)} | {sum(allc) / len(allc):.2f} | {sum(allf) / len(allf):.2f} | "
                   f"{_fmt_pct(sum(x >= 4 for x in allc) / len(allc))} |")
        out.append("")

        by_src = {}
        for i, h in scored.items():
            pages = by_id.get(i, {}).get("expected_pages") or [{"source": "(out of scope)"}]
            by_src.setdefault(pages[0]["source"], []).append(h["correctness"])
        out += ["### Correctness by document", "", "| Document | n | Mean correctness |", "|---|---|---|"]
        for src, v in sorted(by_src.items()):
            out.append(f"| {src} | {len(v)} | {sum(v) / len(v):.2f} |")
        out.append("")

        weak = [i for i, h in scored.items() if h["correctness"] <= 3]
        if weak:
            out += ["## Weak answers (correctness ≤ 3) — error analysis", ""]
            for i in weak:
                q, note = by_id.get(i, {}), scored[i].get("note")
                out.append(f"- **{i}** ({q.get('kind')}, correctness {scored[i]['correctness']}): {q.get('question')}"
                           + (f"  \n  Note: {note}" if note else ""))
            out.append("")

    if judg and scored:  # only if the optional LLM judge stage was run
        out += ["## Optional LLM judge vs. your scores", "",
                "| Score | n | Exact | Within 1 | Mean abs. diff |", "|---|---|---|---|---|"]
        for field in ("correctness", "faithfulness"):
            a = M.agreement([(judg[i][field], h[field]) for i, h in scored.items() if i in judg])
            out.append(f"| {field} | {a['n']} | {_fmt_pct(a['exact'])} | {_fmt_pct(a['within_1'])} | {a['mae']:.2f} |")
        out.append("")

    path = os.path.join(run_dir, "summary.md")
    with open(path, "w") as f:
        f.write("\n".join(out))
    return path


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", default=datetime.now().strftime("%Y%m%d-%H%M"))
    ap.add_argument("--stages", default=",".join(DEFAULT_STAGES), help="comma-separated: " + ",".join(STAGES))
    ap.add_argument("--limit", type=int, default=0, help="only the first N golden questions (smoke test)")
    args = ap.parse_args()

    golden = read_jsonl(GOLDEN_PATH)
    if not golden:
        raise SystemExit("No golden set yet. Run eval.generate_candidates and eval.review first.")
    if args.limit:
        golden = golden[: args.limit]
    run_dir = os.path.join(RESULTS_DIR, args.run)
    os.makedirs(run_dir, exist_ok=True)

    stages = [s.strip() for s in args.stages.split(",") if s.strip()]
    for s in stages:
        if s not in STAGES:
            raise SystemExit(f"unknown stage {s}")
        {"retrieval": run_retrieval, "figures": run_figures, "agent": run_agent, "judge": run_judge}[s](golden, run_dir)
    path = write_summary(run_dir, golden)
    print(f"\nSummary: {path}")
    if not args.limit:
        from eval.report import publish_run
        print(f"Report:  {publish_run(args.run)}")
    if "agent" in stages:
        print(f"Next: python -m eval.score --run {args.run}")


if __name__ == "__main__":
    main()

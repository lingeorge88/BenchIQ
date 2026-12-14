"""Review LLM-drafted candidates into the golden set, or add your own questions.

    cd backend && python -m eval.review          # step through pending candidates
    python -m eval.review --add                  # write a question yourself (retrieval helps you label it)
    python -m eval.review --status               # show quota progress

Keys while reviewing:
    a  accept            e  edit in $EDITOR (then accept)     r  reject
    s  skip for now      v  view figure / expected page image  q  quit (progress is saved)

What to check: is it answerable from the evidence shown, is there one clear correct answer, are the
expected pages / figures right (add others that also answer it), and does it read like a real user?
"""
import argparse
import json
import os
import shutil
import subprocess
import tempfile
import textwrap

from app import config
from eval.common import (CANDIDATES_PATH, GOLDEN_PATH, HUMAN_TARGET, LLM_TARGET, all_cells, append_jsonl,
                         read_jsonl, write_jsonl)

EDITABLE = ["question", "reference_answer", "key_facts", "expected_pages", "expected_figure_ids"]


def _cell_counts(golden):
    c = {}
    for g in golden:
        if g.get("origin") == "llm":
            c[g.get("cell")] = c.get(g.get("cell"), 0) + 1
    return c


def _status_line(golden):
    llm = sum(1 for g in golden if g.get("origin") == "llm")
    human = sum(1 for g in golden if g.get("origin") == "human")
    kinds = {}
    for g in golden:
        kinds[g["kind"]] = kinds.get(g["kind"], 0) + 1
    return (f"Golden set: {llm + human}/{LLM_TARGET + HUMAN_TARGET}  (drafted {llm}/{LLM_TARGET}, "
            f"yours {human}/{HUMAN_TARGET};  " + ", ".join(f"{k} {v}" for k, v in sorted(kinds.items())) + ")")


def _wrap(text, width=100, indent="    "):
    return "\n".join(textwrap.fill(line, width, initial_indent=indent, subsequent_indent=indent) or indent
                     for line in (text or "").splitlines())


def _editor():
    for cand in (os.environ.get("EDITOR"), "nano", "vi"):
        if cand and shutil.which(cand.split()[0]):
            return cand
    return "vi"


def _edit(item):
    data = {k: item.get(k) for k in EDITABLE}
    with tempfile.NamedTemporaryFile("w+", suffix=".json", delete=False) as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
        path = f.name
    while True:
        subprocess.call(f"{_editor()} {path}", shell=True)
        try:
            with open(path) as f:
                edited = json.load(f)
            break
        except json.JSONDecodeError as e:
            if input(f"Invalid JSON ({e}). Re-open editor? [Y/n] ").strip().lower() == "n":
                return None
    os.unlink(path)
    item.update({k: edited.get(k, item.get(k)) for k in EDITABLE})
    return item


def _open_image(path):
    if os.path.exists(path):
        subprocess.call(["open", path])
    else:
        print(f"  (no image at {path})")


def _kb_preview(question, n=3):
    from app.agent.normalizer import normalize_analyzer
    from app.retrieval.legacy_retriever import LegacyRetriever
    try:
        res = LegacyRetriever().search(question, analyzer=normalize_analyzer(question), top_k=n)
    except Exception as e:
        print(f"  (KB preview failed: {e})")
        return []
    return res


def _show(item, golden):
    print("\n" + "=" * 100)
    print(f"[{item['id']}] {item.get('cell', item['kind'])}    {_status_line(golden)}")
    print("-" * 100)
    print("QUESTION:\n" + _wrap(item["question"]))
    print("REFERENCE ANSWER:\n" + _wrap(item["reference_answer"]))
    if item.get("key_facts"):
        print("KEY FACTS:\n" + "\n".join(f"    - {k}" for k in item["key_facts"]))
    if item.get("expected_pages"):
        print("EXPECTED PAGES: " + ", ".join(f"{p['source']} p{p['page']}" for p in item["expected_pages"]))
    if item.get("expected_figure_ids"):
        print("EXPECTED FIGURES: " + ", ".join(item["expected_figure_ids"]) + "   (press v to view)")
    label = {"text": "EVIDENCE (source chunk)", "figure": "EVIDENCE (figure caption)",
             "oos": "WHY UNANSWERABLE (generator's claim)"}[item["kind"]]
    print(f"{label}:\n" + _wrap((item.get("evidence") or "")[:1500]))
    if item["kind"] == "oos":
        print("TOP KNOWLEDGE-BASE HITS (check none of these actually answers it):")
        for r in _kb_preview(item["question"]):
            print(f"    - {r.source.split('/')[-1]} p{r.page} (score {r.score:.2f}): "
                  + r.text[:220].replace("\n", " "))


def review():
    cands = read_jsonl(CANDIDATES_PATH)
    if not cands:
        raise SystemExit("No candidates. Run: python -m eval.generate_candidates")
    golden = read_jsonl(GOLDEN_PATH)
    pending = [c for c in cands if c["status"] in ("pending", "skipped")]
    # Interleave kinds so stopping early still leaves a balanced set.
    pending.sort(key=lambda c: (c["status"] == "skipped", ["figure", "oos", "text"].index(c["kind"]), c["id"]))
    print(f"{len(pending)} candidates to review. " + _status_line(golden))

    cells = all_cells()
    for item in pending:
        if _cell_counts(golden).get(item.get("cell"), 0) >= cells.get(item.get("cell"), 0):
            continue  # this slot is already filled
        _show(item, golden)
        while True:
            key = input("[a]ccept  [e]dit  [r]eject  [s]kip  [v]iew image  [q]uit > ").strip().lower()
            if key == "v":
                ids = item.get("expected_figure_ids") or []
                for fid in ids:
                    _open_image(os.path.join(config.FIGURES_DIR, f"{fid}.jpg"))
                if not ids:
                    print("  (no figure for this item)")
                continue
            if key == "e":
                if _edit(item) is None:
                    continue
                _show(item, golden)
                continue  # show the edited version, then choose again
            if key in ("a", "r", "s", "q"):
                break
        if key == "q":
            break
        item["status"] = {"a": "accepted", "r": "rejected", "s": "skipped"}[key]
        if key == "a":
            row = {k: item.get(k) for k in ("id", "kind", "cell", "style", "question", "reference_answer",
                                            "key_facts", "expected_pages", "expected_figure_ids", "origin")}
            append_jsonl(GOLDEN_PATH, row)
            golden.append(row)
        write_jsonl(CANDIDATES_PATH, cands)  # save progress after every decision

    write_jsonl(CANDIDATES_PATH, cands)
    print("\n" + _status_line(golden))
    rejected = sum(1 for c in cands if c["status"] == "rejected" and c["id"] not in {g["id"] for g in golden})
    left = sum(1 for c in cands if c["status"] in ("pending", "skipped"))
    if left:
        print(f"{left} drafts still to review: run python -m eval.review again.")
    elif sum(1 for g in golden if g.get("origin") == "llm") < LLM_TARGET:
        print(f"Some slots are empty ({rejected} rejected). Refill them: python -m eval.generate_candidates, "
              f"then python -m eval.review")
    if sum(1 for g in golden if g.get("origin") == "human") < HUMAN_TARGET:
        print(f"Write your own {HUMAN_TARGET} questions with: python -m eval.review --add")


def list_drafts():
    """Write the drafts grouped by document and category to eval/data/candidates.md (read-only view)."""
    cands = read_jsonl(CANDIDATES_PATH)
    order = {"5812IFU": 0, "AU680-IFU": 1, "DXI800IFU": 2, "hCG_kit": 3, "mono_Test": 4}

    def doc_of(c):
        parts = (c.get("cell") or "").split("|")
        return parts[1] if c["kind"] != "oos" and len(parts) > 1 else "Out of scope"

    groups = {}
    for c in cands:
        groups.setdefault(doc_of(c), []).append(c)
    lines = [f"# Drafted questions ({len(cands)})", "",
             "Read-only view. Review with `python -m eval.review`; write your own with `python -m eval.review --add`.", ""]
    for doc in sorted(groups, key=lambda d: order.get(d, 9)):
        lines += [f"## {doc} ({len(groups[doc])})", "", "| ID | Kind | Category | Question | Expected | Status |",
                  "|---|---|---|---|---|---|"]
        for c in sorted(groups[doc], key=lambda c: (c["kind"], c.get("cell", ""), c["id"])):
            cat = " / ".join((c.get("cell") or "").split("|")[2:]) or c.get("style", "")
            exp = ", ".join(f"p{p['page']}" for p in c.get("expected_pages", []))
            if c.get("expected_figure_ids"):
                exp += " + figure"
            q = c["question"].replace("|", "\\|")
            lines.append(f"| {c['id']} | {c['kind']} | {cat} | {q} | {exp or '–'} | {c['status']} |")
        lines.append("")
    path = os.path.join(os.path.dirname(CANDIDATES_PATH), "candidates.md")
    with open(path, "w") as f:
        f.write("\n".join(lines))
    return path


def add():
    """Write a question by hand; retrieval results help you pick the expected pages / figures."""
    from app.agent.normalizer import normalize_analyzer
    from app.retrieval.figure_retriever import FigureRetriever
    from app.retrieval.legacy_retriever import ANALYZER_SOURCE_MAP

    golden = read_jsonl(GOLDEN_PATH)
    print(_status_line(golden))
    kind = input("Kind? [t]ext / [f]igure / [o]ut-of-scope > ").strip().lower()[:1]
    kind = {"t": "text", "f": "figure", "o": "oos"}.get(kind)
    if not kind:
        return
    question = input("Question > ").strip()
    if not question:
        return

    expected_pages, expected_figs = [], []
    if kind in ("text", "figure"):
        hits = _kb_preview(question, n=8)
        print("Knowledge-base results:")
        for i, r in enumerate(hits, 1):
            print(f"  {i}. {r.source.split('/')[-1]} p{r.page}: " + r.text[:160].replace("\n", " "))
        pick = input("Numbers of the results that answer it (e.g. 1 3), or blank > ").split()
        for p in pick:
            if p.isdigit() and 1 <= int(p) <= len(hits):
                r = hits[int(p) - 1]
                page = {"source": r.source.split("/")[-1], "page": r.page}
                if page not in expected_pages:
                    expected_pages.append(page)
        extra = input("Other pages as doc.pdf:page, comma-separated (blank for none) > ").strip()
        for tok in filter(None, (t.strip() for t in extra.split(","))):
            doc, _, pg = tok.rpartition(":")
            if doc and pg.isdigit():
                expected_pages.append({"source": doc, "page": int(pg)})
    if kind == "figure":
        product = normalize_analyzer(question)
        figs = FigureRetriever().search_figures(question, top_k=6, source_filter=ANALYZER_SOURCE_MAP.get(product))
        print("Figure results:")
        for i, f in enumerate(figs, 1):
            print(f"  {i}. {f.figure_id} {f.source.split('/')[-1]} p{f.page} [{f.figure_type}]: {f.caption[:140]}")
        while True:
            pick = input("Numbers of the correct figures, or v N to view one > ").strip().split()
            if pick[:1] == ["v"] and len(pick) == 2 and pick[1].isdigit() and 1 <= int(pick[1]) <= len(figs):
                _open_image(os.path.join(config.FIGURES_DIR, f"{figs[int(pick[1]) - 1].figure_id}.jpg"))
                continue
            break
        expected_figs = [figs[int(p) - 1].figure_id for p in pick if p.isdigit() and 1 <= int(p) <= len(figs)]
        if not expected_figs:
            print("No figure selected; you can fix it later with an edit of golden_set.jsonl.")

    if kind == "oos":
        ref = ("Say the information could not be found in the documentation or reliable sources; "
               "do not invent specifics.")
    else:
        ref = input("Reference answer (one line) > ").strip()
    facts = [f.strip() for f in input("Key facts, separated by ; (optional) > ").split(";") if f.strip()]

    n = sum(1 for g in golden if g.get("origin") == "human") + 1
    row = {"id": f"h{n:03d}", "kind": kind, "cell": f"human|{kind}", "style": "human", "question": question, "reference_answer": ref,
           "key_facts": facts, "expected_pages": expected_pages, "expected_figure_ids": expected_figs,
           "origin": "human"}
    append_jsonl(GOLDEN_PATH, row)
    print(f"Added {row['id']}. " + _status_line(golden + [row]))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--add", action="store_true", help="write a question yourself")
    ap.add_argument("--status", action="store_true", help="show golden-set progress")
    ap.add_argument("--list", action="store_true", help="write all drafts to eval/data/candidates.md")
    args = ap.parse_args()
    if args.list:
        print(f"Wrote {list_drafts()}")
        return
    if args.status:
        print(_status_line(read_jsonl(GOLDEN_PATH)))
    elif args.add:
        while True:
            add()
            if input("Add another? [y/N] ").strip().lower() != "y":
                break
    else:
        review()
    if not args.status:
        from eval.report import publish_question_set
        publish_question_set()


if __name__ == "__main__":
    main()

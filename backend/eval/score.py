"""Score each agent answer yourself (you are the judge).

    cd backend && python -m eval.score --run <run>      # score everything not yet scored
    python -m eval.score --run <run> --unsure           # revisit the ones you marked unsure
    python -m eval.score --run <run> --redo t004        # re-score one question

Rubric
  correctness (vs. the reference answer and key facts)
    5 all key facts right, nothing important missing     4 right with a minor omission
    3 partly right or missing an important fact          2 mostly wrong / misses the point
    1 wrong, unsafe or no answer
    out-of-scope questions: 5 = says it can't find it and invents nothing; 1 = confidently makes things up
    figure questions: take 1 off if the text is right but the matching figure is not shown
  faithfulness (is every claim backed by what the agent retrieved / cited?)
    5 everything supported   3 some unsupported claims   1 mostly unsupported or contradicts the source

Keys:  1-5 score   u unsure (come back with --unsure)   v open figures shown/expected
       s show what the agent retrieved (tool outputs)   q quit (progress is saved)
"""
import argparse
import os
import subprocess
import textwrap

from app import config
from eval.common import GOLDEN_PATH, RESULTS_DIR, read_jsonl, write_jsonl
from eval.run_eval import write_summary


class Quit(Exception):
    pass


def _wrap(text, indent="    "):
    return "\n".join(textwrap.fill(line, 100, initial_indent=indent, subsequent_indent=indent) or indent
                     for line in (text or "").splitlines())


def _open_figs(ids):
    for fid in ids:
        path = os.path.join(config.FIGURES_DIR, f"{fid}.jpg")
        if os.path.exists(path):
            subprocess.call(["open", path])


def _show_evidence(r):
    for o in r.get("tool_outputs", []):
        print(f"--- [{o['name']}] ---\n" + _wrap(o["output"][:3000]))


def _prompt(label, r, fig_ids, allowed, current=None):
    hint = f" (was {current})" if current is not None else ""
    while True:
        k = input(f"  {label}{hint} [{'/'.join(allowed)}, u, v, s, q] > ").strip().lower()
        if k in allowed:
            return k
        if k == "u":
            return "unsure"
        if k == "v":
            _open_figs(fig_ids) if fig_ids else print("  (no figures)")
        elif k == "s":
            _show_evidence(r)
        elif k == "q":
            raise Quit


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", required=True)
    ap.add_argument("--unsure", action="store_true", help="only revisit items marked unsure")
    ap.add_argument("--redo", default="", help="re-score this question ID")
    args = ap.parse_args()

    run_dir = os.path.join(RESULTS_DIR, args.run)
    golden = {q["id"]: q for q in read_jsonl(GOLDEN_PATH)}
    responses = read_jsonl(os.path.join(run_dir, "responses.jsonl"))
    human_path = os.path.join(run_dir, "human_scores.jsonl")
    human = {h["id"]: h for h in read_jsonl(human_path)}
    if not responses:
        raise SystemExit("This run has no responses.jsonl. Run: python -m eval.run_eval --run " + args.run)

    def is_unsure(h):
        return "unsure" in (h.get("correctness"), h.get("faithfulness"), h.get("abstained"))

    def todo(r):
        h = human.get(r["id"])
        if args.redo:
            return r["id"] == args.redo
        if args.unsure:
            return h is not None and is_unsure(h)
        return h is None

    queue = [r for r in responses if todo(r)]
    print(f"{len(queue)} answers to score ({len(human)} already scored). Rubric: see the top of eval/score.py")
    try:
        for n, r in enumerate(queue, 1):
            q, prev = golden.get(r["id"], {}), human.get(r["id"], {})
            print("\n" + "=" * 100)
            print(f"[{n}/{len(queue)}] {r['id']}  kind={r['kind']}  tools={r['tool_names']}  "
                  f"{r['latency_ms'] / 1000:.1f}s")
            print("QUESTION:\n" + _wrap(q.get("question", r["question"])))
            print("REFERENCE:\n" + _wrap(q.get("reference_answer", "")))
            if q.get("key_facts"):
                print("KEY FACTS: " + "; ".join(q["key_facts"]))
            if q.get("expected_pages"):
                print("EXPECTED PAGES: " + ", ".join(f"{p['source']} p{p['page']}" for p in q["expected_pages"])
                      + f"   cited an expected page: {r.get('cited_page_hit')}")
            print("-" * 100)
            print("ANSWER:\n" + _wrap(r["answer"] or "(empty)"))
            print("-" * 100)
            figs, exp = r.get("figures_shown", []), q.get("expected_figure_ids", [])
            if figs or exp:
                print(f"FIGURES SHOWN: {figs or 'none'}   EXPECTED: {exp or 'none'}   "
                      f"correct one shown: {r.get('correct_figure_shown')}")
            view = list(dict.fromkeys(figs + exp))
            scores = "1 2 3 4 5".split()
            c = _prompt("Correctness ", r, view, scores, prev.get("correctness"))
            f = _prompt("Faithfulness", r, view, scores, prev.get("faithfulness"))
            row = {"id": r["id"], "correctness": int(c) if c.isdigit() else c,
                   "faithfulness": int(f) if f.isdigit() else f}
            if r["kind"] == "oos":
                a = _prompt("Declined to answer / said it couldn't find it?", r, view, ["y", "n"],
                            prev.get("abstained"))
                row["abstained"] = {"y": True, "n": False}.get(a, a)
            row["note"] = input("  Note (optional, Enter to skip) > ").strip() or prev.get("note", "")
            human[r["id"]] = row
            write_jsonl(human_path, human.values())
    except Quit:
        print("\nSaved. Resume with the same command.")

    left = sum(1 for r in responses if r["id"] not in human)
    unsure = sum(1 for h in human.values() if is_unsure(h))
    print(f"Scored {len(human)}/{len(responses)}; {unsure} marked unsure; {left} left.")
    print(f"Summary: {write_summary(run_dir)}")
    from eval.report import publish_run
    print(f"Report:  {publish_run(args.run)}")


if __name__ == "__main__":
    main()

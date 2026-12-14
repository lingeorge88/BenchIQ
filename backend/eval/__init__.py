"""Offline evaluation for BenchIQ.

Workflow (run from backend/):
  1. python -m eval.generate_candidates   LLM drafts the 40 candidate questions -> eval/data/candidates.jsonl
  2. python -m eval.review                you accept / edit / reject them (and --add your own)
                                          -> eval/data/golden_set.jsonl (34 accepted drafts + 5 hand-written = 39 questions)
  3. python -m eval.run_eval --run <run>  retrieval ablations, figure ablations, agent answers
                                          -> eval/results/<run>/
  4. python -m eval.score --run <run>     you score every answer by hand -> summary.md, reports/eval/
"""

import os as _os

# Silence gRPC's harmless INFO line "Other threads are currently calling into gRPC, skipping fork() handlers",
# printed whenever a library spawns a subprocess while Firestore/Vertex gRPC channels are open. Must be set before
# grpc is imported, which is why it lives here (the package is imported before any eval module).
_os.environ.setdefault("GRPC_VERBOSITY", "ERROR")

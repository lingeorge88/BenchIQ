# BenchIQ evaluation — run `smoke`

## Golden set

| Kind | n | LLM-drafted | Hand-written |
|---|---|---|---|
| figure | 3 | 3 | 0 |

## Figure retrieval ablation (n=3, match = expected figure ID in top k)

| Mode | Recall@1 | Recall@3 | MRR | p50 ms |
|---|---|---|---|---|
| caption | 100% | 100% | 1.00 | 970 |
| image | 100% | 100% | 1.00 | 1314 |
| fused | 100% | 100% | 1.00 | 1266 |

## Agent end-to-end (gemini-3.5-flash-lite, thinking MEDIUM, n=3)

| Metric | Value |
|---|---|
| Figure: search_figures called | 100% |
| Figure: correct figure shown | 100% |
| Latency p50 / p95 | 8.5 s / 14.1 s |
| LLM calls per question (mean) | 2.7 |
| Tool calls per question (mean) | 2.7 |
| Tokens per question (mean in / out incl. thinking) | 11,677 / 998 |
| Cost per question (mean) / total | $0.0060 / $0.018 |
| Errors | 0 |

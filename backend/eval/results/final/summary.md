# BenchIQ evaluation — run `final`

## Golden set

| Kind | n | LLM-drafted | Hand-written |
|---|---|---|---|
| figure | 9 | 6 | 3 |
| oos | 4 | 4 | 0 |
| text | 26 | 24 | 2 |

## Text retrieval ablation (n=26, match = expected document + page in top k)

| Mode | Recall@1 | Recall@3 | Recall@5 | MRR | p50 ms |
|---|---|---|---|---|---|
| dense | 62% | 77% | 85% | 0.70 | 800 |
| bm25 | 31% | 35% | 38% | 0.33 | 4 |
| hybrid | 58% | 85% | 85% | 0.69 | 738 |
| hybrid_rerank | 54% | 73% | 77% | 0.64 | 926 |

## Figure retrieval ablation (n=9, match = expected figure ID in top k)

| Mode | Recall@1 | Recall@3 | MRR | p50 ms |
|---|---|---|---|---|
| caption | 67% | 89% | 0.76 | 848 |
| image | 56% | 56% | 0.56 | 1171 |
| fused | 78% | 78% | 0.78 | 1066 |

## Agent end-to-end (gemini-3.5-flash-lite, thinking MEDIUM, n=39)

| Metric | Value |
|---|---|
| Text: knowledge base searched | 100% |
| Text: answer cites an expected page | 77% |
| Text: answers that showed any figure | 62% |
| Figure: search_figures called | 100% |
| Figure: correct figure shown | 89% |
| Out-of-scope: declined to answer (your call) | 75% |
| Latency p50 / p95 | 8.5 s / 19.9 s |
| LLM calls per question (mean) | 2.9 |
| Tool calls per question (mean) | 2.8 |
| Tokens per question (mean in / out incl. thinking) | 14,692 / 1,131 |
| Cost per question (mean) / total | $0.0072 / $0.282 |
| Errors | 0 |

## Latency breakdown (end-to-end, whole answer; streaming shows the first tokens earlier)

| Group | n | p50 s | mean s | LLM calls | tool calls | output tokens (incl. thinking) |
|---|---|---|---|---|---|---|
| kind = text | 26 | 8.2 | 9.2 | 2.5 | 2.4 | 1,004 |
| kind = figure | 9 | 10.4 | 13.8 | 3.6 | 3.6 | 1,604 |
| kind = oos | 4 | 12.3 | 13.3 | 4.5 | 4.2 | 889 |
| answer showed a figure | 26 | 8.5 | 10.8 | 2.8 | 2.8 | 1,233 |
| answer was text only | 13 | 7.5 | 10.5 | 3.2 | 2.9 | 927 |
| 2 LLM calls (1 tool round) | 27 | 7.9 | 7.9 | 2.0 | 1.9 | 993 |
| 3 LLM calls | 5 | 11.7 | 11.5 | 3.0 | 3.0 | 1,236 |
| 4+ LLM calls | 7 | 19.0 | 20.7 | 6.4 | 6.4 | 1,584 |

Spearman rank correlation with latency (n=39; |rho| < 0.3 is weak, > 0.6 strong):

| Factor | rho | median |
|---|---|---|
| question length (words) | +0.15 | 19 |
| answer length (words) | +0.51 | 198 |
| output tokens (incl. thinking) | +0.78 | 1,018 |
| thinking tokens | +0.69 | 616 |
| prompt tokens (system prompt + history + tool results, summed over calls) | +0.83 | 6,957 |
| LLM calls | +0.82 | 2 |
| tool calls | +0.86 | 2 |
| figures shown | +0.13 | 1 |

## Answer quality (your scores, 1-5; 39 of 39 answers scored)

| Kind | n | Correctness | Faithfulness | Correctness ≥ 4 |
|---|---|---|---|---|
| figure | 9 | 4.78 | 5.00 | 89% |
| oos | 4 | 5.00 | 5.00 | 100% |
| text | 26 | 4.81 | 4.96 | 92% |
| **all** | 39 | 4.82 | 4.97 | 92% |

### Correctness by document

| Document | n | Mean correctness |
|---|---|---|
| (out of scope) | 3 | 5.00 |
| 5812IFU.pdf | 11 | 4.82 |
| AU680-IFU.pdf | 12 | 5.00 |
| DXI800IFU.pdf | 5 | 5.00 |
| hCG_kit_Test.pdf | 5 | 4.60 |
| mono_Test.pdf | 3 | 4.00 |

## Weak answers (correctness ≤ 3) — error analysis

- **f008** (figure, correctness 3): How do I interpret the results of an Alere hCG Easy test, and what results are valid vs invalid?  
  Note: did not ask for whethere it's for the cassette or the easy kit
- **t009** (text, correctness 3): What actions should be taken according to laboratory procedure on the AU5800 when QC results are out of range or trigger a 6Q flag?  
  Note: should warn users about reporting patient results when qc fails
- **h004** (text, correctness 2): which quality control steps do i need to perform before performing a Mono kit test and how often do i perform it  
  Note: correct about internal controls but did not pick up external controls that the kit includes which is shown in the insert

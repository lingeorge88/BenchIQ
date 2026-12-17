# BenchIQ: viva voce preparation

Short answers (1–3 sentences) to the CS6180 interview rubric. File references point at the code that backs each answer.

## A. System Architecture and Internal Workflow

- **Explain the complete architecture of your system and the role of each major component.**
  A React 19 + MUI chat app talks to a FastAPI backend on Cloud Run. There, a Google ADK agent running Gemini 3.5 Flash-Lite decides which of four tools to call: `search_knowledge_base`, `search_figures`, `web_search` (Tavily) or `ask_clarification`. Retrieval runs over text chunks and captioned figures that were pre-indexed into Firestore, and chat sessions and rate limits are also kept in Firestore.

- **How does information flow from the user input to the final response?**
  The question is length-checked and rate-limited, then given to the ADK agent together with the session history loaded from Firestore. Gemini calls the search tools, usually text and figure search in parallel. The tools return cited passages and image markdown, and a second Gemini call writes the answer from that material. The tokens stream back over server-sent events and are rendered with `react-markdown`.

- **What are the main modules, functions, classes, and files in your implementation?**
  - Agent: `app/agent/agent.py` holds `build_agent` and the four tool functions, and `instructions.py` holds the system prompt.
  - Retrieval: `app/retrieval/legacy_retriever.py` (`LegacyRetriever`), `figure_retriever.py` (`FigureRetriever`) and `multimodal.py`.
  - API, sessions and rate limits: `app/api/chat.py` (`/chat/stream`), `app/sessions/firestore_session_service.py` (`FirestoreSessionService`) and `app/rate_limit/service.py`.
  - Offline pipelines: `scripts/ingest.py` and `scripts/ingest_figures.py`.
  - Evaluation: `eval/run_eval.py` and `eval/metrics.py`.
  - Frontend: `ChatContainer.js`, `ChatMessage.js` and `MessageInput.js`.

- **Which components did you implement yourself, and which were provided by external libraries or frameworks?**
  I wrote the tools, the hybrid retrieval logic (merge, analyzer filter, linked figures, RRF fusion), both ingestion pipelines, the Firestore session service, the layered rate limiter, the evaluation harness and the React UI. External pieces: Google ADK runs the agent loop; Gemini and Vertex AI provide generation, embeddings and reranking; LangChain provides the PDF loader, text splitter and BM25; PyMuPDF does image extraction; Firestore provides storage and vector search; Tavily provides web search.

- **How are the different components connected and how do they communicate?**
  The browser calls the backend over HTTPS, and answers stream back as server-sent events (status, tool_start, token, done). Inside the backend, ADK calls the tools as plain Python functions through Gemini function calling, and the tools reach Firestore, Vertex AI and Tavily through their Python SDKs. Everything ships as one Docker image on Cloud Run, which also serves the React build and the figure JPEGs at `/figures`.

## B. Model Selection and Internal Configuration

- **Which LLM, embedding model, vision model, or other AI models have you used, and why did you select them?**
  - Gemini 3.5 Flash-Lite is both the agent and the figure captioner. It is a low-cost model with reliable function calling, accepts images, and has a 1M-token context window.
  - gemini-embedding-001 (2048-d) embeds text and captions.
  - multimodalembedding@001 (1408-d) puts images and text in one shared vector space.
  - Vertex `semantic-ranker-512` reranks results.

  All of them live in one GCP project behind one set of credentials, and the measured cost is about $0.007 per question. Firestore, Cloud Run, Secret Manager and Tavily all run inside their free tiers at our traffic (see the table at the end).

- **Are you using a local model or a cloud-hosted model? How is it loaded and executed?**
  All models are cloud-hosted on Vertex AI and called through the `google-genai` and `vertexai` SDKs with Application Default Credentials, so nothing is loaded locally. ADK builds the `LlmAgent` once at startup, and each request runs it through a `Runner` in streaming mode (`RunConfig(streaming_mode=SSE)`). The embedding clients are warmed up at startup to avoid a slow first request.

- **What are the relevant model parameters and configurations used in your implementation?**
  - Agent: thinking level `MEDIUM`. It gave more reliable multi-tool routing than LOW and stayed faster than HIGH.
  - Chunking: 1,500 characters with 200 characters of overlap.
  - Text retrieval: top 20 dense results plus BM25, reranked to the top 5.
  - Figure retrieval: fused with RRF at k = 60, top 3.
  - Linked figures: attached when cosine similarity is at least 0.60.
  - Limits and timeouts: messages capped at 2,000 characters; timeouts of 30 s for retrieval, 15 s for web search and 120 s for generation.

- **How are prompts constructed, formatted, and passed to the model?**
  A fixed system instruction (`instructions.py`) defines the tool-routing rules, the parallel-call rule, the format for citing and embedding figures, and when to abstain. ADK combines it with the session history, the user message and the tool schemas, which it builds from each function's signature and docstring. Tool results are returned as labelled text (source, page, image markdown), so the model can cite them directly.

- **How do you handle model responses, token limits, context windows, errors, and inference latency?**
  - Context stays small, about 14.7k input tokens per question, because tools return only 5 chunks or 3 figures, far below the 1M-token window.
  - Errors: a timeout returns HTTP 504 and any other failure returns 500, each with a request ID. If a tool fails, it returns an explanatory string so the agent can fall back to web search instead of crashing.
  - Latency: tokens stream as they are generated, tools run in parallel, and embeddings are warmed at startup. The result is p50 8.5 s and p95 19.9 s.

## C. Data Processing and Technical Pipeline

- **What data does your system use, and how is it collected, processed, stored, or transformed?**
  The knowledge base is five public manufacturer documents (AU5800 and AU680 chemistry analyzer manuals, the DxI manual, and the Mono and hCG kit inserts), 1,039 pages in total, downloaded once. They are processed offline into 1,491 text chunks and 633 captioned figures, which are stored in Firestore with their embeddings. The figure JPEGs ship inside the container.

- **How does your system handle input preprocessing and output postprocessing?**
  On input, the message is length-checked and rate-limited per session, per IP and globally. Analyzer names are normalised (for example "dxi" becomes DXI800) so retrieval can filter to the right manual. On output, tool results are formatted as cited markdown, and the frontend renders the text and inline figures with `react-markdown`. Images are stripped before text-to-speech.

- **What external tools, APIs, packages, and libraries are integrated into the project?**
  - Google: ADK, `google-genai`, Vertex AI (embeddings and ranking), Firestore, Cloud Run, Secret Manager.
  - Document processing: LangChain (`PyPDFLoader`, `RecursiveCharacterTextSplitter`, `BM25Retriever` over `rank_bm25`) and PyMuPDF.
  - Other services and frameworks: Tavily, FastAPI/uvicorn, Docker, React 19, MUI, `react-markdown`.

- **How are intermediate results transferred between different modules?**
  Retrievers return `SearchResult` and `FigureResult` dataclasses. The tools format these into strings for the agent, and ADK keeps the conversation as session events that are persisted to Firestore after each turn. The backend sends progress and tokens to the browser as typed SSE events.

- **What happens internally when an unexpected input or processing error occurs?**
  - Bad input: empty, oversized or rate-limited requests are rejected with clear 4xx responses.
  - Weak retrieval: if retrieval finds nothing, or the top rerank score is below 0.1, the tool returns "NO RESULTS FOUND" or "LOW RELEVANCE", and the agent falls back to web search or abstains.
  - Exceptions: these are logged with a request ID and surface to the user as an error message, not a crash.

## D. Questions Specific to Your Project Architecture

Depending on the technical approach used in your project, questions may include:

- **RAG-based systems: Document ingestion, preprocessing, chunking strategy, chunk size, overlap, embedding generation, vector database, similarity search, retrieval, context construction, and response generation.**
  - *Document ingestion and preprocessing:* PyPDF (through LangChain's `PyPDFLoader`) extracts each page's text with its page number, and that number travels with every chunk so answers can cite pages. Scanned pages have no text layer, so their transcription from the vision-language model (VLM) is fed back into the text index.
  - *Chunking strategy:* `RecursiveCharacterTextSplitter` splits on paragraph breaks first, then lines, sentences and words. This keeps procedure steps intact rather than cutting at fixed offsets.
  - *Chunk size and overlap:* chunks are at most 1,500 characters (about a few paragraphs) with 200 characters of overlap, so a sentence at a boundary appears whole in one chunk. Because pages are split one at a time, the average chunk is about 1,000 characters. The 1,491 chunks are mostly from the two large analyzer manuals.
  - *Embedding generation:* gemini-embedding-001 with `output_dimensionality=2048`. The model's default is 3,072 dimensions, and 2,048 is the largest size Firestore's vector index accepts.
  - *Vector database:* Firestore with a flat KNN vector index. It already held our sessions, so it added no new service, and at about 45 MB the whole index sits well inside the 1 GiB free tier.
  - *Similarity search:* Firestore `find_nearest` with cosine distance returns the 20 closest chunks. In parallel, an in-memory BM25 index (rebuilt from `bm25_cache.pkl`) returns keyword matches.
  - *Retrieval:* the dense and BM25 lists are merged and deduplicated, filtered to the analyzer the user named, and reranked by the Vertex semantic ranker to the top 5. Figures printed on the same pages are attached when their caption scores at least 0.60 cosine similarity with the question.
  - *Context construction:* each result is formatted as `[source, page]` plus text and any image markdown, and the tool returns the whole block to the agent as one string. A low-relevance warning is added when the top score is weak.
  - *Response generation:* Gemini writes the answer only from the tool output, cites document and page, copies the figure markdown verbatim, and abstains when the evidence is missing.

- **Fine-tuning projects: Base model selection, training dataset, preprocessing, training procedure, LoRA/QLoRA adapters, trainable parameters, hyperparameters, and evaluation.**
  Not applicable: BenchIQ uses retrieval and prompting with hosted models and does no fine-tuning.

- **AI agents: Agent architecture, planning, task decomposition, reasoning and action cycles, function calling, tool integration, memory, state management, and execution control.**
  - *Agent architecture:* a single ADK `LlmAgent` (Gemini 3.5 Flash-Lite) with four tools, one system instruction and thinking set to `MEDIUM`. There is no multi-agent hierarchy, because one agent with clear routing rules was enough for this task.
  - *Planning and task decomposition:* the model plans in its thinking step, for example "needs text steps and a figure", then calls `search_knowledge_base` and `search_figures` in the same step. For multi-part questions it can run a second round, capped by the prompt at 2 searches per tool.
  - *Reasoning and action cycles:* this is a ReAct-style loop. The model reasons, calls tools, reads the results and repeats until it can answer. 27 of 39 eval questions needed exactly one tool round (2 model calls).
  - *Function calling and tool integration:* each tool is a plain Python function. ADK turns its signature and docstring into a function declaration for Gemini, so the docstring works as prompt text. Tools return strings already labelled with source and page.
  - *Memory and state management:* a custom `FirestoreSessionService` (a subclass of ADK's `BaseSessionService`) persists each turn's events. That lets follow-up questions like "how long do I wait before reading it?" resolve "it" from earlier turns. The prompt still requires a fresh search for every question.
  - *Execution control:* the prompt caps searches per question, the backend sets hard timeouts, and rate limits apply per session (5 per day), per IP and globally (300 per day). The low-relevance and no-results flags steer the agent to web search, a clarifying question, or an explicit "I couldn't find this".

- **Vision-language projects: Image preprocessing, vision encoders, visual representations, multimodal inputs, model integration, and output generation.**
  - *Image preprocessing:* PyMuPDF collects three kinds of candidates: embedded bitmaps, clusters of vector line art (merged when within 16 pt of each other), and pages that are one big scan. It drops images under 150 px or 1 inch, duplicates (by SHA-256) and logos that repeat on more than 3 pages, leaving 924 candidates. Images are downscaled to 1,600 px for the VLM and stored as JPEGs of at most 1,024 px (1,400 px for scans).
  - *Vision encoders:* Gemini's built-in vision encoder reads each figure for captioning, and `multimodalembedding@001` encodes the pixels into the same 1,408-dimension space as text. That shared space is what lets a typed question be matched directly against an image.
  - *Visual representations:* each figure is stored in two forms: a structured caption (`is_figure`, `figure_type`, caption, visible text labels), embedded with gemini-embedding-001, and a pixel embedding from the multimodal model.
  - *Multimodal inputs:* during ingestion, Gemini receives the image together with the nearby page text and the figure label, and returns JSON that matches a Pydantic schema. Using low media resolution kept the captioning cost to about $0.45 for all candidates, and non-figures were rejected, leaving 633.
  - *Model integration:* `search_figures` runs both signals, the caption embedding (text to text) and the multimodal embedding (text to image), and fuses the two rankings with RRF. `search_knowledge_base` also attaches figures from the same page as its text results.
  - *Output generation:* tools return `![caption](/figures/<id>.jpg)` with the source and page. The agent copies that markdown into its answer, and the React UI renders the image inline next to the cited text.

- **Other generative AI applications: Explain the specific algorithms, model architecture, system design, processing pipeline, and implementation decisions relevant to your project.**
  Key algorithm choices and why:
  - *Dense embeddings with cosine similarity:* this matches meaning, not wording, so "clean the probe" finds "probe maintenance". Cosine compares the direction of two vectors and ignores their length, which is the standard measure for text embeddings and is built into Firestore.
  - *BM25 (keyword ranking):* it scores documents by term frequency, weighted by inverse document frequency (rare terms count more) and normalised for length. It catches exact tokens that embeddings blur, such as error codes like `3Q`, `W2` and part numbers. It is free, runs in memory and needs no API call.
  - *Hybrid retrieval (dense + BM25):* each method covers the other's blind spots, meaning versus exact strings. Merging the candidate lists before reranking raises the chance that the right chunk is in the pool.
  - *Semantic reranker:* the Vertex ranker scores each question–passage pair together, which is more precise than comparing two independently computed vectors. It only runs on the roughly 20–40 merged candidates, which keeps cost and latency low.
  - *Reciprocal rank fusion (RRF, k = 60):* score = Σ 1/(60 + rank). It merges the caption and image rankings using only rank positions, so their different cosine scales never need calibrating. It needs no training, and k = 60 comes from Cormack et al. (SIGIR 2009). In our ablation it gave the best top-1 figure accuracy: 78%, versus 67% for captions alone and 56% for images alone.
  - *Linked figures (0.60 threshold):* figures are tied to text through the shared page and confirmed by caption similarity. So even a text-only search surfaces the right diagram. The threshold was set from observed scores: relevant figures scored 0.65–0.74, tangential ones below 0.58.
  - *Agentic routing instead of a fixed pipeline:* the agent can skip retrieval for greetings, call text and figure search in parallel, fall back to web search, or ask a clarifying question. A fixed RAG chain would run every step for every query.

## E. Evaluation, Reliability, and Limitations

- **How did you test and evaluate the system? What metrics or evaluation criteria did you use?**
  The golden set has 39 questions: 34 drafted by an LLM and then edited by me, and 5 written by hand. They cover 26 text, 9 figure and 4 out-of-scope questions. I hand-scored every answer myself for correctness and faithfulness on a 1–5 scale, with no LLM judge. I also measured:
  - retrieval recall and mean reciprocal rank (MRR) for each retrieval mode
  - whether the right figure was shown
  - whether the agent routed to the right tool
  - tool calls, tokens, latency and cost

  Results: correctness 4.82, faithfulness 4.97, right figure 89%, 3 of 3 unanswerable questions declined, p95 19.9 s, about $0.007 per question.

- **What are the major limitations of your current implementation?**
  The agent sometimes searches more than it needs to: 7 of 39 questions took 4 or more model calls, and the number of tool calls correlates with latency at ρ = 0.86. Image-only embeddings are the weakest figure signal, at 56% top-1. The corpus is only five documents, the system depends on the cloud, and 39 questions is a small evaluation set.

- **How does the system handle incorrect outputs, hallucinations, or unexpected inputs?**
  The prompt forces every documentation answer to come from a tool result with a document-and-page citation and forbids invented image URLs. It requires an explicit "I couldn't find this" instead of guessing, especially for safety-critical values. Low-relevance flags push the agent to web search or abstention, vague questions trigger `ask_clarification`, and malformed requests are rejected before they reach the model.

- **How would you improve the accuracy, performance, reliability, and scalability of your project?**
  - Accuracy: set the embedding `task_type` (`RETRIEVAL_DOCUMENT` / `RETRIEVAL_QUERY`), improve chart and diagram embeddings, and grow the evaluation set with more questions about codes.
  - Performance: add a lightweight router or tighter prompt rules to cut repeat searches.
  - Features: a local stack (open-weight model with a local vector store) for on-premises labs, and an admin page so users can upload their own SOPs.
  - Scale: Cloud Run already autoscales, and the in-memory BM25 index would move to a managed search index once the corpus grows.

- **What are the privacy, security, ethical, and responsible AI considerations for your application?**
  - Data: the knowledge base is public manuals only, and the app is not meant for patient data.
  - Security: the Tavily key lives in Secret Manager, and rate limits apply per session, per IP and globally.
  - Responsible use: every answer cites its page, so staff can verify it against the controlled document. The tool is a lookup aid, not a substitute for the official SOP or clinical judgment.
  - Privacy trade-off: sending lab documents to a cloud provider is the main concern, which is why a local stack is the top planned improvement.

## Appendix: cost and free-tier fit

Measured cost for the whole 39-question evaluation run was $0.28, and one-time ingestion cost under $1. The table shows how each service fits its free tier at our traffic, which is capped at 300 questions per day globally.

| Service | Free tier | Our usage |
|---|---|---|
| Firestore (Standard) | 1 GiB stored, 50k reads/day, 20k writes/day ([quotas](https://docs.cloud.google.com/firestore/quotas)) | About 45 MB of chunks, figures and vectors. A flat KNN query bills 1 read per 100 index entries plus 1 per returned document ([billing](https://firebase.google.com/docs/firestore/pricing)), so roughly 60–100 reads per question, which stays under 50k/day at the 300-question cap. |
| Cloud Run | 2M requests, 180k vCPU-s, 360k GiB-s per month, request-based billing ([pricing](https://cloud.google.com/run/pricing)) | Scales to zero. At about 8.5 s per answer, 180k vCPU-seconds covers roughly 20k one-vCPU questions a month. (`--min-instances=1` for the demo bills idle time, so revert it afterwards.) |
| Secret Manager | 6 active secret versions, 10k access operations per month ([pricing](https://cloud.google.com/secret-manager/pricing)) | 1 secret (the Tavily key), read at startup. |
| Tavily | 1,000 free credits per month; a basic search costs 1 credit ([docs](https://docs.tavily.com/documentation/api-credits)) | Used only when the knowledge base misses, so it was rare in the eval. |
| Gemini and Vertex embeddings | Pay-as-you-go on Vertex (new GCP accounts get trial credit) | About $0.007 per question measured. Ingestion embeddings came to about $0.12 and captions to about $0.45. |
| Vertex ranking API | Billed per 1,000 queries ([Vertex AI Search pricing](https://cloud.google.com/generative-ai-app-builder/pricing)) | One rank call per knowledge-base search: fractions of a cent per question. The exact current rate is not re-verified. |

References for methods: G. V. Cormack, C. L. A. Clarke, and S. Büttcher, "Reciprocal rank fusion outperforms Condorcet and individual rank learning methods," *Proc. ACM SIGIR*, 2009, pp. 758–759 ([doi:10.1145/1571941.1572114](https://www.doi.org/10.1145/1571941.1572114)). Firestore vector search: [docs](https://docs.cloud.google.com/firestore/docs/vector-search). Text embeddings: [docs](https://docs.cloud.google.com/vertex-ai/generative-ai/docs/embeddings/get-text-embeddings). Multimodal embeddings: [docs](https://docs.cloud.google.com/vertex-ai/generative-ai/docs/embeddings/get-multimodal-embeddings).

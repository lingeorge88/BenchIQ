from google.adk.agents import LlmAgent
from google.genai import types
from app.retrieval.legacy_retriever import LegacyRetriever, ANALYZER_SOURCE_MAP, embed_query
from app.retrieval.figure_retriever import FigureRetriever
from app.search.tavily_search import TavilySearch
from app.agent.instructions import AGENT_INSTRUCTION
from app.agent.normalizer import normalize_analyzer
from app import config
import logging

logger = logging.getLogger("medical_chat")

_retriever = LegacyRetriever()
_figure_retriever = FigureRetriever()
_web_search = TavilySearch()


def search_knowledge_base(query: str) -> str:
    """Search the medical analyzer IFU documentation knowledge base.

    Use this tool when the user asks about specific medical laboratory analyzers,
    their procedures, specifications, maintenance, calibration, reagents, or
    troubleshooting. This searches the embedded IFU (Instructions for Use)
    documents for the AU5812, AU680, and DXI800 analyzers and the Alere hCG and
    Sure-Vue Mono point-of-care test kits.

    Args:
        query: The search query about medical lab analyzer documentation.

    Returns:
        Relevant passages from the IFU documentation, or a message indicating
        no results were found (in which case you should use web_search).
    """
    try:
        analyzer = normalize_analyzer(query)
        query_embedding = embed_query(query)
        results = _retriever.search(query, analyzer=analyzer, top_k=5, query_embedding=query_embedding)
    except Exception as e:
        logger.error(f"Knowledge base search failed: {type(e).__name__}: {e}")
        return (
            "The knowledge base is temporarily unavailable. "
            "You should use web_search to find the answer from the web instead."
        )

    if not results:
        return (
            "NO RESULTS FOUND in the knowledge base for this query. "
            "You MUST now use web_search to find the answer from the web."
        )

    formatted = []
    for r in results:
        citation_parts = []
        if r.document_title:
            citation_parts.append(r.document_title)
        elif r.source:
            citation_parts.append(r.source)
        if r.section:
            citation_parts.append(f"Section: {r.section}")
        if r.page is not None:
            citation_parts.append(f"Page: {r.page}")
        citation = ", ".join(citation_parts) if citation_parts else "Unknown source"
        formatted.append(f"[{citation}]\n{r.text}")

    output = "\n\n---\n\n".join(formatted)

    # Figures printed on the same pages as the top passages ("figures linked to text").
    try:
        linked = _figure_retriever.figures_for_pages([(r.source, r.page) for r in results[:3]], query_embedding)
    except Exception as e:
        logger.warning(f"Linked-figure lookup failed: {type(e).__name__}: {e}")
        linked = []
    if linked:
        output += "\n\n---\n\nFIGURES ON THESE PAGES (show the one whose caption matches the question, using its exact image markdown):"
        output += "".join("\n\n" + _format_figure(i, r) for i, r in enumerate(linked, 1))

    if results[0].score < 0.1:
        output += (
            "\n\n⚠️ LOW RELEVANCE: These results may not answer the query well. "
            "Consider using web_search to supplement with web results."
        )

    return output


def _format_figure(i: int, r) -> str:
    doc = (r.source or "").split("/")[-1]
    page = f", Page: {r.page}" if r.page is not None else ""
    label = f" ({r.figure_label})" if r.figure_label else ""
    alt = (r.figure_label or r.caption.split(".")[0])[:80].replace("[", "").replace("]", "")
    return (
        f"Figure {i}{label} [{doc}{page}]\n"
        f"Image markdown: ![{alt}]({r.image_url})\n"
        f"Caption: {r.caption}"
        + (f"\nVisible text: {r.visible_text}" if r.visible_text else "")
    )


def search_figures(query: str) -> str:
    """Search the figures, diagrams, photos and illustrations extracted from the documentation.

    Use this tool when the user wants to SEE something or a visual would help: "show me",
    "diagram", "picture", "screen", "screenshot", "what does X look like", "where is X located",
    software screens for a procedure (e.g. shutdown, startup, calibration screens), component layouts,
    procedure step illustrations, and how to read/interpret a test result (positive, negative,
    invalid). Covers the AU5812, AU680 and DXI800 IFUs plus the Alere hCG and Sure-Vue Mono
    test kit documents. Can be combined with search_knowledge_base for text instructions.

    Args:
        query: A description of the figure to find, e.g. "AU680 reagent probe location" or
            "mono test positive result strip".

    Returns:
        Up to 3 matching figures, each with a markdown image tag, its source document and page,
        and a caption describing what the figure shows.
    """
    try:
        product = normalize_analyzer(query)
        results = _figure_retriever.search_figures(
            query, top_k=3, mode="fused", source_filter=ANALYZER_SOURCE_MAP.get(product) if product else None
        )
    except Exception as e:
        logger.error(f"Figure search failed: {type(e).__name__}: {e}")
        return "Figure search is temporarily unavailable. Answer from the text documentation instead."

    if not results:
        return "NO FIGURES FOUND for this query. Answer from the text documentation instead."

    formatted = [_format_figure(i, r) for i, r in enumerate(results, 1)]
    return (
        "\n\n---\n\n".join(formatted)
        + "\n\nOnly include figures whose caption actually matches the question; ignore the rest."
    )


def web_search(query: str) -> str:
    """Search the internet for information not found in the knowledge base.

    Use this tool when:
    - The knowledge base returned no results or low relevance results
    - The user asks about topics outside the IFU documentation
    - The user asks about FDA regulations, industry guidelines, best practices
    - The user asks about equipment comparisons or alternatives
    - You need current/recent information

    Args:
        query: The search query to find information on the web.

    Returns:
        Relevant information from web sources with URLs.
    """
    try:
        results = _web_search.search(query, max_results=5)
    except Exception as e:
        logger.error(f"Web search failed: {type(e).__name__}: {e}")
        return (
            "Web search is temporarily unavailable. "
            "Please answer based on knowledge base results if available, "
            "or let the user know that external sources could not be reached."
        )

    if not results:
        return "No web results found for this query."

    formatted = []
    for r in results:
        formatted.append(f"[{r.title}]({r.url})\n{r.content}")

    return "\n\n---\n\n".join(formatted)


def ask_clarification(question: str) -> str:
    """Ask the user a clarifying question when their query is too vague or ambiguous.

    Use this tool ONLY when the user's question is genuinely unclear, too broad,
    or could refer to multiple analyzers or procedures and you cannot determine
    what they need.

    Args:
        question: The clarifying question to ask the user.

    Returns:
        A signal that clarification is needed.
    """
    return f"I need a bit more information to help you: {question}"


def build_agent(model: str) -> LlmAgent:
    generate_content_config = None
    if model.startswith("gemini-3"):
        generate_content_config = types.GenerateContentConfig(
            thinking_config=types.ThinkingConfig(thinking_level=config.THINKING_LEVEL)
        )
    return LlmAgent(
        model=model,
        name="medical_assistant",
        description="Medical laboratory analyzer specialist with access to IFU documentation and web search.",
        instruction=AGENT_INSTRUCTION,
        tools=[search_knowledge_base, search_figures, web_search, ask_clarification],
        generate_content_config=generate_content_config,
    )


root_agent = build_agent(config.GEMINI_MODEL)

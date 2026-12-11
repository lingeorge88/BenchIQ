from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field
from google.genai import types
from google.adk.agents.run_config import RunConfig, StreamingMode
from app.rate_limit.service import get_rate_limiter
from app.security.client_ip import client_ip, ip_key
from app.observability.events import (
    status_event, tool_start_event, tool_result_event,
    generation_start_event, token_event, done_event, error_event,
    TOOL_MESSAGES,
)
from app.observability.logging import RequestContext, logger
from app import config
import asyncio
import hashlib
import json
import uuid

router = APIRouter()

runners: dict = {}
session_service = None
rate_limiter = None
APP_NAME = "medical_chat"


# Token streaming: the model's text arrives as partial events (deltas) followed by one aggregated
# non-partial event with the full text. ADK only persists the non-partial events to the session.
STREAM_CONFIG = RunConfig(streaming_mode=StreamingMode.SSE)

VOICE_INSTRUCTION = (
    "[VOICE MODE: The user is speaking and your answer will be read aloud. "
    "Reply in 2-4 short, natural spoken sentences. No markdown, bullet points, "
    "tables, headings, URLs, or emoji. Mention the source briefly in words, "
    "e.g. \"according to the AU680 manual\". If steps are needed, give at most 3 "
    "and offer to continue.]"
)


def init(r: dict, ss):
    global runners, session_service, rate_limiter
    runners = r
    session_service = ss
    rate_limiter = get_rate_limiter()


UUID_PATTERN = r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"


class ChatRequest(BaseModel):
    msg: str = Field(min_length=1, max_length=config.MAX_MESSAGE_CHARS)
    session_id: str | None = Field(default=None, pattern=UUID_PATTERN)
    model: str | None = None
    voice: bool = False


class ChatResponse(BaseModel):
    answer: str
    session_id: str
    quota: dict | None = None


def _select_runner(model: str | None):
    model_id = model or config.GEMINI_MODEL
    r = runners.get(model_id)
    if r is None:
        raise HTTPException(status_code=400, detail=f"Unknown model: {model_id}")
    return model_id, r


def _build_message(body: "ChatRequest") -> types.Content:
    text = f"{VOICE_INSTRUCTION}\n\n{body.msg}" if body.voice else body.msg
    return types.Content(role="user", parts=[types.Part(text=text)])


def _get_client_id(request: Request, session_id: str) -> str:
    ip = client_ip(request)
    return hashlib.sha256(f"{ip}:{session_id}".encode()).hexdigest()[:16]


def _check_quota(request: Request, session_id: str):
    """Layered chat limits: per session, per client IP, and global."""
    result = rate_limiter.check_chat(
        _get_client_id(request, session_id), ip_key(client_ip(request)), session_id
    )
    if result.allowed:
        return result, None
    return result, JSONResponse(
        status_code=result.status_code,
        content={
            "error": "rate_limit_exceeded" if result.status_code == 429 else "capacity_reached",
            "message": result.reason,
            **_quota_dict(result.state),
        },
    )


async def ensure_session(session_id: str):
    session = await session_service.get_session(
        app_name=APP_NAME, user_id="user", session_id=session_id
    )
    if session is None:
        await session_service.create_session(
            app_name=APP_NAME, user_id="user", session_id=session_id
        )


def _quota_dict(state):
    return {
        "used": state.used,
        "limit": state.limit,
        "remaining": state.remaining,
        "reset_at": state.reset_at,
    }


def _track_tool(ctx: RequestContext, tool_name: str):
    if tool_name == "search_knowledge_base":
        ctx.kb_used = True
    elif tool_name == "web_search":
        ctx.web_used = True
    elif tool_name == "search_figures":
        ctx.figures_used = True
    elif tool_name == "ask_clarification":
        ctx.clarification_used = True


@router.get("/models")
async def list_models():
    return {
        "default": config.GEMINI_MODEL,
        "models": [
            {
                "id": m,
                "label": config.MODEL_INFO.get(m, {}).get("label", m),
                "price_note": config.MODEL_INFO.get(m, {}).get("price_note", ""),
            }
            for m in config.ALLOWED_MODELS
        ],
    }


@router.get("/quota")
async def get_quota(request: Request, session_id: str = "default"):
    client_id = _get_client_id(request, session_id)
    state = rate_limiter.get_quota(client_id)
    return _quota_dict(state)


@router.post("/get", response_model=ChatResponse)
async def chat(request: Request, body: ChatRequest):
    model_id, runner = _select_runner(body.model)
    session_id = body.session_id or str(uuid.uuid4())

    quota_result, rejected = _check_quota(request, session_id)
    if rejected:
        return rejected

    ctx = RequestContext(session_id=session_id, model=model_id, client=ip_key(client_ip(request)))
    rate_limiter.mark_active(session_id)
    try:
        await ensure_session(session_id)
        content = _build_message(body)

        final_text = ""
        async with asyncio.timeout(config.GENERATION_TIMEOUT):
            async for event in runner.run_async(
                user_id="user", session_id=session_id, new_message=content
            ):
                for call in event.get_function_calls():
                    tool_name = call.name
                    if tool_name not in ctx.tools_used:
                        ctx.tools_used.append(tool_name)
                        _track_tool(ctx, tool_name)

                if event.is_final_response() and event.content and event.content.parts:
                    final_text = event.content.parts[0].text

        ctx.log_complete()
        return ChatResponse(
            answer=final_text,
            session_id=session_id,
            quota=_quota_dict(quota_result.state),
        )
    except TimeoutError:
        ctx.status_code = 504
        ctx.error_type = "timeout"
        ctx.log_complete()
        return JSONResponse(
            status_code=504,
            content={"error": "timeout", "message": "Request timed out. Please try again."},
        )
    except Exception as e:
        ctx.status_code = 500
        ctx.error_type = type(e).__name__
        ctx.log_complete()
        logger.exception(f"Chat error: request_id={ctx.request_id}")
        return JSONResponse(
            status_code=500,
            content={"error": "internal_error", "message": "Something went wrong. Please try again."},
        )
    finally:
        rate_limiter.mark_done(session_id)


@router.post("/chat/stream")
async def chat_stream(request: Request, body: ChatRequest):
    model_id, runner = _select_runner(body.model)
    session_id = body.session_id or str(uuid.uuid4())

    quota_result, rejected = _check_quota(request, session_id)
    if rejected:
        return rejected

    rate_limiter.mark_active(session_id)
    await ensure_session(session_id)
    content = _build_message(body)

    async def generate():
        ctx = RequestContext(session_id=session_id, model=model_id, client=ip_key(client_ip(request)))
        tools_used = []
        generating = False
        streamed_current = False  # partial deltas already sent for the model response in progress

        try:
            yield status_event("Understanding your request…")

            async with asyncio.timeout(config.GENERATION_TIMEOUT):
                async for event in runner.run_async(
                    user_id="user", session_id=session_id, new_message=content, run_config=STREAM_CONFIG
                ):
                    for call in event.get_function_calls():
                        tool_name = call.name
                        if tool_name not in tools_used:
                            tools_used.append(tool_name)
                            ctx.tools_used.append(tool_name)
                            _track_tool(ctx, tool_name)
                            message = TOOL_MESSAGES.get(tool_name, f"Using {tool_name}…")
                            yield tool_start_event(tool_name, message)

                    if not (event.content and event.content.parts):
                        continue
                    texts = [p.text for p in event.content.parts if p.text and not getattr(p, "thought", False)]
                    if event.partial:
                        streamed_current = streamed_current or bool(texts)
                    elif streamed_current:
                        # Aggregated copy of text we already streamed: don't send it twice.
                        streamed_current = False
                        continue
                    for text in texts:
                        if not generating:
                            generating = True
                            ctx.mark_generation_start()
                            yield generation_start_event()
                        yield token_event(text)

            ctx.log_complete()
            yield done_event(tools_used, _quota_dict(quota_result.state), model_id)
        except TimeoutError:
            ctx.status_code = 504
            ctx.error_type = "timeout"
            ctx.log_complete()
            yield error_event("Request timed out. Please try again with a simpler question.")
        except Exception as e:
            ctx.status_code = 500
            ctx.error_type = type(e).__name__
            ctx.log_complete()
            logger.exception(f"Stream error: request_id={ctx.request_id}")
            yield error_event("Something went wrong. Please try again.")
        finally:
            rate_limiter.mark_done(session_id)

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={"X-Accel-Buffering": "no", "Cache-Control": "no-cache"},
    )

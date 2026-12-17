import asyncio

from fastapi import APIRouter

from app.retrieval.multimodal import warm_up

router = APIRouter()


@router.get("/health")
async def health():
    return {"status": "ok"}


@router.get("/warmup")
async def warmup():
    """Called once by the frontend on page load. Waits (up to 30 s) for the multimodal embedding
    model to finish loading; a no-op once it is warm. Holding this request open matters on Cloud
    Run, which throttles CPU when no request is in flight."""
    try:
        warm = await asyncio.wait_for(asyncio.to_thread(warm_up), timeout=30)
    except asyncio.TimeoutError:
        warm = False
    return {"status": "warm" if warm else "warming"}

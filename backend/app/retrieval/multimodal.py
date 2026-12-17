"""Vertex AI multimodal embeddings (multimodalembedding@001).

The model has an image encoder and a text encoder trained contrastively (CLIP-style) so that
an image and a text describing it land close together in the same 1408-d space. That lets us
search figures by *pixels* with a text query, independently of the Gemini-written caption.
"""
from typing import List
import logging
import threading
import time
import warnings

from app import config

logger = logging.getLogger("medical_chat")

_model = None
_model_lock = threading.Lock()


def _get_model():
    global _model
    if _model is not None:
        return _model
    with _model_lock:
        if _model is not None:
            return _model
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")  # vertexai SDK emits deprecation notices on import
            import vertexai
            from vertexai.vision_models import MultiModalEmbeddingModel

            vertexai.init(project=config.GOOGLE_CLOUD_PROJECT, location=config.MULTIMODAL_EMBEDDING_LOCATION)
            _model = MultiModalEmbeddingModel.from_pretrained(config.MULTIMODAL_EMBEDDING_MODEL)
    return _model


_warm = False
_warm_lock = threading.Lock()


def warm_up() -> bool:
    """Load the SDK/model and make one tiny embedding call so the first user figure search
    doesn't pay the cold start (observed 8-27 s on a fresh Cloud Run instance).

    Idempotent and safe to call from several threads: the first caller does the work, later
    callers wait for it and then return at once. Returns True once the model is warm."""
    global _warm
    if _warm:
        return True
    with _warm_lock:
        if _warm:
            return True
        start = time.time()
        try:
            embed_text_multimodal("analyzer")
            _warm = True
            logger.info(f"multimodal embedding warm-up done in {int((time.time() - start) * 1000)} ms")
        except Exception as e:  # best effort: a figure search will simply load the model itself
            logger.warning(f"multimodal embedding warm-up failed: {e}")
        return _warm


def embed_image(image_bytes: bytes) -> List[float]:
    from vertexai.vision_models import Image

    resp = _get_model().get_embeddings(
        image=Image(image_bytes=image_bytes),
        dimension=config.MULTIMODAL_EMBEDDING_DIMENSION,
    )
    return list(resp.image_embedding)


def embed_text_multimodal(text: str) -> List[float]:
    # The text encoder accepts at most 32 tokens; longer queries are truncated server-side,
    # so trim to keep the most informative leading words.
    resp = _get_model().get_embeddings(
        contextual_text=text[:300],
        dimension=config.MULTIMODAL_EMBEDDING_DIMENSION,
    )
    return list(resp.text_embedding)

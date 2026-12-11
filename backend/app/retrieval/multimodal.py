"""Vertex AI multimodal embeddings (multimodalembedding@001).

The model has an image encoder and a text encoder trained contrastively (CLIP-style) so that
an image and a text describing it land close together in the same 1408-d space. That lets us
search figures by *pixels* with a text query, independently of the Gemini-written caption.
"""
from typing import List
import logging
import warnings

from app import config

logger = logging.getLogger("medical_chat")

_model = None


def _get_model():
    global _model
    if _model is None:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")  # vertexai SDK emits deprecation notices on import
            import vertexai
            from vertexai.vision_models import MultiModalEmbeddingModel

            vertexai.init(project=config.GOOGLE_CLOUD_PROJECT, location=config.MULTIMODAL_EMBEDDING_LOCATION)
            _model = MultiModalEmbeddingModel.from_pretrained(config.MULTIMODAL_EMBEDDING_MODEL)
    return _model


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

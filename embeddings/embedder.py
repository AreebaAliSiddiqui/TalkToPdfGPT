import logging

from google.genai import types

from config import EMBEDDING_BATCH_SIZE, GEMINI_EMBEDDING_MODEL, get_gemini_client

logger = logging.getLogger(__name__)


def _chunk_to_text(chunk):
    if isinstance(chunk, dict):
        return chunk.get("text", "")
    return chunk


def embed_chunks(chunks):
    """
    Takes a list of text chunks and returns
    a list of embedding vectors.
    """
    if not chunks:
        return []

    client = get_gemini_client()
    vectors = []

    for i in range(0, len(chunks), EMBEDDING_BATCH_SIZE):
        batch = chunks[i:i + EMBEDDING_BATCH_SIZE]

        try:
            response = client.models.embed_content(
                model=GEMINI_EMBEDDING_MODEL,
                contents=[
                    types.Content(
                        parts=[
                            types.Part.from_text(
                                text=_chunk_to_text(chunk)
                            )
                        ]
                    )
                    for chunk in batch
                ],
            )

            vectors.extend(
                embedding.values
                for embedding in response.embeddings
            )

        except Exception as e:
            logger.exception("Embedding batch failed")
            raise RuntimeError(
                "The AI embedding service is currently unavailable. "
                "Please try again later."
            ) from e

    return vectors
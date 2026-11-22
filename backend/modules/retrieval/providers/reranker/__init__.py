"""Cross-encoder reranker providers package (`Cohere`, `Local Cross-Encoder`)."""

from typing import Any

from backend.modules.retrieval.providers.reranker.base import BaseRerankerProvider

__all__ = [
    "BaseRerankerProvider",
    "CohereRerankerProvider",
    "LocalCrossEncoderProvider",
]


def __getattr__(name: str) -> Any:
    if name == "LocalCrossEncoderProvider":
        from backend.modules.retrieval.providers.reranker.local_reranker import (
            LocalCrossEncoderProvider,
        )
        return LocalCrossEncoderProvider
    if name == "CohereRerankerProvider":
        from backend.modules.retrieval.providers.reranker.cohere_reranker import (
            CohereRerankerProvider,
        )
        return CohereRerankerProvider
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

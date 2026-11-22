"""Hybrid Retrieval Engine module (`backend/modules/retrieval`)."""

from typing import Any

__all__ = [
    "router",
    "FusionEngine",
    "RetrievalOrchestrator",
]


def __getattr__(name: str) -> Any:
    if name == "router":
        from backend.modules.retrieval.api import router
        return router
    if name == "FusionEngine":
        from backend.modules.retrieval.services.fusion import FusionEngine
        return FusionEngine
    if name == "RetrievalOrchestrator":
        from backend.modules.retrieval.services.retrieval_service import RetrievalOrchestrator
        return RetrievalOrchestrator
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

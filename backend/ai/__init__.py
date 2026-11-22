"""Veritas RAG — AI provider interfaces, registry, manager, and factory (`backend/ai/`)."""

from typing import Any

from .factory import create_llm_provider
from .interfaces.llm_provider import LLMProvider, LLMRequest, LLMResponse
from .manager import LLMProviderManager
from .registry import ProviderRegistry

__all__ = [
    "GeminiProvider",
    "LLMProvider",
    "LLMProviderManager",
    "LLMRequest",
    "LLMResponse",
    "OpenRouterProvider",
    "ProviderRegistry",
    "create_llm_provider",
]


def __getattr__(name: str) -> Any:
    if name == "GeminiProvider":
        from .providers.gemini import GeminiProvider
        return GeminiProvider
    if name == "OpenRouterProvider":
        from .providers.openrouter import OpenRouterProvider
        return OpenRouterProvider
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

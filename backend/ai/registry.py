"""AI Provider Registry.

Central registry for discovering, registering, and instantiating concrete LLMProvider classes.
Decouples provider implementation details from the Provider Manager and Factory.
"""

import importlib
import threading
from typing import Any

import structlog

from backend.ai.interfaces.llm_provider import LLMProvider

logger = structlog.get_logger(__name__)

_SENTINEL = object()


class ProviderRegistry:
    """Registry for managing available LLM providers.

    Allows registering new provider implementations dynamically and obtaining instances
    without hardcoding provider names across business logic or the provider manager.
    """

    _lock = threading.RLock()
    _generation: int = 0
    _registry: dict[str, type[LLMProvider]] = {}

    _BUILTIN_PROVIDERS: dict[str, tuple[str, str]] = {
        "openrouter": ("backend.ai.providers.openrouter", "OpenRouterProvider"),
        "gemini": ("backend.ai.providers.gemini", "GeminiProvider"),
        "v1_engine": ("backend.ai.providers.v1_engine.provider", "V1EngineProvider"),
        "mock": ("backend.ai.providers.mock_provider", "MockLLMProvider"),
    }

    @classmethod
    def register(cls, name: str, provider_class: type[LLMProvider]) -> None:
        """Register a new LLMProvider implementation under the given name.

        Args:
            name: Unique lowercase identifier for the provider (e.g. 'openrouter', 'gemini').
            provider_class: Concrete class implementing LLMProvider.
        """
        clean_name = name.strip().lower()
        with cls._lock:
            cls._registry[clean_name] = provider_class
        logger.debug("Registered LLM provider class", provider=clean_name)

    @classmethod
    def get_provider_class(cls, name: str) -> type[LLMProvider] | None:
        """Retrieve the provider class for the given name without instantiating it.

        Resolves built-in providers lazily without holding a lock during dynamic import,
        avoiding module import deadlocks while guaranteeing thread-safe publication.
        """
        clean_name = name.strip().lower()
        cached = cls._registry.get(clean_name, _SENTINEL)
        if cached is not _SENTINEL:
            return cached

        target = cls._BUILTIN_PROVIDERS.get(clean_name)
        if target is None:
            return None

        module_path, class_name = target
        gen = cls._generation

        try:
            mod = importlib.import_module(module_path)
            cls_obj = getattr(mod, class_name)
        except Exception:
            logger.exception("Failed to lazily load LLM provider", provider=clean_name, module=module_path)
            raise

        with cls._lock:
            if cls._generation == gen:
                cls._registry[clean_name] = cls_obj
            return cls._registry.get(clean_name, cls_obj)

    @classmethod
    def get_provider(cls, name: str, **kwargs: Any) -> LLMProvider:
        """Instantiate and return the requested LLMProvider.

        Args:
            name: Name of the registered provider to instantiate.
            **kwargs: Optional constructor arguments passed to the provider class.

        Returns:
            An instantiated concrete LLMProvider.

        Raises:
            ValueError: If the requested provider name is not registered.
        """
        clean_name = name.strip().lower()
        provider_class = cls.get_provider_class(clean_name)
        if provider_class is None:
            available = cls.list_providers()
            raise ValueError(
                f"Unknown LLM provider '{clean_name}'. Registered providers: {available}"
            )
        logger.info("Instantiating LLM provider from registry", provider=clean_name)
        return provider_class(**kwargs)

    @classmethod
    def list_providers(cls) -> list[str]:
        """Return a list of all currently registered and available built-in provider names."""
        with cls._lock:
            registered_keys = set(cls._registry.keys())
        return sorted(registered_keys | set(cls._BUILTIN_PROVIDERS.keys()))

    @classmethod
    def clear(cls) -> None:
        """Clear the registry (useful for testing isolation)."""
        with cls._lock:
            cls._registry.clear()
            cls._generation += 1

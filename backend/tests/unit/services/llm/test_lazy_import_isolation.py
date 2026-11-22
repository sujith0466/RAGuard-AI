"""Targeted unit tests for lazy import isolation in the AI provider registry and factory.

Validates that importing backend.ai, backend.ai.registry, or backend.ai.factory
does not eagerly import external provider libraries or provider modules until requested.
"""

import concurrent.futures
import subprocess
import sys
from typing import Any
import pytest

from backend.ai.interfaces.llm_provider import LLMProvider, LLMRequest, LLMResponse
from backend.ai.registry import ProviderRegistry
from backend.ai.factory import create_llm_provider


def test_lazy_01_registry_import_isolation():
    """Verify that importing backend.ai.registry in a fresh process does not load heavy provider dependencies."""
    code = """
import sys
import backend.ai.registry
assert "backend.ai.providers.gemini" not in sys.modules, "Gemini provider module loaded eagerly"
assert "backend.ai.providers.openrouter" not in sys.modules, "OpenRouter provider module loaded eagerly"
assert "google.generativeai" not in sys.modules, "google.generativeai loaded eagerly"
print("SUCCESS")
"""
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, f"Isolation failure:\nSTDOUT: {result.stdout}\nSTDERR: {result.stderr}"
    assert "SUCCESS" in result.stdout


def test_lazy_02_factory_import_isolation():
    """Verify that importing backend.ai.factory in a fresh process does not load heavy provider dependencies."""
    code = """
import sys
import backend.ai.factory
assert "backend.ai.providers.gemini" not in sys.modules, "Gemini provider module loaded eagerly"
assert "backend.ai.providers.openrouter" not in sys.modules, "OpenRouter provider module loaded eagerly"
assert "google.generativeai" not in sys.modules, "google.generativeai loaded eagerly"
print("SUCCESS")
"""
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, f"Isolation failure:\nSTDOUT: {result.stdout}\nSTDERR: {result.stderr}"
    assert "SUCCESS" in result.stdout


def test_lazy_03_ai_package_import_isolation():
    """Verify that importing backend.ai in a fresh process does not load heavy provider dependencies."""
    code = """
import sys
import backend.ai
assert "backend.ai.providers.gemini" not in sys.modules, "Gemini provider module loaded eagerly"
assert "backend.ai.providers.openrouter" not in sys.modules, "OpenRouter provider module loaded eagerly"
assert "google.generativeai" not in sys.modules, "google.generativeai loaded eagerly"
print("SUCCESS")
"""
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, f"Isolation failure:\nSTDOUT: {result.stdout}\nSTDERR: {result.stderr}"
    assert "SUCCESS" in result.stdout


def test_lazy_04_list_providers_does_not_trigger_eager_load():
    """Verify list_providers() returns all 4 standard providers without importing heavy dependencies."""
    code = """
import sys
from backend.ai.registry import ProviderRegistry
providers = ProviderRegistry.list_providers()
assert set(providers) >= {"gemini", "mock", "openrouter", "v1_engine"}, f"Unexpected: {providers}"
assert "backend.ai.providers.gemini" not in sys.modules, "Gemini loaded during list_providers"
assert "google.generativeai" not in sys.modules, "google.generativeai loaded during list_providers"
print("SUCCESS")
"""
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, f"Registry list failure:\nSTDOUT: {result.stdout}\nSTDERR: {result.stderr}"
    assert "SUCCESS" in result.stdout


def test_lazy_05_package_getattr_backward_compatibility():
    """Verify PEP 562 __getattr__ export in backend.ai resolves provider classes dynamically."""
    code = """
import sys
from backend.ai import GeminiProvider, OpenRouterProvider
assert GeminiProvider.__name__ == "GeminiProvider"
assert OpenRouterProvider.__name__ == "OpenRouterProvider"
assert "backend.ai.providers.gemini" in sys.modules
assert "backend.ai.providers.openrouter" in sys.modules
print("SUCCESS")
"""
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, f"PEP 562 getattr failure:\nSTDOUT: {result.stdout}\nSTDERR: {result.stderr}"
    assert "SUCCESS" in result.stdout


def test_lazy_06_get_provider_class_resolution():
    """Verify that get_provider_class lazily resolves each provider class correctly."""
    ProviderRegistry.clear()
    
    mock_cls = ProviderRegistry.get_provider_class("mock")
    assert mock_cls is not None
    assert mock_cls.__name__ == "MockLLMProvider"

    openrouter_cls = ProviderRegistry.get_provider_class("openrouter")
    assert openrouter_cls is not None
    assert openrouter_cls.__name__ == "OpenRouterProvider"

    gemini_cls = ProviderRegistry.get_provider_class("gemini")
    assert gemini_cls is not None
    assert gemini_cls.__name__ == "GeminiProvider"

    v1_cls = ProviderRegistry.get_provider_class("v1_engine")
    assert v1_cls is not None
    assert v1_cls.__name__ == "V1EngineProvider"


def test_lazy_07_instantiate_mock_provider():
    """Verify get_provider and create_llm_provider instantiate mock provider without external calls."""
    ProviderRegistry.clear()
    mock_inst = ProviderRegistry.get_provider("mock")
    assert mock_inst.__class__.__name__ == "MockLLMProvider"

    factory_inst = create_llm_provider("mock")
    assert factory_inst.__class__.__name__ == "MockLLMProvider"


def test_lazy_08_clear_and_reloading():
    """Verify that clear() empties cached providers, increments generation, and allows re-fetching."""
    ProviderRegistry.clear()
    gen_before = ProviderRegistry._generation
    
    _ = ProviderRegistry.get_provider_class("mock")
    assert "mock" in ProviderRegistry._registry

    ProviderRegistry.clear()
    assert ProviderRegistry._generation == gen_before + 1
    assert "mock" not in ProviderRegistry._registry

    # Re-fetch works cleanly
    mock_cls2 = ProviderRegistry.get_provider_class("mock")
    assert mock_cls2.__name__ == "MockLLMProvider"


def test_lazy_09_custom_provider_registration():
    """Verify registering a custom provider works alongside built-in providers."""
    ProviderRegistry.clear()
    
    class CustomProvider(LLMProvider):
        @property
        def provider_name(self) -> str:
            return "custom"
        async def generate(self, request: LLMRequest) -> LLMResponse:
            return LLMResponse(content="custom", raw_response={})
        async def health_check(self) -> bool:
            return True

    ProviderRegistry.register("custom", CustomProvider)
    assert "custom" in ProviderRegistry.list_providers()
    assert ProviderRegistry.get_provider_class("custom") is CustomProvider


def test_lazy_10_concurrent_resolution_race_safety():
    """Verify concurrent threads requesting provider classes concurrently succeed without error."""
    ProviderRegistry.clear()

    def worker(name: str):
        cls = ProviderRegistry.get_provider_class(name)
        providers = ProviderRegistry.list_providers()
        return cls.__name__, len(providers)

    tasks = ["mock", "openrouter", "gemini", "v1_engine"] * 10
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as executor:
        futures = [executor.submit(worker, t) for t in tasks]
        results = [f.result() for f in futures]

    assert len(results) == 40
    for cls_name, p_count in results:
        assert cls_name in {"MockLLMProvider", "OpenRouterProvider", "GeminiProvider", "V1EngineProvider"}
        assert p_count >= 4


class FakeRerankerModel:
    """Controllable mock for sentence_transformers CrossEncoder (zero network / model download)."""

    def __init__(self, scores: list[float] | None = None):
        self.scores = scores or [0.95, 0.45, 0.75]
        self.call_count = 0

    def predict(self, pairs: list[tuple[str, str]]):
        self.call_count += 1
        return self.scores[: len(pairs)]


def test_lazy_11_reranker_module_import_isolation():
    """Verify importing local_reranker module does not eagerly import sentence_transformers or torch."""
    code = """
import sys
import backend.modules.retrieval.providers.reranker.local_reranker
assert "sentence_transformers" not in sys.modules, "sentence_transformers imported eagerly"
assert "torch" not in sys.modules, "torch imported eagerly"
print("SUCCESS")
"""
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, f"Isolation failure:\nSTDOUT: {result.stdout}\nSTDERR: {result.stderr}"
    assert "SUCCESS" in result.stdout


def test_lazy_12_reranker_package_getattr():
    """Verify PEP 562 __getattr__ export in reranker package resolves LocalCrossEncoderProvider."""
    code = """
import sys
from backend.modules.retrieval.providers.reranker import LocalCrossEncoderProvider
assert LocalCrossEncoderProvider.__name__ == "LocalCrossEncoderProvider"
assert "sentence_transformers" not in sys.modules, "sentence_transformers imported during getattr"
assert "torch" not in sys.modules, "torch imported during getattr"
print("SUCCESS")
"""
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, f"Reranker getattr failure:\nSTDOUT: {result.stdout}\nSTDERR: {result.stderr}"
    assert "SUCCESS" in result.stdout


@pytest.mark.asyncio
async def test_lazy_13_local_cross_encoder_mock_inference():
    """Verify LocalCrossEncoderProvider reranks correctly with injected mock model."""
    import uuid
    from backend.modules.retrieval.providers.reranker.local_reranker import LocalCrossEncoderProvider
    from backend.modules.retrieval.schemas.retrieval_dto import RankedEvidenceDTO

    fake_model = FakeRerankerModel(scores=[0.3, 0.95])
    provider = LocalCrossEncoderProvider(model=fake_model)

    cand1 = RankedEvidenceDTO(
        chunk_id=uuid.uuid4(),
        document_id=uuid.uuid4(),
        document_version_id=uuid.uuid4(),
        tenant_id="test-tenant",
        content="chunk 1",
        rrf_score=0.5,
        final_rank=1,
    )
    cand2 = RankedEvidenceDTO(
        chunk_id=uuid.uuid4(),
        document_id=uuid.uuid4(),
        document_version_id=uuid.uuid4(),
        tenant_id="test-tenant",
        content="chunk 2",
        rrf_score=0.4,
        final_rank=2,
    )

    results = await provider.rerank("query", [cand1, cand2], top_k=2)
    assert len(results) == 2
    assert results[0].content == "chunk 2"
    assert results[0].final_rank == 1
    assert results[0].raw_rerank_score == 0.95
    assert results[1].content == "chunk 1"
    assert results[1].final_rank == 2
    assert results[1].raw_rerank_score == 0.3
    assert fake_model.call_count == 1


def test_lazy_14_tasks_lazy_provider_getters():
    """Verify tasks module lazy provider getters return valid singleton instances."""
    from backend.modules.retrieval.workers import tasks

    q1 = tasks._get_qdrant_provider()
    q2 = tasks._get_qdrant_provider()
    assert q1 is q2
    assert q1.__class__.__name__ == "QdrantVectorDBProvider"

    b1 = tasks._get_bm25_provider()
    b2 = tasks._get_bm25_provider()
    assert b1 is b2
    assert b1.__class__.__name__ == "BM25SparseSearchProvider"

    r1 = tasks._get_reranker_provider()
    r2 = tasks._get_reranker_provider()
    assert r1 is r2
    assert r1.__class__.__name__ == "LocalCrossEncoderProvider"


def test_lazy_15_tasks_concurrent_provider_getters():
    """Verify tasks module provider getters are thread-safe under concurrent access."""
    from backend.modules.retrieval.workers import tasks

    def worker(kind: str):
        if kind == "qdrant":
            return tasks._get_qdrant_provider().__class__.__name__
        elif kind == "bm25":
            return tasks._get_bm25_provider().__class__.__name__
        else:
            return tasks._get_reranker_provider().__class__.__name__

    kinds = ["qdrant", "bm25", "reranker"] * 10
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as executor:
        futures = [executor.submit(worker, k) for k in kinds]
        results = [f.result() for f in futures]

    assert len(results) == 30
    assert results.count("QdrantVectorDBProvider") == 10
    assert results.count("BM25SparseSearchProvider") == 10
    assert results.count("LocalCrossEncoderProvider") == 10


def test_lazy_16_retrieval_package_import_isolation():
    """Verify importing backend.modules.retrieval does not eagerly load API routers or services."""
    code = """
import sys
import backend.modules.retrieval
assert "backend.modules.retrieval.api" not in sys.modules, "retrieval.api loaded eagerly"
assert "backend.modules.retrieval.services.retrieval_service" not in sys.modules, "retrieval_service loaded eagerly"
assert "sentence_transformers" not in sys.modules, "sentence_transformers loaded eagerly"
print("SUCCESS")
"""
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, f"Retrieval isolation failure:\nSTDOUT: {result.stdout}\nSTDERR: {result.stderr}"
    assert "SUCCESS" in result.stdout


def test_lazy_17_retrieval_package_getattr_backward_compatibility():
    """Verify PEP 562 __getattr__ dynamic exports in backend.modules.retrieval."""
    code = """
import sys
from backend.modules.retrieval import router, FusionEngine, RetrievalOrchestrator
assert router is not None
assert FusionEngine.__name__ == "FusionEngine"
assert RetrievalOrchestrator.__name__ == "RetrievalOrchestrator"
print("SUCCESS")
"""
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, f"Retrieval getattr failure:\nSTDOUT: {result.stdout}\nSTDERR: {result.stderr}"
    assert "SUCCESS" in result.stdout


def test_lazy_18_retrieval_dto_import_isolation():
    """Verify importing retrieval DTOs does not load sentence_transformers, torch, or API router."""
    code = """
import sys
import backend.modules.retrieval.schemas.retrieval_dto
assert "sentence_transformers" not in sys.modules, "sentence_transformers loaded by DTO"
assert "torch" not in sys.modules, "torch loaded by DTO"
assert "backend.modules.retrieval.api" not in sys.modules, "retrieval.api loaded by DTO"
print("SUCCESS")
"""
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, f"DTO isolation failure:\nSTDOUT: {result.stdout}\nSTDERR: {result.stderr}"
    assert "SUCCESS" in result.stdout



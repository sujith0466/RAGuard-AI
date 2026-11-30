"""Targeted unit tests for Batch 4 RAG Chat, Query Rewrite & Streaming fixes."""

from unittest.mock import AsyncMock, MagicMock
import uuid

import pytest

from backend.ai.interfaces.llm_provider import LLMRequest, LLMResponse
from backend.modules.chat.api.dependencies import get_chat_orchestrator
from backend.modules.generation.schemas.generation_dto import (
    GenerationRequestDTOv2,
    RankedEvidenceDTO,
)
from backend.modules.generation.services.citation_extractor import CitationExtractor
from backend.modules.generation.services.streaming_generation_service import (
    StreamingGroundedGenerationService,
)
from backend.modules.query_rewrite.schemas.rewrite_dto import RewriteRequestDTOv2
from backend.modules.query_rewrite.services.rewrite_orchestrator import RewriteOrchestrator
from backend.modules.retrieval.api.dependencies import get_streaming_retrieval_repository


@pytest.mark.asyncio
async def test_f1_1_async_hyde_and_decomposition_call_llm_request():
    mock_llm = MagicMock()
    mock_llm.generate = AsyncMock(
        return_value=LLMResponse(
            content="Veritas RAG is an enterprise grounded QA platform.",
            input_tokens=10,
            output_tokens=12,
            model_used="gemini-2.0-flash",
        )
    )
    orch = RewriteOrchestrator(llm_provider=mock_llm)
    res = await orch.rewrite(
        RewriteRequestDTOv2(original_query="What is Veritas?", tenant_id="t1", conversation_history=["hi"])
    )
    assert res.strategy.value == "hyde"
    assert "Veritas RAG is an enterprise grounded QA platform." in res.rewritten_query
    called_req = mock_llm.generate.call_args[0][0]
    assert isinstance(called_req, LLMRequest)

    # Decomposition path
    mock_llm.generate = AsyncMock(
        return_value=LLMResponse(
            content='["What is X?", "How does Y work?"]',
            input_tokens=10,
            output_tokens=12,
            model_used="gemini-2.0-flash",
        )
    )
    res_decomp = await orch.rewrite(
        RewriteRequestDTOv2(
            original_query="Compare X and Y across multiple dimensions and explain both in detail?",
            tenant_id="t1",
            conversation_history=["hi"],
        )
    )
    assert res_decomp.strategy.value == "decomposition"
    assert len(res_decomp.sub_queries) == 2


@pytest.mark.asyncio
async def test_f1_3_and_f1_6_streaming_includes_grounding_prompt_and_model_metadata():
    captured_requests = []

    class FakeLLM:
        last_provider_name = "gemini"
        last_model_name = "gemini-2.0-flash"

        async def stream(self, req: LLMRequest):
            captured_requests.append(req)
            yield "Veritas supports RBAC [1]."

    svc = StreamingGroundedGenerationService(
        citation_extractor=CitationExtractor(),
        llm_provider=FakeLLM(),
    )
    req = GenerationRequestDTOv2(
        query="Does Veritas support RBAC?",
        tenant_id="t1",
        evidence_chunks=[
            RankedEvidenceDTO(
                chunk_id=uuid.uuid4(),
                document_id=uuid.uuid4(),
                document_version_id=uuid.uuid4(),
                tenant_id="t1",
                content="Veritas supports RBAC with OWNER, ADMIN, MEMBER roles.",
                reranker_score=0.95,
                rrf_score=0.9,
                final_rank=1,
            )
        ],
        correlation_id="c-123",
    )
    chunks = [c async for c in svc.generate_stream(req)]
    assert len(captured_requests) == 1
    assert "ONLY the evidence provided below" in captured_requests[0].system_instruction
    assert "[N]" in captured_requests[0].system_instruction
    final_chunk = [c for c in chunks if c.is_final][-1]
    assert final_chunk.wrapper_metadata["provider"] == "gemini"
    assert final_chunk.wrapper_metadata["model"] == "gemini-2.0-flash"


def test_f1_4_streaming_dependencies_do_not_hold_request_db_session():
    repo = get_streaming_retrieval_repository()
    assert repo.session is None

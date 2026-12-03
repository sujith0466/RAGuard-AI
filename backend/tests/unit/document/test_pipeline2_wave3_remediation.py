"""Targeted unit tests for Pipeline 2 Wave 3 remediation (F027-F031, F034-F049)."""

from __future__ import annotations

import io
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
import uuid

import docx
from pydantic import ValidationError
import pytest

from backend.document.extractors.docx_extractor import DOCXExtractor
from backend.document.extractors.html_extractor import HtmlExtractor
from backend.document.extractors.text_extractor import PlainTextExtractor
from backend.document.schemas.errors import DocumentDomainException
from backend.document.storage.local import LocalStorageProvider
from backend.document.validators.mime_magic import validate_extension_and_mime
from backend.modules.chunking.schemas.chunk import ChunkCreateRequest
from backend.modules.chunking.schemas.errors import ChunkValidationError
from backend.modules.chunking.strategies.factory import SplitterStrategyFactory
from backend.modules.chunking.strategies.sliding_window import SlidingWindowChunkSplitter
from backend.modules.chunking.validators.validator import ChunkValidator
from backend.modules.embedding.providers.cohere_provider import CohereEmbeddingProvider
from backend.modules.embedding.workers.embedding_worker import CeleryEmbeddingWorker
from backend.tasks.celery_app import create_celery_app


def test_f027_mime_extension_mismatch_rejected():
    stream = io.BytesIO(b"%PDF-1.4\nhello")
    with pytest.raises(DocumentDomainException):
        validate_extension_and_mime("doc.pdf", "text/plain", stream)


def test_f028_html_lxml_fallback_preserves_inline_tags():
    from lxml import html as lxml_html
    raw = "<html><body><p>See <a href='https://x.com'>official docs</a> for <b>details</b>.</p></body></html>"
    doc = lxml_html.fromstring(raw)
    text = HtmlExtractor._extract_lxml_text(doc)
    assert "official docs" in text
    assert "details" in text


@pytest.mark.asyncio
async def test_f028_empty_text_and_docx_rejected():
    txt_ext = PlainTextExtractor()
    with pytest.raises(DocumentDomainException):
        await txt_ext.extract(io.BytesIO(b"   \n\t  "), "empty.txt", "text/plain")

    buf = io.BytesIO()
    d = docx.Document()
    d.save(buf)
    buf.seek(0)
    docx_ext = DOCXExtractor()
    with pytest.raises(DocumentDomainException):
        await docx_ext.extract(buf, "blank.docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document")


def test_f030_sliding_window_splitter_valid_dto_and_supported():
    splitter = SlidingWindowChunkSplitter()
    assert splitter.strategy_info.status == "supported"
    chunks = splitter.split_text("A" * 150, max_characters=100, overlap_characters=20)
    assert len(chunks) == 2
    assert chunks[0].chunk_index == 0
    assert chunks[1].chunk_index == 1

    discovery = SplitterStrategyFactory().list_strategies()
    supported_ids = {s.id for s in discovery.supported}
    assert "sliding_window" in supported_ids


def test_f038_f039_chunk_overlap_validation_and_empty_chunks_fatal():
    with pytest.raises(ValidationError):
        ChunkCreateRequest(max_characters=200, overlap_characters=200)

    validator = ChunkValidator()
    with pytest.raises(ChunkValidationError):
        validator.validate_chunks([])


def test_f042_local_storage_is_relative_to_blocks_sibling_prefix(tmp_path: Path):
    root = tmp_path / "storage"
    root.mkdir()
    sibling = tmp_path / "storage_backups"
    sibling.mkdir()
    provider = LocalStorageProvider(root_path=str(root))
    with pytest.raises(DocumentDomainException):
        provider._resolve_path("../storage_backups/secret.txt")


def test_f045_f048_celery_config_and_cohere_provider_name():
    app = create_celery_app()
    assert app.conf.task_default_rate_limit is None
    assert "backend.tasks.dns_verification" in app.conf.include

    cohere = CohereEmbeddingProvider(api_key="test")
    assert cohere.provider_name == "cohere"


@pytest.mark.asyncio
async def test_f036_embedding_worker_uses_get_job_by_id_and_tenant():
    session = AsyncMock()
    worker = CeleryEmbeddingWorker(session)
    worker.service = MagicMock()
    worker.service.process_embedding_batch = AsyncMock(side_effect=RuntimeError("boom"))
    worker.repository = MagicMock()
    worker.repository.get_job_by_id_and_tenant = AsyncMock(return_value=SimpleNamespace(document_id=uuid.uuid4()))

    with pytest.MonkeyPatch.context() as mp:
        class _OkLock:
            async def __aenter__(self):
                return self
            async def __aexit__(self, *a):
                pass

        mp.setattr("backend.cache.locks.acquire_lock", lambda *a, **kw: _OkLock())
        mp.setattr(
            "backend.document.services.failure_service.PipelineFailureSynchronizer.record_pipeline_failure",
            AsyncMock(),
        )
        with pytest.raises(RuntimeError, match="boom"):
            await worker.execute_batch(None, uuid.uuid4(), "ws-1")
        worker.repository.get_job_by_id_and_tenant.assert_awaited_once()

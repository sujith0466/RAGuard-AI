"""Targeted unit tests for Batch 5 Infrastructure, Middleware, CORS, F2.6 & CHK-01."""

import io
from unittest.mock import AsyncMock, MagicMock, patch
import uuid

from fastapi import FastAPI
from fastapi.responses import StreamingResponse
from fastapi.testclient import TestClient
import pytest

from backend.core.config.security import SecuritySettings
from backend.core.middleware.admission_control import AdmissionControlMiddleware
from backend.core.middleware.concurrency import SSEConcurrencyLimiterMiddleware
from backend.document.extractors.pdf_extractor import PDFExtractor
from backend.modules.chunking.strategies.markdown import MarkdownChunkSplitter
from backend.modules.chunking.strategies.table import TableChunkSplitter


def test_batch5_cors_production_defaults_and_wildcard_rejection(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.delenv("CORS_ORIGINS", raising=False)
    monkeypatch.delenv("FRONTEND_URL", raising=False)
    sec = SecuritySettings(_env_file=None)
    assert sec.cors_origins == ["http://localhost:5173"]

    with pytest.raises(ValueError, match="wildcard"):
        SecuritySettings(_env_file=None, cors_origins_str="*", cors_allow_credentials=True)


@pytest.mark.asyncio
async def test_batch5_sse_concurrency_limiter_holds_until_stream_completes():
    app = FastAPI()
    limiter = SSEConcurrencyLimiterMiddleware(app, max_concurrent_streams=1)

    observed_during_stream = []

    async def gen():
        observed_during_stream.append(limiter.active_streams)
        yield b"data: 1\n\n"

    @app.get("/chat/s1/stream")
    async def stream_ep():
        return StreamingResponse(gen(), media_type="text/event-stream")

    app.add_middleware(SSEConcurrencyLimiterMiddleware, max_concurrent_streams=1)
    # Verify middleware class behavior directly via dispatch
    mock_req = MagicMock()
    mock_req.url.path = "/chat/s1/stream"
    mock_req.headers = {"accept": "text/event-stream"}

    async def fake_call_next(_req):
        return StreamingResponse(gen(), media_type="text/event-stream")

    resp = await limiter.dispatch(mock_req, fake_call_next)
    assert limiter.active_streams == 1  # Still held while stream not yet consumed!
    chunks = [c async for c in resp.body_iterator]
    assert len(chunks) == 1
    assert observed_during_stream == [1]
    assert limiter.active_streams == 0  # Released after stream finishes!


@pytest.mark.asyncio
async def test_batch5_admission_control_holds_lease_until_stream_completes():
    mock_redis = AsyncMock()
    mock_redis.eval = AsyncMock(return_value=1)
    mw = AdmissionControlMiddleware(MagicMock(), redis_client=mock_redis)

    mock_req = MagicMock()
    mock_req.method = "POST"
    mock_req.url.path = "/api/v1/chat/s1/stream"
    mock_req.state = MagicMock()

    released_calls = []

    async def fake_release(_tok):
        released_calls.append(_tok)
        return True

    mw._release_writer = fake_release

    async def gen():
        assert len(released_calls) == 0
        yield b"data: ok\n\n"

    async def fake_call_next(_req):
        return StreamingResponse(gen(), media_type="text/event-stream")

    resp = await mw.dispatch(mock_req, fake_call_next)
    assert len(released_calls) == 0  # Not released prematurely
    _ = [c async for c in resp.body_iterator]
    assert len(released_calls) == 1  # Released after stream ends


@pytest.mark.asyncio
async def test_f2_6_pdf_extractor_populates_page_spans():
    fake_page1 = MagicMock()
    fake_page1.extract_text.return_value = "First page content words " * 10
    fake_page2 = MagicMock()
    fake_page2.extract_text.return_value = "Second page content words " * 10
    fake_reader = MagicMock()
    fake_reader.pages = [fake_page1, fake_page2]
    fake_reader.metadata = None

    with patch("pypdf.PdfReader", return_value=fake_reader):
        ext = PDFExtractor()
        res = await ext.extract(io.BytesIO(b"%PDF-1.4 dummy"), "test.pdf", "application/pdf")

    assert res.page_count == 2
    spans = res.metadata.get("page_spans")
    assert isinstance(spans, list) and len(spans) == 2
    assert spans[0]["page"] == 1 and spans[1]["page"] == 2
    assert spans[0]["end_char"] < spans[1]["start_char"]


def test_chk01_table_and_markdown_chunking_edge_cases():
    table_splitter = TableChunkSplitter()
    # 1-line header-only CSV should not return []
    single_line = table_splitter.split_text("col_a,col_b,col_c", max_characters=100)
    assert len(single_line) == 1
    assert single_line[0].content == "col_a,col_b,col_c"

    # Oversized single row should be split within max_characters
    big_row = "h1,h2\n" + ("x" * 250)
    split_big = table_splitter.split_text(big_row, max_characters=100)
    assert len(split_big) >= 3
    assert all(c.character_count <= 100 for c in split_big)

    # Markdown fenced code block with # comment must NOT split as heading
    md_splitter = MarkdownChunkSplitter()
    md_text = "# Real Heading\n```python\n# Python comment inside fence\nx = 1\n```\nAfter code."
    md_chunks = md_splitter.split_text(md_text, max_characters=1500)
    assert len(md_chunks) == 1
    assert "# Python comment inside fence" in md_chunks[0].content
    assert md_chunks[0].section_path == ["# Real Heading"]


@pytest.mark.asyncio
async def test_f2_6_chunk_service_maps_page_spans_to_page_numbers():
    import uuid
    from backend.modules.chunking.services.chunk_service import ChunkingService

    doc_id = uuid.uuid4()
    ver_id = uuid.uuid4()
    page1 = "Page one alpha beta gamma. " * 4
    page2 = "Page two delta epsilon zeta. " * 4
    full_text = f"{page1}\n\n{page2}"
    p1_end = len(page1)
    p2_start = p1_end + 2

    mock_doc = MagicMock(id=doc_id, tenant_id="t1", status="EXTRACTED", latest_version_id=ver_id)
    mock_ver = MagicMock(
        id=ver_id,
        document_id=doc_id,
        version_number=1,
        extracted_text_path="documents/t1/doc/v1/normalized/text.txt",
        normalized_text=None,
        extracted_text=None,
        metadata_json={
            "page_spans": [
                {"page": 1, "start_char": 0, "end_char": p1_end},
                {"page": 2, "start_char": p2_start, "end_char": len(full_text)},
            ]
        },
    )
    mock_storage = MagicMock()
    mock_storage.object_exists = AsyncMock(return_value=True)
    mock_storage.get_bytes = AsyncMock(return_value=full_text.encode("utf-8"))

    mock_session = AsyncMock()
    doc_res = MagicMock()
    doc_res.scalar_one_or_none.return_value = mock_doc
    ver_res = MagicMock()
    ver_res.scalar_one_or_none.return_value = mock_ver
    mock_session.execute = AsyncMock(side_effect=[doc_res, ver_res])

    with patch("backend.modules.chunking.services.chunk_service.DocumentChunkRepository") as mock_repo_cls, \
         patch("backend.core.events.dispatcher.get_dispatcher") as mock_disp:
        mock_repo = AsyncMock()
        mock_repo.find_existing_chunks_by_hashes = AsyncMock(return_value={})
        mock_repo_cls.return_value = mock_repo
        mock_disp.return_value.publish = AsyncMock()

        svc = ChunkingService(storage_provider=mock_storage)
        chunks, _ = await svc.chunk_document_version(
            tenant_id="t1",
            document_id=doc_id,
            version_id=ver_id,
            session=mock_session,
            strategy_override="recursive",
            max_characters=130,
            overlap_characters=0,
        )

    assert len(chunks) >= 2
    assert any(1 in (c.page_numbers or []) for c in chunks)
    assert any(2 in (c.page_numbers or []) for c in chunks)


def test_ingestion_page_spans_align_after_normalize_text():
    from backend.document.extractors.normalizer import (
        align_page_spans_to_normalized_text,
        normalize_text,
    )

    # Covers normalization offset drift, repeated identical pages, empty pages, and monotonic boundaries
    p1 = "Repeated header\r\n\r\n\r\nPage one body."
    p2 = "   "  # empty after normalization
    p3 = "Repeated header\r\n\r\n\r\nPage three body."
    p4 = "Identical boilerplate page."
    p5 = "Identical boilerplate page."
    raw_text = f"{p1}\n\n{p3}\n\n{p4}\n\n{p5}"
    raw_spans = [
        {"page": 1, "start_char": 0, "end_char": len(p1)},
        {"page": 2, "start_char": len(p1), "end_char": len(p1) + 2},
        {"page": 3, "start_char": len(p1) + 2, "end_char": len(p1) + 2 + len(p3)},
        {"page": 4, "start_char": len(p1) + 2 + len(p3) + 2, "end_char": len(p1) + 2 + len(p3) + 2 + len(p4)},
        {"page": 5, "start_char": len(raw_text) - len(p5), "end_char": len(raw_text)},
    ]
    clean_text = normalize_text(raw_text)
    aligned = align_page_spans_to_normalized_text(raw_text, clean_text, raw_spans)

    assert [s["page"] for s in aligned] == [1, 3, 4, 5]
    assert clean_text[aligned[0]["start_char"]:aligned[0]["end_char"]] == normalize_text(p1)
    assert clean_text[aligned[1]["start_char"]:aligned[1]["end_char"]] == normalize_text(p3)
    assert clean_text[aligned[2]["start_char"]:aligned[2]["end_char"]] == normalize_text(p4)
    assert clean_text[aligned[3]["start_char"]:aligned[3]["end_char"]] == normalize_text(p5)
    # Monotonic non-overlapping spans even for identical pages 4 and 5
    for prev_sp, next_sp in zip(aligned, aligned[1:]):
        assert prev_sp["end_char"] <= next_sp["start_char"]

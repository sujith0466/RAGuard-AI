"""Focused tests for intelligent AI chat title generation (POST /chat/sessions/{id}/auto-title)."""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
import uuid

from fastapi import FastAPI, HTTPException, status
from fastapi.testclient import TestClient
import pytest

from backend.ai.interfaces.llm_provider import LLMRequest, LLMResponse
from backend.core.exceptions import LLMProviderException
from backend.modules.chat.api.dependencies import (
    get_chat_repository,
    require_active_workspace_member,
)
from backend.ai.api.dependencies import get_llm_manager
from backend.modules.chat.api.routes import router as chat_router
from backend.modules.chat.repositories.chat_repository import ChatRepository
from backend.modules.chat.services.chat_title_service import (
    ChatTitleService,
    is_default_chat_title,
    validate_and_normalize_title,
)


def _make_session(title: str = "New Chat", tenant_id: str | None = None, user_id: str | None = None):
    now = datetime.now(UTC)
    return SimpleNamespace(
        id=str(uuid.uuid4()),
        tenant_id=tenant_id or str(uuid.uuid4()),
        user_id=user_id or str(uuid.uuid4()),
        title=title,
        pinned=False,
        archived=False,
        created_at=now,
        updated_at=now,
    )


def _make_msg(session_id: str, role: str, text: str, status_val: str | None = None):
    return SimpleNamespace(
        id=str(uuid.uuid4()),
        session_id=session_id,
        role=role,
        message=text,
        metadata_json={"status": status_val} if status_val else None,
        created_at=datetime.now(UTC),
    )


def test_validate_and_normalize_title():
    assert is_default_chat_title("New Chat") is True
    assert is_default_chat_title("Untitled Chat") is True
    assert is_default_chat_title("   ") is True
    assert is_default_chat_title("API Authentication Standards") is False

    assert validate_and_normalize_title('  "Title: API Authentication Standards."  ') == "API Authentication Standards"
    assert validate_and_normalize_title("**Data Retention Policy Overview**") == "Data Retention Policy Overview"
    assert validate_and_normalize_title("API\x00 Auth\u202e Standards") == "API Auth Standards"
    assert validate_and_normalize_title("") is None
    assert validate_and_normalize_title("New Chat") is None
    assert validate_and_normalize_title("Summary") is None
    assert validate_and_normalize_title("SingleWord") is None


@pytest.mark.asyncio
async def test_auto_title_generates_and_persists_semantic_title():
    session_obj = _make_session("New Chat")
    msgs = [
        _make_msg(session_obj.id, "user", "Retrieve internal API authentication and token lifecycle standards."),
        _make_msg(session_obj.id, "assistant", "Internal APIs use short-lived JWTs with rotating refresh tokens."),
    ]
    updated_session = SimpleNamespace(**{**session_obj.__dict__, "title": "API Authentication Standards"})

    repo = MagicMock(spec=ChatRepository)
    repo.get_session = AsyncMock(return_value=session_obj)
    repo.get_first_exchange_messages = AsyncMock(return_value=msgs)
    repo.set_title_if_default = AsyncMock(return_value=updated_session)

    llm_manager = MagicMock()
    llm_manager.generate = AsyncMock(
        return_value=LLMResponse(
            content="API Authentication Standards",
            input_tokens=40,
            output_tokens=4,
            model_used="gemini-2.0-flash-lite",
        )
    )

    service = ChatTitleService()
    result = await service.generate_and_persist_title(
        session_id=session_obj.id,
        tenant_id=session_obj.tenant_id,
        user_id=session_obj.user_id,
        repo=repo,
        llm_manager=llm_manager,
    )

    assert result.title == "API Authentication Standards"
    llm_manager.generate.assert_awaited_once()
    llm_req: LLMRequest = llm_manager.generate.call_args[0][0]
    assert llm_req.use_lite_model is True
    assert llm_req.max_output_tokens == 32
    repo.set_title_if_default.assert_awaited_once()


@pytest.mark.asyncio
async def test_auto_title_skips_llm_if_already_named_or_manually_renamed():
    session_obj = _make_session("Custom Legal Review")
    repo = MagicMock(spec=ChatRepository)
    repo.get_session = AsyncMock(return_value=session_obj)
    llm_manager = MagicMock()
    llm_manager.generate = AsyncMock()

    service = ChatTitleService()
    result = await service.generate_and_persist_title(
        session_id=session_obj.id,
        tenant_id=session_obj.tenant_id,
        user_id=session_obj.user_id,
        repo=repo,
        llm_manager=llm_manager,
    )

    assert result.title == "Custom Legal Review"
    llm_manager.generate.assert_not_awaited()


@pytest.mark.asyncio
async def test_auto_title_rejects_session_without_completed_exchange():
    session_obj = _make_session("New Chat")
    msgs = [
        _make_msg(session_obj.id, "user", "Hello"),
        _make_msg(session_obj.id, "assistant", "Failed", status_val="ERROR"),
    ]
    repo = MagicMock(spec=ChatRepository)
    repo.get_session = AsyncMock(return_value=session_obj)
    repo.get_first_exchange_messages = AsyncMock(return_value=msgs)
    llm_manager = MagicMock()
    llm_manager.generate = AsyncMock()

    service = ChatTitleService()
    with pytest.raises(HTTPException) as exc_info:
        await service.generate_and_persist_title(
            session_id=session_obj.id,
            tenant_id=session_obj.tenant_id,
            user_id=session_obj.user_id,
            repo=repo,
            llm_manager=llm_manager,
        )
    assert exc_info.value.status_code == status.HTTP_409_CONFLICT
    llm_manager.generate.assert_not_awaited()


@pytest.mark.asyncio
async def test_auto_title_rejects_empty_or_invalid_llm_output_without_persisting():
    session_obj = _make_session("New Chat")
    msgs = [
        _make_msg(session_obj.id, "user", "What is our SLA?"),
        _make_msg(session_obj.id, "assistant", "Our SLA is 99.9% uptime."),
    ]
    repo = MagicMock(spec=ChatRepository)
    repo.get_session = AsyncMock(return_value=session_obj)
    repo.get_first_exchange_messages = AsyncMock(return_value=msgs)
    repo.set_title_if_default = AsyncMock()

    llm_manager = MagicMock()
    llm_manager.generate = AsyncMock(
        return_value=LLMResponse(content="New Chat", input_tokens=10, output_tokens=2, model_used="lite")
    )

    service = ChatTitleService()
    with pytest.raises(HTTPException) as exc_info:
        await service.generate_and_persist_title(
            session_id=session_obj.id,
            tenant_id=session_obj.tenant_id,
            user_id=session_obj.user_id,
            repo=repo,
            llm_manager=llm_manager,
        )
    assert exc_info.value.status_code == status.HTTP_502_BAD_GATEWAY
    repo.set_title_if_default.assert_not_awaited()


@pytest.mark.asyncio
async def test_auto_title_handles_provider_failure_for_safe_retry():
    session_obj = _make_session("New Chat")
    msgs = [
        _make_msg(session_obj.id, "user", "Explain GDPR deletion"),
        _make_msg(session_obj.id, "assistant", "Users can request erasure within 30 days."),
    ]
    repo = MagicMock(spec=ChatRepository)
    repo.get_session = AsyncMock(return_value=session_obj)
    repo.get_first_exchange_messages = AsyncMock(return_value=msgs)

    llm_manager = MagicMock()
    llm_manager.generate = AsyncMock(side_effect=LLMProviderException("Provider overloaded", status_code=503))

    service = ChatTitleService()
    with pytest.raises(HTTPException) as exc_info:
        await service.generate_and_persist_title(
            session_id=session_obj.id,
            tenant_id=session_obj.tenant_id,
            user_id=session_obj.user_id,
            repo=repo,
            llm_manager=llm_manager,
        )
    assert exc_info.value.status_code == status.HTTP_503_SERVICE_UNAVAILABLE


@pytest.mark.asyncio
async def test_set_title_if_default_preserves_concurrent_manual_rename():
    session_obj = _make_session("Manually Renamed Title")
    mock_db = AsyncMock()
    exec_result = MagicMock()
    exec_result.scalars.return_value.first.return_value = session_obj
    mock_db.execute = AsyncMock(return_value=exec_result)

    repo = ChatRepository(mock_db)
    result = await repo.set_title_if_default(
        session_id=session_obj.id,
        tenant_id=session_obj.tenant_id,
        user_id=session_obj.user_id,
        new_title="AI Generated Title",
        is_default_fn=is_default_chat_title,
    )

    assert result.title == "Manually Renamed Title"
    mock_db.commit.assert_not_awaited()


def test_auto_title_route_enforces_auth_ownership_and_workspace_isolation():
    app = FastAPI()
    app.include_router(chat_router, prefix="/api/v1")

    # 1. Unauthenticated request is rejected
    from backend.core.exceptions.auth import AuthenticationException

    client = TestClient(app)
    with pytest.raises(AuthenticationException):
        client.post(f"/api/v1/chat/sessions/{uuid.uuid4()}/auto-title")

    # 2. Cross-user / cross-workspace ownership rejection returns 404
    session_id = str(uuid.uuid4())
    mock_repo = MagicMock(spec=ChatRepository)
    mock_repo.get_session = AsyncMock(
        side_effect=HTTPException(status_code=404, detail="Chat session not found or access denied.")
    )
    mock_llm = MagicMock()

    app.dependency_overrides[require_active_workspace_member] = lambda: SimpleNamespace(
        id=uuid.uuid4(), tenant_id=str(uuid.uuid4())
    )
    app.dependency_overrides[get_chat_repository] = lambda: mock_repo
    app.dependency_overrides[get_llm_manager] = lambda: mock_llm

    resp2 = client.post(f"/api/v1/chat/sessions/{session_id}/auto-title")
    assert resp2.status_code == 404

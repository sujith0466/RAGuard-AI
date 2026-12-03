from __future__ import annotations

import asyncio
import re
import unicodedata

from fastapi import HTTPException, status
import structlog

from backend.ai.interfaces.llm_provider import LLMRequest
from backend.ai.manager import LLMProviderManager
from backend.core.exceptions import LLMProviderException
from backend.modules.chat.models import ChatSession
from backend.modules.chat.repositories.chat_repository import ChatRepository

logger = structlog.get_logger(__name__)

_DEFAULT_TITLES = {"new chat", "untitled chat"}
_GENERIC_OUTPUTS = {
    "new chat",
    "untitled chat",
    "chat",
    "conversation",
    "title",
    "chat title",
    "ai assistant",
    "assistant",
    "summary",
    "question",
    "query",
    "help",
}

_TITLE_SYSTEM_INSTRUCTION = (
    "You generate concise, natural 3 to 7 word topic titles for enterprise chat conversations. "
    "Describe the core subject and intent of the conversation. "
    "Do not copy or truncate the full question. "
    "Return only the plain title text with no quotes, no markdown, no prefixes, and no trailing punctuation."
)


def is_default_chat_title(title: str | None) -> bool:
    """Return True when a session title is empty or still a default placeholder."""
    normalized = (title or "").strip().lower()
    return not normalized or normalized in _DEFAULT_TITLES


def validate_and_normalize_title(raw_title: str | None) -> str | None:
    """Validate and normalize an LLM-generated title; return None if invalid/generic."""
    if not raw_title or not isinstance(raw_title, str):
        return None

    # Take first non-empty line if model emitted extra commentary
    lines = [line.strip() for line in raw_title.splitlines() if line.strip()]
    if not lines:
        return None
    # Strip ASCII control chars and Unicode format/bidi characters (Cf)
    candidate = "".join(
        ch for ch in lines[0]
        if ord(ch) >= 32 and ord(ch) != 127 and unicodedata.category(ch) != "Cf"
    )

    # Strip wrapping quotes/markdown first, then common prefixes like "Title:"
    candidate = candidate.strip(" \t\r\n\"'`#*_-")
    candidate = re.sub(r"^(?:title|topic|subject)\s*:\s*", "", candidate, flags=re.IGNORECASE)
    candidate = candidate.strip(" \t\r\n\"'`#*_-")
    candidate = re.sub(r"\s+", " ", candidate).strip()
    candidate = candidate.rstrip(".,:;!?")
    candidate = candidate.strip(" \t\"'`#*_-")

    words = candidate.split()
    if len(words) > 10:
        candidate = " ".join(words[:7]).rstrip(".,:;!?")
        words = candidate.split()

    if not candidate or len(candidate) < 3 or len(candidate) > 80:
        return None

    if candidate.lower() in _GENERIC_OUTPUTS:
        return None

    if len(words) < 2:
        return None

    return candidate


class ChatTitleService:
    """Generates and persists semantic initial titles for chat sessions."""

    def __init__(self, timeout_seconds: float = 15.0) -> None:
        self._timeout_seconds = timeout_seconds

    async def generate_and_persist_title(
        self,
        *,
        session_id: str,
        tenant_id: str,
        user_id: str,
        repo: ChatRepository,
        llm_manager: LLMProviderManager,
    ) -> ChatSession:
        """Generate a concise AI title for an eligible session without invoking RAG."""
        session_obj = await repo.get_session(
            session_id=session_id,
            tenant_id=tenant_id,
            user_id=user_id,
            include_messages=False,
        )

        # Idempotent fast-path: never overwrite existing or manually renamed titles
        if not is_default_chat_title(session_obj.title):
            return session_obj

        messages = await repo.get_first_exchange_messages(
            session_id=session_id,
            tenant_id=tenant_id,
            user_id=user_id,
            limit=10,
        )
        first_user = next(
            (m for m in messages if m.role == "user" and (m.message or "").strip()),
            None,
        )
        first_assistant = next(
            (
                m
                for m in messages
                if m.role == "assistant"
                and (m.message or "").strip()
                and not ((m.metadata_json or {}).get("status") == "ERROR")
            ),
            None,
        )

        if not first_user or not first_assistant:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Session does not yet have a completed exchange for title generation.",
            )

        prompt = (
            f"User query: {first_user.message.strip()[:500]}\n"
            f"Assistant response excerpt: {first_assistant.message.strip()[:500]}\n\n"
            "Concise 3-7 word topic title:"
        )

        request = LLMRequest(
            prompt=prompt,
            system_instruction=_TITLE_SYSTEM_INSTRUCTION,
            temperature=0.2,
            max_output_tokens=32,
            tenant_id=tenant_id,
            use_lite_model=True,
        )

        try:
            response = await asyncio.wait_for(
                llm_manager.generate(request),
                timeout=self._timeout_seconds,
            )
        except TimeoutError as exc:
            logger.warning("Auto-title LLM generation timed out", session_id=session_id)
            raise HTTPException(
                status_code=status.HTTP_504_GATEWAY_TIMEOUT,
                detail="Title generation timed out. Please retry.",
            ) from exc
        except LLMProviderException as exc:
            logger.warning(
                "Auto-title LLM generation failed",
                session_id=session_id,
                error=str(exc),
            )
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Title generation temporarily unavailable.",
            ) from exc

        normalized_title = validate_and_normalize_title(response.content)
        if not normalized_title:
            logger.warning(
                "Auto-title LLM returned invalid or generic output",
                session_id=session_id,
            )
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Generated chat title was invalid.",
            )

        return await repo.set_title_if_default(
            session_id=session_id,
            tenant_id=tenant_id,
            user_id=user_id,
            new_title=normalized_title,
            is_default_fn=is_default_chat_title,
        )

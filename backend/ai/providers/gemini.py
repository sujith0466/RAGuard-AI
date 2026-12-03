"""Google Gemini LLM provider implementation.

Implements the LLMProvider interface for Google's Gemini models.
Business logic never imports this directly — it always uses the interface
and the factory to obtain a provider instance.
"""

from collections.abc import AsyncIterator
from typing import Any

import google.generativeai as genai
import structlog

from backend.core.config import get_settings
from backend.core.exceptions import LLMProviderException

from ..interfaces.llm_provider import LLMProvider, LLMRequest, LLMResponse

logger = structlog.get_logger(__name__)


def _classify_gemini_status(exc: Exception) -> int | None:
    """Map Gemini/gRPC exceptions to HTTP-equivalent status codes for retry logic."""
    name = type(exc).__name__.lower()
    msg = str(exc).lower()
    if "resourceexhausted" in name or "429" in msg or "quota" in msg or "rate limit" in msg or "rate_limit" in msg:
        return 429
    if "serviceunavailable" in name or "503" in msg or "unavailable" in msg:
        return 503
    if "deadlineexceeded" in name or "timeout" in msg or "504" in msg:
        return 504
    if "internal" in name or "500" in msg:
        return 500
    return None


class GeminiProvider(LLMProvider):
    """Google Gemini implementation of LLMProvider.

    Uses google-generativeai SDK. Applies the principle of using cheaper
    'lite' models for classification tasks and the full model for generation.
    """

    def __init__(self) -> None:
        settings = get_settings()
        genai.configure(api_key=settings.gemini.api_key)
        self._settings = settings.gemini
        self._primary_model_name = settings.gemini.model
        self._lite_model_name = settings.gemini.lite_model
        self.last_usage: dict[str, int] | None = None
        self.last_model_used: str | None = None

    def _get_model(
        self,
        use_lite: bool = False,
        system_instruction: str | None = None,
        model_override: str | None = None,
    ) -> genai.GenerativeModel:
        model_name = (
            model_override.strip()
            if model_override and model_override.strip()
            else (self._lite_model_name if use_lite else self._primary_model_name)
        )
        kwargs: dict[str, Any] = {
            "model_name": model_name,
            "generation_config": genai.GenerationConfig(
                temperature=self._settings.temperature,
                max_output_tokens=self._settings.max_output_tokens,
            ),
        }
        if system_instruction:
            kwargs["system_instruction"] = system_instruction
        return genai.GenerativeModel(**kwargs)

    def _build_contents(self, request: LLMRequest) -> Any:
        if not request.conversation_history:
            return request.prompt

        raw_turns: list[dict[str, str]] = []
        for turn in request.conversation_history:
            if not isinstance(turn, dict):
                continue
            role = turn.get("role")
            content = turn.get("content") or turn.get("message")
            if role in ("user", "assistant") and content and isinstance(content, str) and content.strip():
                gemini_role = "user" if role == "user" else "model"
                raw_turns.append({"role": gemini_role, "text": content.strip()})

        raw_turns.append({"role": "user", "text": request.prompt})

        # CHAT-006: Merge consecutive same-role turns so roles strictly alternate
        contents: list[dict[str, Any]] = []
        for t in raw_turns:
            if contents and contents[-1]["role"] == t["role"]:
                contents[-1]["parts"][0] += f"\n\n{t['text']}"
            else:
                contents.append({"role": t["role"], "parts": [t["text"]]})

        # Ensure conversation begins with a user turn as required by Gemini API
        if contents and contents[0]["role"] != "user":
            contents.insert(0, {"role": "user", "parts": ["Hello."]})

        return contents

    async def generate(self, request: LLMRequest) -> LLMResponse:
        """Generate a response using the Gemini API.

        Raises:
            LLMProviderException: On any API error or timeout.
        """
        model_override = getattr(request, "model", None)
        model = self._get_model(
            use_lite=request.use_lite_model,
            system_instruction=request.system_instruction,
            model_override=model_override,
        )
        model_name = (
            model_override.strip()
            if model_override and model_override.strip()
            else (self._lite_model_name if request.use_lite_model else self._primary_model_name)
        )

        generation_config = genai.GenerationConfig(
            temperature=(
                request.temperature
                if request.temperature is not None
                else self._settings.temperature
            ),
            max_output_tokens=(
                request.max_output_tokens
                if request.max_output_tokens is not None
                else self._settings.max_output_tokens
            ),
        )

        contents = self._build_contents(request)

        try:
            import asyncio

            response = await asyncio.to_thread(
                model.generate_content,
                contents=contents,
                generation_config=generation_config,
                request_options={"timeout": self._settings.request_timeout},
            )
        except Exception as exc:
            logger.error("Gemini API error", error=str(exc), model=model_name)
            raise LLMProviderException(
                message="Gemini provider generation failed.",
                detail={"model": model_name},
                status_code=_classify_gemini_status(exc),
            ) from exc

        text = response.text or ""
        usage = response.usage_metadata

        return LLMResponse(
            content=text,
            input_tokens=usage.prompt_token_count if usage else 0,
            output_tokens=usage.candidates_token_count if usage else 0,
            model_used=model_name,
        )

    async def stream(self, request: LLMRequest) -> AsyncIterator[str]:
        """Stream tokens from Gemini without blocking the asyncio event loop.

        The Gemini SDK returns a synchronous gRPC streaming iterator. Running
        ``for chunk in response`` directly in an async function blocks the event
        loop for the entire generation duration, starving all concurrent requests.

        This implementation offloads the synchronous iteration to a thread-pool
        worker via ``asyncio.to_thread`` and bridges the results back to an async
        generator through an ``asyncio.Queue``.  All Gemini request parameters,
        model selection, response parsing, and error semantics are preserved.
        """
        import asyncio
        import threading

        self.last_usage = None
        model_override = getattr(request, "model", None)
        resolved_model = (
            model_override.strip()
            if model_override and model_override.strip()
            else (self._lite_model_name if request.use_lite_model else self._primary_model_name)
        )
        self.last_model_used = resolved_model
        model = self._get_model(
            use_lite=request.use_lite_model,
            system_instruction=request.system_instruction,
            model_override=model_override,
        )
        contents = self._build_contents(request)
        generation_config = genai.GenerationConfig(
            temperature=(
                request.temperature
                if request.temperature is not None
                else self._settings.temperature
            ),
            max_output_tokens=(
                request.max_output_tokens
                if request.max_output_tokens is not None
                else self._settings.max_output_tokens
            ),
        )

        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[str | Exception | None] = asyncio.Queue()
        # Threading event lets the async generator signal cancellation to the
        # worker thread so it stops iterating early.
        cancel_flag = threading.Event()

        def _run_sync() -> None:
            """Synchronous worker: calls Gemini SDK and drains the iterator."""
            try:
                response = model.generate_content(
                    contents=contents,
                    generation_config=generation_config,
                    request_options={"timeout": self._settings.request_timeout},
                    stream=True,
                )
                for chunk in response:
                    if cancel_flag.is_set():
                        break
                    usage = getattr(chunk, "usage_metadata", None)
                    if usage:
                        self.last_usage = {
                            "prompt_tokens": int(getattr(usage, "prompt_token_count", 0) or 0),
                            "completion_tokens": int(getattr(usage, "candidates_token_count", 0) or 0),
                        }
                    if chunk.text:
                        loop.call_soon_threadsafe(queue.put_nowait, chunk.text)
            except Exception as exc:
                loop.call_soon_threadsafe(queue.put_nowait, exc)
            finally:
                loop.call_soon_threadsafe(queue.put_nowait, None)  # sentinel

        task = asyncio.ensure_future(asyncio.to_thread(_run_sync))
        try:
            while True:
                item = await queue.get()
                if item is None:  # sentinel — stream complete
                    break
                if isinstance(item, Exception):
                    logger.error("Gemini streaming error", error=str(item))
                    raise LLMProviderException(
                        message="Gemini provider streaming failed.",
                        status_code=_classify_gemini_status(item),
                    ) from item
                yield item  # str token chunk

        except asyncio.CancelledError:
            # Signal the worker thread to stop iterating.
            cancel_flag.set()
            raise
        finally:
            # Ensure the background task is awaited so no task is leaked.
            if not task.done():
                cancel_flag.set()
                try:
                    await asyncio.wait_for(task, timeout=5.0)
                except (asyncio.TimeoutError, asyncio.CancelledError, Exception):
                    pass


    async def health_check(self) -> bool:
        """Verify Gemini API connectivity with a minimal token generation call."""
        try:
            import asyncio

            model = self._get_model(use_lite=True)
            response = await asyncio.to_thread(
                model.generate_content,
                contents="ping",
                generation_config=genai.GenerationConfig(max_output_tokens=5),
                request_options={"timeout": 10},
            )
            return bool(response.text)
        except Exception as exc:
            logger.warning("Gemini health check failed", error=str(exc))
            return False

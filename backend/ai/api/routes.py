import uuid

from fastapi import APIRouter, Depends, Request, status
from fastapi.responses import StreamingResponse

from backend.ai.api.dependencies import (
    get_ai_wrapper_service,
    get_llm_manager,
    get_namespace_resolver,
)
from backend.ai.manager import LLMProviderManager
from backend.ai.schemas.wrapper_dto import AIWrapperRequest, AIWrapperResponse
from backend.ai.wrapper.namespace import NamespaceResolver
from backend.ai.wrapper.service import AIWrapperService
from backend.api.v1.schemas.common import ResponseMetadata, SuccessResponse
from backend.core.auth.context import UserContext
from backend.core.dependencies.auth import get_current_user, require_role, require_workspace
from backend.core.dependencies.quota import enforce_workspace_quota
from backend.core.permissions.rbac import Role

router = APIRouter(prefix="/ai", tags=["AI Platform Wrapper"])

def _build_metadata(request: Request) -> ResponseMetadata:
    req_id = getattr(request.state, "correlation_id", str(uuid.uuid4()))
    return ResponseMetadata(request_id=req_id)

@router.post("/stream")
async def stream_ai_request(
    dto: AIWrapperRequest,
    request: Request,
    service: AIWrapperService = Depends(get_ai_wrapper_service),
    user: UserContext = Depends(require_workspace()),
    _quota: None = Depends(enforce_workspace_quota(use_isolated_session=True)),
):
    from fastapi import HTTPException
    from backend.api.v1.schemas.sse import SSEMessageDTO
    from backend.modules.security.middleware.evaluators import PolicyViolationError
    from backend.ai.wrapper.service import WorkspaceValidationError

    if not user.tenant_id:
        raise HTTPException(status_code=403, detail="Invalid tenant identifier.")

    correlation_id = getattr(request.state, "correlation_id", str(uuid.uuid4()))
    dto.tenant_id = user.tenant_id

    async def _stream_generator():
        full_text = ""
        final_meta: dict = {}
        llm_invoked = False
        try:
            llm_invoked = True
            async for chunk in service.stream_request(dto, user.id, correlation_id):
                if chunk.text_delta:
                    full_text += chunk.text_delta
                if chunk.is_final and chunk.wrapper_metadata:
                    final_meta = dict(chunk.wrapper_metadata)
                msg = SSEMessageDTO(
                    id=SSEMessageDTO.format_id(correlation_id, chunk.chunk_index),
                    event="chunk",
                    data=chunk.model_dump_json(),
                )
                yield msg.to_sse_string()
                if chunk.is_final:
                    done_msg = SSEMessageDTO(
                        id=SSEMessageDTO.format_id(correlation_id, chunk.chunk_index + 1),
                        event="done",
                        data="{}",
                    )
                    yield done_msg.to_sse_string()
        except WorkspaceValidationError as e:
            llm_invoked = False
            err = SSEMessageDTO.error(
                code="WORKSPACE_VALIDATION_ERROR",
                message=str(e),
                correlation_id=correlation_id,
                recoverable=False,
            )
            yield err.to_sse_string()
        except PolicyViolationError as e:
            err = SSEMessageDTO.error(
                code="POLICY_VIOLATION",
                message=str(e),
                correlation_id=correlation_id,
                recoverable=False,
            )
            yield err.to_sse_string()
        except Exception:
            err = SSEMessageDTO.error(
                code="INTERNAL_ERROR",
                message="An internal error occurred during AI generation.",
                correlation_id=correlation_id,
                recoverable=False,
            )
            yield err.to_sse_string()
        finally:
            if full_text.strip() or (llm_invoked and final_meta):
                await _record_ai_route_usage(
                    workspace_id=dto.workspace_id,
                    tenant_id=str(user.tenant_id),
                    user_id=user.id,
                    query=dto.query,
                    full_text=full_text,
                    final_meta=final_meta,
                    correlation_id=correlation_id,
                )

    return StreamingResponse(
        _stream_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no"
        }
    )

@router.post("/generate", response_model=SuccessResponse[AIWrapperResponse])
async def generate_ai_request(
    dto: AIWrapperRequest,
    request: Request,
    service: AIWrapperService = Depends(get_ai_wrapper_service),
    user: UserContext = Depends(require_workspace()),
    _quota: None = Depends(enforce_workspace_quota(use_isolated_session=True)),
):
    from fastapi import HTTPException
    if not user.tenant_id:
        raise HTTPException(status_code=403, detail="Invalid tenant identifier.")

    # This falls back to stream and accumulates it for non-streaming consumers
    correlation_id = getattr(request.state, "correlation_id", str(uuid.uuid4()))
    dto.tenant_id = user.tenant_id
    dto.stream = False

    content = ""
    citations = []
    reliability = 0.0
    grounded = False
    final_meta: dict = {}

    async for chunk in service.stream_request(dto, user.id, correlation_id):
        content += chunk.text_delta
        if chunk.is_final:
            citations = [c.model_dump() for c in chunk.citations_delta]
            if chunk.wrapper_metadata:
                final_meta = dict(chunk.wrapper_metadata)

            if chunk.wrapper_metadata and "reliability_score" in chunk.wrapper_metadata:
                reliability = chunk.wrapper_metadata["reliability_score"]
            else:
                reliability = 0.5  # Fallback if uncalculated

            grounded = chunk.is_fully_grounded

    await _record_ai_route_usage(
        workspace_id=dto.workspace_id,
        tenant_id=str(user.tenant_id),
        user_id=user.id,
        query=dto.query,
        full_text=content,
        final_meta=final_meta,
        correlation_id=correlation_id,
    )

    resp = AIWrapperResponse(
        content=content,
        is_fully_grounded=grounded,
        reliability_score=reliability,
        citations=citations
    )

    return SuccessResponse[AIWrapperResponse](
        data=resp,
        metadata=_build_metadata(request)
    )


async def _record_ai_route_usage(
    *,
    workspace_id: uuid.UUID | None,
    tenant_id: str,
    user_id: uuid.UUID | None,
    query: str,
    full_text: str,
    final_meta: dict,
    correlation_id: str,
) -> None:
    """Record durable token usage and pricing for /ai/stream and /ai/generate."""
    import asyncio
    try:
        ws_uuid = workspace_id or (uuid.UUID(tenant_id) if tenant_id else None)
        if not ws_uuid:
            return
        from backend.modules.analytics.services.pricing import ModelPricingService
        from backend.modules.analytics.services.quota import QuotaGovernor

        usage = final_meta.get("usage") or {}
        prompt_tok = int(final_meta.get("prompt_tokens") or usage.get("prompt_tokens") or max(1, len(query.split()) * 2))
        comp_tok = int(final_meta.get("completion_tokens") or usage.get("completion_tokens") or max(1, len(full_text.split()) * 2))
        resolved_model = str(final_meta.get("model") or final_meta.get("model_name") or "default")
        resolved_provider = str(final_meta.get("provider") or "default")

        cost_result = ModelPricingService().calculate_cost(
            provider=resolved_provider,
            model_name=resolved_model,
            prompt_tokens=prompt_tok,
            completion_tokens=comp_tok,
        )
        await asyncio.shield(
            QuotaGovernor().record_token_usage(
                workspace_id=ws_uuid,
                tenant_id=tenant_id,
                prompt_tokens=prompt_tok,
                completion_tokens=comp_tok,
                correlation_id=correlation_id,
                provider=resolved_provider,
                model_name=resolved_model,
                total_cost_usd=cost_result.total_cost_usd,
                user_id=user_id,
            )
        )
    except Exception:
        pass

@router.get("/health")
async def ai_health(
    request: Request,
    manager: LLMProviderManager = Depends(get_llm_manager),
    user: UserContext = Depends(require_role(Role.PLATFORM_ADMIN))
):
    health_data = await manager.detailed_health_check()
    return SuccessResponse(
        data=health_data,
        metadata=_build_metadata(request)
    )

@router.get("/capabilities")
async def ai_capabilities(
    request: Request,
    user: UserContext = Depends(get_current_user)
):
    from backend.core.config import get_settings
    settings = get_settings()
    data = {
        "v1_engine_enabled": settings.v1_engine.enabled,
        "streaming_supported": True,
        "models": settings.ai.priority_list
    }
    return SuccessResponse(data=data, metadata=_build_metadata(request))

@router.delete("/cache/namespace", status_code=status.HTTP_204_NO_CONTENT)
async def delete_namespace_cache(
    user: UserContext = Depends(require_role(Role.PLATFORM_ADMIN)),
    resolver: NamespaceResolver = Depends(get_namespace_resolver)
):
    cache_key = f"raguard:{user.tenant_id}:namespace:binding"
    await resolver.redis.delete(cache_key)

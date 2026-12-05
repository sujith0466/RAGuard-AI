"""Prometheus metrics scraping route.

Provides the production-ready Prometheus metrics scraping endpoint serving
counters, histograms, and gauges in standard Prometheus text format (`CONTENT_TYPE_LATEST`).
"""

import hmac
import os

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status

from backend.observability.metrics import get_metrics_content_type, get_metrics_output

router = APIRouter(tags=["Monitoring & Metrics"])


async def require_metrics_access(request: Request) -> None:
    """Protect Prometheus metrics with METRICS_AUTH_TOKEN or authenticated PLATFORM_ADMIN in non-test envs."""
    env_val = (os.getenv("APP_ENVIRONMENT") or os.getenv("ENVIRONMENT") or "development").strip().lower()
    configured_token = (os.getenv("METRICS_AUTH_TOKEN") or "").strip()
    auth_header = request.headers.get("Authorization", "")

    if configured_token:
        expected = f"Bearer {configured_token}"
        if not hmac.compare_digest(auth_header, expected):
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Metrics authentication required")
        return

    if env_val in ("test", "testing"):
        return

    user_ctx = getattr(request.state, "user_context", None)
    role_val = str(getattr(user_ctx, "role", "")).lower()
    if user_ctx and not getattr(user_ctx, "demo_simulated", False) and role_val.endswith("platform_admin"):
        from backend.core.dependencies.auth import is_verified_platform_admin
        from backend.database.engine import get_async_session

        async for session in get_async_session():
            if await is_verified_platform_admin(session, user_ctx):
                return
            break

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Metrics endpoint requires METRICS_AUTH_TOKEN or PLATFORM_ADMIN authentication",
    )


@router.get(
    "/metrics",
    summary="Prometheus Metrics Scraper",
    description="Expose production Prometheus text format metrics across all RAGuard AI modules.",
    response_class=Response,
    dependencies=[Depends(require_metrics_access)],
)
@router.get(
    "/api/v1/metrics",
    summary="Prometheus Metrics Scraper (API v1 Alias)",
    description="Expose production Prometheus text format metrics at canonical /api/v1/metrics path.",
    response_class=Response,
    dependencies=[Depends(require_metrics_access)],
)
async def get_prometheus_metrics() -> Response:
    """Return latest system and AI pipeline metrics in Prometheus format."""
    output = get_metrics_output()
    content_type = get_metrics_content_type()
    return Response(content=output, media_type=content_type)

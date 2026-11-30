"""Veritas RAG — Application Factory.

The create_app() function is the single entry point for constructing the
FastAPI application. It is responsible for:

1. Loading and validating configuration
2. Configuring structured logging
3. Registering all middleware (in correct order)
4. Registering all exception handlers
5. Mounting all API routers
6. Setting up lifespan events (infrastructure client initialization)

The application is constructed via a factory function (rather than a module-level
instance) so that it can be constructed fresh for each test run, preventing state
leakage between tests.

Usage:
    # ASGI entry point (uvicorn / gunicorn)
    app = create_app()

    # Tests
    from fastapi.testclient import TestClient
    client = TestClient(create_app())
"""

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
import sys

if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
import structlog

from backend.core.auth.middleware import JWTAuthenticationMiddleware
from backend.core.config import get_settings
from backend.core.events import get_dispatcher
from backend.core.exceptions import get_exception_handlers
from backend.core.logging import RequestLoggingMiddleware, configure_logging
from backend.core.middleware import (
    AdmissionControlMiddleware,
    CorrelationIDMiddleware,
    ObservabilityMiddleware,
    SecurityHeadersMiddleware,
    SSEConcurrencyLimiterMiddleware,
    TrustedProxyMiddleware,
    WorkspaceProvisioningGuardMiddleware,
)
from backend.observability.tracing import init_tracer

logger = structlog.get_logger(__name__)


# ── Lifespan ──────────────────────────────────────────────────────────────────


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Manage application lifespan — startup and shutdown events.

    Startup:
    - Log configuration summary
    - Initialize OpenTelemetry tracer
    - (M2) Initialize database connection pool
    - (M2) Initialize Redis client
    - (M2) Initialize Qdrant client
    - Publish SYSTEM_STARTUP_COMPLETED event

    Shutdown:
    - Publish SYSTEM_SHUTDOWN_INITIATED event
    - (M2) Close database connection pool
    - (M2) Close Redis connection
    """
    settings = get_settings()
    dispatcher = get_dispatcher()

    # ── STARTUP ────────────────────────────────────────────────────────────────
    logger.info(
        "Veritas RAG starting",
        app_name=settings.app.name,
        version=settings.app.version,
        environment=settings.app.environment,
        debug=settings.app.debug,
    )

    init_tracer(
        app_name=settings.observability.service_name,
        environment=settings.app.environment,
        otlp_endpoint=settings.observability.otlp_endpoint,
        sample_rate=settings.observability.sample_rate,
    )

    if settings.observability.tracing_enabled:
        from backend.observability.tracing.tracer import auto_instrument_clients

        auto_instrument_clients()

    from backend.ai.providers.v1_engine.client import V1EngineClient
    from backend.cache.client import close_cache, get_redis_pool
    from backend.database.engine import close_db
    from backend.database.init_db import init_db
    from backend.vector_db.client import close_vector_db, get_qdrant_client

    logger.info("Initializing infrastructure clients (PostgreSQL, Redis, Qdrant)")
    await init_db()
    get_redis_pool()
    get_qdrant_client()

    logger.info("Initializing V1 Engine Client")
    await V1EngineClient.initialize()

    # ── VALIDATE STARTUP CONTRACTS ──────────────────────────────────────────────
    from backend.core.startup_validator import run_startup_validation
    await run_startup_validation()

    logger.info(
        "Feature flags",
        retry_engine=settings.features.enable_retry_engine,
        reflection=settings.features.enable_reflection,
        evaluation=settings.features.enable_evaluation,
        analytics=settings.features.enable_analytics,
    )

    # Publish startup event so any registered handlers can react
    from backend.core.auth.seed import seed_demo_user

    await seed_demo_user()

    # NOTE: EventDispatcher is initialized and handlers can be registered here.
    from backend.modules.retrieval.events.handlers import register_retrieval_event_handlers
    from backend.services.workspace.handlers import register_workspace_event_handlers

    register_retrieval_event_handlers()
    register_workspace_event_handlers()

    # Final application initialization log
    from backend.api.v1.routes.health import mark_startup_complete, reset_startup_state

    mark_startup_complete()
    logger.info("Veritas RAG startup complete")

    yield  # Application is running

    # ── SHUTDOWN ───────────────────────────────────────────────────────────────
    reset_startup_state()
    logger.info("Veritas RAG shutting down")

    await dispatcher.shutdown(timeout=5.0)

    logger.info("Closing infrastructure connections")
    await close_db()
    await close_cache()
    await close_vector_db()
    await V1EngineClient.close()

    from backend.observability.tracing.tracer import shutdown_tracer

    shutdown_tracer()

    logger.info("Veritas RAG shutdown complete")


# ── Application Factory ────────────────────────────────────────────────────────


def create_app() -> FastAPI:
    """Construct and return the fully configured FastAPI application.

    Returns:
        A FastAPI application instance ready to serve requests.
    """
    settings = get_settings()

    # ── 1. Configure logging (must be first) ─────────────────────────────────
    configure_logging(
        log_level=settings.logging.level,
        log_format=settings.logging.format,
    )

    # ── 2. Create FastAPI instance ────────────────────────────────────────────
    app = FastAPI(
        title=settings.app.name,
        description=(
            "Veritas RAG — An Enterprise Knowledge Reliability Platform for "
            "Self-Correcting Retrieval-Augmented Generation."
        ),
        version=settings.app.version,
        docs_url="/docs",
        redoc_url="/redoc",
        openapi_url="/openapi.json",
        lifespan=lifespan,
    )

    # ── 3. Register exception handlers ───────────────────────────────────────
    for exc_class, handler in get_exception_handlers():
        app.add_exception_handler(exc_class, handler)

    # ── 4. Register middleware (LIFO — last registered = first executed) ──────
    # Order of execution on request:
    #   CORS → CorrelationID → Observability → SecurityHeaders → RequestLogging → Route handler

    # SSE Concurrency Limiter (innermost protection for streaming connections)
    app.add_middleware(
        SSEConcurrencyLimiterMiddleware,
        max_concurrent_streams=settings.security.max_concurrent_sse_streams,
    )

    # Crash-Safe Admission Control Middleware (rejects mutating requests during maintenance)
    app.add_middleware(AdmissionControlMiddleware)

    # Request/response logging (innermost — has access to correlation ID and client IP)
    app.add_middleware(
        RequestLoggingMiddleware,
        log_requests=settings.logging.log_requests,
    )

    # Workspace Provisioning Guard (WP-10 / Option 2: locks unready workspaces with HTTP 423)
    app.add_middleware(WorkspaceProvisioningGuardMiddleware)

    # JWT Authentication middleware (protects routes, checks blocklist)
    app.add_middleware(JWTAuthenticationMiddleware)

    # Security response headers
    app.add_middleware(
        SecurityHeadersMiddleware,
        is_production=settings.app.is_production,
    )

    # Observability metrics and OpenTelemetry span (runs inside CorrelationID)
    app.add_middleware(ObservabilityMiddleware)

    # Correlation ID (must run before observability and logging)
    app.add_middleware(CorrelationIDMiddleware)

    # Trusted Proxy Resolution (resolves client_ip from X-Forwarded-For behind verified proxies)
    app.add_middleware(
        TrustedProxyMiddleware,
        trusted_proxies=settings.security.trusted_proxy_networks,
    )

    # CORS — outermost middleware to handle preflight correctly and never drop headers on 500s
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.security.cors_origins,
        allow_credentials=settings.security.cors_allow_credentials,
        allow_methods=settings.security.cors_allow_methods,
        allow_headers=settings.security.cors_allow_headers,
    )

    # ── 5. Mount API routers ──────────────────────────────────────────────────
    _register_routes(app)

    # ── 6. Auto-instrument FastAPI if tracing enabled ─────────────────────────
    if settings.observability.tracing_enabled:
        from backend.observability.tracing.tracer import auto_instrument_app

        auto_instrument_app(app)

    return app


def _register_routes(app: FastAPI) -> None:
    """Mount all API version routers and root telemetry onto the application."""
    from backend.api.v1.router import api_v1_router
    from backend.api.v1.routes.health import router as health_router
    from backend.observability.monitoring import router as metrics_router

    app.include_router(health_router)
    app.include_router(api_v1_router, prefix="/api/v1")
    app.include_router(metrics_router)

    from backend.core.landing import router as landing_router

    app.include_router(landing_router)

    from fastapi.responses import Response

    @app.get("/ready", tags=["Health"], include_in_schema=False)
    async def ready_probe():
        """Root readiness probe for Kubernetes ingress and load balancers (OBS-001)."""
        from backend.api.v1.routes.health import readiness
        return await readiness()

    @app.get("/favicon.ico", include_in_schema=False)
    async def favicon():
        return Response(status_code=204)


# Expose app for ASGI servers (e.g. uvicorn backend.main:app)
app = create_app()

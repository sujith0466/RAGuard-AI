"""Celery application factory for Veritas RAG.

Configures the Celery app with Redis as broker and result backend.
No tasks are registered in Milestone 1 — this is broker configuration only.

Task queues (reserved for future milestones):
- default         : General-purpose tasks
- ingestion       : Document ingestion and embedding pipeline
- evaluation      : Golden-set evaluation runs
- health          : Knowledge health scheduled scans
- ai              : LLM calls that benefit from dedicated worker pools
"""

from celery import Celery

from backend.core.config import get_settings


def create_celery_app() -> Celery:
    """Create and configure the Celery application instance."""
    settings = get_settings()

    app = Celery(
        "raguard",
        broker=settings.redis.celery_broker_url,
        backend=settings.redis.celery_result_backend,
        include=[
            "backend.document.workers.ingestion",
            "backend.document.workers.processing_job_worker",
            "backend.document.workers.metadata_sync",
            "backend.modules.chunking.workers.tasks",
            "backend.modules.embedding.workers.tasks",
            "backend.modules.vector.workers.tasks",
            "backend.modules.retrieval.workers.tasks",
            "backend.modules.knowledge_health.workers.tasks",
            "backend.modules.reliability.workers.tasks",
            "backend.tasks.folders",
            "backend.tasks.emails",
            "backend.tasks.webhooks",
            "backend.tasks.quota",
            "backend.modules.analytics.workers.quota_alerts",
            "backend.tasks.retention",
            "backend.document.workers.archive",
            "backend.document.workers.watchdog_worker",
            "backend.tasks.join_code_notifications",
            "backend.tasks.ownership_transfers",
            "backend.tasks.dns_verification",
            "backend.tasks.idp_health",
        ],
    )

    app.conf.update(
        # Serialisation
        task_serializer="json",
        result_serializer="json",
        accept_content=["json"],
        # Timezone
        timezone="UTC",
        enable_utc=True,
        # Task behaviour
        task_acks_late=True,
        task_reject_on_worker_lost=True,
        # Result expiry: 24 hours
        result_expires=86_400,
        # Rate limiting (unset globally to avoid throttling internal pipeline stages)
        task_default_rate_limit=None,
        task_default_queue="default",
        # Worker performance and limits (PERF-003)
        worker_prefetch_multiplier=1,
        task_soft_time_limit=300,
        task_time_limit=360,
        task_routes={
            "folders.cascade_soft_delete_subtree": {"queue": "high"},
            "folders.cascade_restore_subtree": {"queue": "medium"},
            "folders.cascade_move_subtree": {"queue": "folders.critical"},
            "folders.hard_delete_folder_subtree": {"queue": "folders.purge"},
            "jobs.process_high": {"queue": "jobs.high"},
            "jobs.process_default": {"queue": "jobs.default"},
            "document.sync_document_metadata_to_vectors_job": {"queue": "indexing"},
            "backend.tasks.retention.*": {"queue": "retention"},
        },
        task_queues={
            "high": {"exchange": "high", "routing_key": "high"},
            "medium": {"exchange": "medium", "routing_key": "medium"},
            "folders.critical": {"exchange": "folders.critical", "routing_key": "folders.critical"},
            "folders.purge": {"exchange": "folders.purge", "routing_key": "folders.purge"},
            "default": {"exchange": "default", "routing_key": "default"},
            "ingestion": {"exchange": "ingestion", "routing_key": "ingestion"},
            "indexing": {"exchange": "indexing", "routing_key": "indexing"},
            "embeddings": {"exchange": "embeddings", "routing_key": "embeddings"},
            "retrieval": {"exchange": "retrieval", "routing_key": "retrieval"},
            "evaluation": {"exchange": "evaluation", "routing_key": "evaluation"},
            "health": {"exchange": "health", "routing_key": "health"},
            "ai": {"exchange": "ai", "routing_key": "ai"},
            "jobs.high": {"exchange": "jobs.high", "routing_key": "jobs.high"},
            "jobs.default": {"exchange": "jobs.default", "routing_key": "jobs.default"},
            "jobs.dlq": {"exchange": "jobs.dlq", "routing_key": "jobs.dlq"},
            "webhooks": {"exchange": "webhooks", "routing_key": "webhooks"},
            "retention": {"exchange": "retention", "routing_key": "retention"},
        },
        # Beat schedule (Celery periodic tasks — Phase 3+)
        beat_schedule={
            "folder-retention-purge": {
                "task": "folders.run_retention_cron",
                "schedule": 21600.0, # Every 6 hours
            },
            "job-stale-monitor": {
                "task": "jobs.requeue_stale_jobs",
                "schedule": 300.0, # Every 5 minutes
            },
            "document-pipeline-watchdog": {
                "task": "documents.sweep_stale_pipeline_documents",
                "schedule": 300.0, # Every 5 minutes
                "options": {"queue": "default"},
            },
            "workspace-staleness-evaluator": {
                "task": "backend.modules.knowledge_health.workers.tasks.evaluate_all_workspaces_staleness",
                "schedule": 86400.0, # Every 24 hours
            },
            "workspace-quota-evaluator": {
                "task": "backend.modules.analytics.workers.quota_alerts.check_quota_threshold_alerts_task",
                "schedule": 43200.0, # Every 12 hours
            },
            "doc-retention-sweep": {
                "task": "backend.tasks.retention.run_document_retention_sweep_task",
                "schedule": 86400.0, # Every 24 hours
                "options": {"queue": "retention"},
            },
            "chat-retention-sweep": {
                "task": "backend.tasks.retention.run_chat_retention_sweep_task",
                "schedule": 86400.0, # Every 24 hours
                "options": {"queue": "retention"},
            },
            "reconcile-superseded-vectors": {
                "task": "backend.modules.vector.workers.tasks.reconcile_superseded_vectors_task",
                "schedule": 3600.0, # Every 1 hour
                "options": {"queue": "indexing"},
            },
            "join-code-expiration-evaluator": {
                "task": "join_codes.evaluate_expirations",
                "schedule": 900.0, # Every 15 minutes
                "options": {"queue": "default"},
            },
            "notification-outbox-dispatcher": {
                "task": "join_codes.dispatch_outbox",
                "schedule": 60.0, # Every 1 minute
                "options": {"queue": "default"},
            },
            "sweep-expired-ownership-transfers": {
                "task": "backend.tasks.ownership_transfers.sweep_expired_ownership_transfers",
                "schedule": 900.0, # Every 15 minutes
                "options": {"queue": "default"},
            },
            "sweep-unresponsive-former-owners": {
                "task": "backend.tasks.ownership_transfers.sweep_unresponsive_former_owners",
                "schedule": 900.0, # Every 15 minutes
                "options": {"queue": "default"},
            },
            "sweep-automatic-role-fallbacks": {
                "task": "backend.tasks.ownership_transfers.sweep_automatic_role_fallbacks",
                "schedule": 900.0, # Every 15 minutes
                "options": {"queue": "default"},
            },
            "sweep-role-decision-reminders": {
                "task": "backend.tasks.ownership_transfers.sweep_role_decision_reminders",
                "schedule": 3600.0, # Every 1 hour
                "options": {"queue": "default"},
            },
        },
    )

    return app


from celery.signals import before_task_publish, task_postrun, task_prerun, worker_process_init
import structlog

logger = structlog.get_logger(__name__)


@worker_process_init.connect
def init_worker(**kwargs):
    from backend.modules.retrieval.events.handlers import register_retrieval_event_handlers
    from backend.tasks.listeners import register_pipeline_listeners

    register_pipeline_listeners()
    register_retrieval_event_handlers()


@before_task_publish.connect
def inject_task_trace_context(headers=None, body=None, **kwargs):
    """Inject active W3C trace context into Celery task headers before publishing."""
    if headers is not None:
        try:
            from backend.observability.tracing.propagation import inject_trace_context

            inject_trace_context(headers)
        except Exception:
            pass


@task_prerun.connect
def extract_task_trace_context(task_id=None, task=None, *args, **kwargs):
    """Extract W3C trace context, bind task metadata, and establish isolated RLS context."""
    from backend.database.rls import set_rls_context

    # Always reset first so retries/worker reuse never inherit stale context
    task_kwargs = kwargs.get("kwargs") or {}
    tenant_val = (
        task_kwargs.get("tenant_id")
        or task_kwargs.get("tenant_id_str")
        or task_kwargs.get("workspace_id")
    )
    set_rls_context(tenant_id=str(tenant_val) if tenant_val else "")

    if task and hasattr(task, "request") and task.request:
        headers = getattr(task.request, "headers", None) or {}
        try:
            from backend.observability.tracing.propagation import extract_trace_context

            ctx = extract_trace_context(headers)
        except Exception:
            pass
        correlation_id = headers.get("correlation_id") or task_id or "unknown"
        structlog.contextvars.bind_contextvars(
            celery_task_id=str(task_id),
            correlation_id=str(correlation_id),
        )


@task_postrun.connect
def cleanup_task_trace_context(task_id=None, task=None, **kwargs):
    """Clean up structlog and RLS contextvars after task finishes."""
    from backend.database.rls import clear_rls_context

    clear_rls_context()
    structlog.contextvars.clear_contextvars()


# Application-level singleton
celery_app: Celery = create_celery_app()

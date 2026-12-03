"""Celery Embedding Worker Orchestrator (`CeleryEmbeddingWorker`).

Encapsulates database session handling, retry calculations (`jittered exponential backoff`),
and progress reporting for async Celery task execution (`ADR-M2-003`).
"""

import random
from typing import Any
import uuid

from sqlalchemy.ext.asyncio import AsyncSession
import structlog

from backend.core.events.dispatcher import get_dispatcher
from backend.modules.embedding.repositories.embedding_repository import EmbeddingRepository
from backend.modules.embedding.schemas.errors import ErrorSeverity, get_error_severity
from backend.modules.embedding.services.embedding_service import EmbeddingService

logger = structlog.get_logger(__name__)


class CeleryEmbeddingWorker:
    """Orchestrates `EmbeddingService` execution within Celery worker tasks."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.repository = EmbeddingRepository(session)
        self.event_dispatcher = get_dispatcher()
        self.service = EmbeddingService(self.repository, self.event_dispatcher)

    @staticmethod
    def calculate_jittered_backoff(
        retry_count: int, base_seconds: float = 5.0, max_seconds: float = 300.0
    ) -> float:
        """Compute exponential backoff with full jitter to avoid API thundering herds."""
        exponential = min(max_seconds, base_seconds * (2**retry_count))
        jitter = random.uniform(1.0, 5.0)
        return round(min(max_seconds, exponential + jitter), 2)

    async def execute_batch(
        self,
        celery_task: Any,
        job_id: uuid.UUID,
        tenant_id: str,
        batch_size: int = 100,
        force_reembed: bool = False,
    ) -> dict[str, Any]:
        """Execute batch vectorization and report status / retries."""
        from backend.cache.locks import LockAcquisitionError, acquire_lock

        lock_key = f"embedding:job:{job_id}"

        try:
            async with acquire_lock(lock_key, timeout=350, acquire_timeout=5):
                job = await self.service.process_embedding_batch(
                    job_id=job_id,
                    tenant_id=tenant_id,
                    batch_size=batch_size,
                    force_reembed=force_reembed,
                )
                await self.session.commit()

            if celery_task and hasattr(celery_task, "update_state"):
                celery_task.update_state(
                    state="SUCCESS",
                    meta={
                        "job_id": str(job.id),
                        "processed": job.processed_chunks,
                        "total": job.total_chunks,
                        "tokens": job.total_tokens_consumed,
                    },
                )

            return {
                "status": "success",
                "job_id": str(job.id),
                "processed_chunks": job.processed_chunks,
                "total_chunks": job.total_chunks,
                "tokens_consumed": job.total_tokens_consumed,
            }
        except LockAcquisitionError as exc:
            logger.warning("celery_embedding_worker_lock_failed", job_id=str(job_id))
            if celery_task and hasattr(celery_task, "retry"):
                raise celery_task.retry(exc=exc, countdown=10)
            raise exc
        except Exception as exc:
            import traceback
            tb_str = traceback.format_exc()
            await self.session.rollback()
            error_code = getattr(exc, "code", "EMB_004")
            severity = getattr(exc, "severity", get_error_severity(str(error_code)))

            logger.error(
                "celery_embedding_worker_failed",
                job_id=str(job_id),
                tenant_id=tenant_id,
                error_code=str(error_code),
                severity=str(severity),
                error=str(exc),
                traceback=tb_str,
            )

            # Check if Celery retry is appropriate and supported
            if (
                celery_task
                and hasattr(celery_task, "request")
                and hasattr(celery_task, "retry")
            ):
                retries = getattr(celery_task.request, "retries", 0)
                max_retries = getattr(celery_task, "max_retries", 3)
                if "Rate limit exceeded" in str(exc) and retries < max_retries:
                    logger.warning("Rate limit hit, retrying in 60s", retry=retries + 1)
                    raise celery_task.retry(exc=exc, countdown=60)

                if severity == ErrorSeverity.RECOVERABLE and retries < max_retries:
                    countdown = self.calculate_jittered_backoff(retries)
                    logger.warning(
                        "celery_embedding_worker_retrying",
                        job_id=str(job_id),
                        retry=retries + 1,
                        countdown=countdown,
                    )
                    raise celery_task.retry(exc=exc, countdown=countdown)

            # Fatal error or retries exhausted: Synchronize terminal failure state
            try:
                from backend.document.services.failure_service import PipelineFailureSynchronizer
                job_record = await self.repository.get_job_by_id_and_tenant(job_id, tenant_id)
                doc_id = job_record.document_id if job_record else None
                if doc_id:
                    await PipelineFailureSynchronizer.record_pipeline_failure(
                        session=self.session,
                        document_id=doc_id,
                        failing_stage="embedding",
                        error_code=str(error_code),
                        error_message=str(exc),
                        exception=exc,
                        embedding_job_id=job_id,
                        tenant_id=tenant_id,
                    )
            except Exception as sync_err:
                logger.warning("failed_to_sync_embedding_failure", error=str(sync_err))

            raise exc

"""Celery Chunking Worker (`process_document_chunking_task`).

Runs asynchronous chunking pipeline on the dedicated `ingestion` queue.
Executes text splitting, doubly-linked sequence linking, quota verification, batch persistence,
and emits `DocumentChunked` domain events with exponential backoff retry for `RECOVERABLE` errors.
"""

import asyncio
from typing import Any
import uuid

import structlog

from backend.cache.locks import LockAcquisitionError, acquire_lock
from backend.database.engine import get_session_factory
from backend.document.models import DocumentEventLog
from backend.modules.chunking.events import EVENT_CHUNKING_FAILED, create_chunk_event
from backend.modules.chunking.schemas.errors import ErrorSeverity, get_error_severity
from backend.modules.chunking.services.chunk_service import ChunkingService
from backend.tasks.celery_app import celery_app

logger = structlog.get_logger(__name__)


@celery_app.task(bind=True, queue="ingestion", max_retries=3, acks_late=True)
def process_document_chunking_task(
    self: Any,
    tenant_id: str,
    document_id: str,
    version_id: str,
    strategy_override: str | None = None,
    max_characters: int = 1000,
    overlap_characters: int = 200,
) -> dict[str, Any]:
    """Background Celery task executing document chunking.

    Args:
        tenant_id: Tenant namespace.
        document_id: String UUID of Document.
        version_id: String UUID of DocumentVersion.
        strategy_override: Optional strategy code.
        max_characters: Max chars per chunk.
        overlap_characters: Overlap chars.

    Returns:
        Dictionary summary of execution outcome.
    """
    try:
        return asyncio.run(
            _async_process_chunking(
                self,
                tenant_id,
                uuid.UUID(document_id),
                uuid.UUID(version_id),
                strategy_override,
                max_characters,
                overlap_characters,
            )
        )
    except LockAcquisitionError as exc:
        logger.warning("Chunking lock acquisition failed, scheduling short retry", error=str(exc))
        raise self.retry(exc=exc, countdown=10) from exc


async def _async_process_chunking(
    task_instance: Any,
    tenant_id: str,
    document_id: uuid.UUID,
    version_id: uuid.UUID,
    strategy_override: str | None,
    max_characters: int,
    overlap_characters: int,
) -> dict[str, Any]:
    lock_key = f"chunking:{version_id}"
    try:
        async with acquire_lock(lock_key, timeout=350, acquire_timeout=5):
            session_factory = get_session_factory()

            service = ChunkingService()

            async with session_factory() as session:
                try:
                    chunks, duration_ms = await service.chunk_document_version(
                        tenant_id=tenant_id,
                        document_id=document_id,
                        version_id=version_id,
                        session=session,
                        strategy_override=strategy_override,
                        max_characters=max_characters,
                        overlap_characters=overlap_characters,
                    )
                    await session.commit()
                    # Emit and persist CHUNKING_COMPLETED event
                    from backend.core.events.dispatcher import get_dispatcher
                    from backend.core.events.types import EventType

                    success_event = create_chunk_event(
                        event_type=EventType.CHUNKING_COMPLETED,
                        tenant_id=tenant_id,
                        document_id=document_id,
                        document_version_id=version_id,
                        data={"chunk_count": len(chunks), "duration_ms": duration_ms},
                    )

                    event_log = DocumentEventLog(
                        document_id=document_id,
                        event_type=EventType.CHUNKING_COMPLETED,
                        payload=success_event.model_dump(mode="json"),
                        triggered_by="celery_worker",
                    )
                    session.add(event_log)
                    await session.commit()

                    # Publish event in process to trigger next pipeline stage
                    dispatcher = get_dispatcher()
                    await dispatcher.publish(success_event, await_delivery=True)

                    logger.info(
                        "chunking_task_completed",
                        tenant_id=tenant_id,
                        document_id=str(document_id),
                        chunk_count=len(chunks),
                        duration_ms=duration_ms,
                    )
                    return {
                        "status": "success",
                        "document_id": str(document_id),
                        "version_id": str(version_id),
                        "chunk_count": len(chunks),
                        "duration_ms": duration_ms,
                    }

                except Exception as exc:
                    await session.rollback()
                    error_code = getattr(exc, "code", "CHK_003")
                    severity = getattr(exc, "severity", get_error_severity(str(error_code)))

                    logger.error(
                        "chunking_task_failed",
                        tenant_id=tenant_id,
                        document_id=str(document_id),
                        error_code=str(error_code),
                        severity=str(severity),
                        error=str(exc),
                    )

                    # Record failure event if possible
                    try:
                        fail_event = create_chunk_event(
                            event_type=EVENT_CHUNKING_FAILED,
                            tenant_id=tenant_id,
                            document_id=document_id,
                            document_version_id=version_id,
                            data={
                                "error_code": str(error_code),
                                "message": str(exc),
                                "severity": str(severity),
                            },
                        )
                        event_log = DocumentEventLog(
                            document_id=document_id,
                            event_type=EVENT_CHUNKING_FAILED,
                            payload=fail_event.model_dump(mode="json"),
                        )
                        session.add(event_log)
                        await session.commit()
                    except Exception as log_exc:
                        logger.warning("failed_to_log_chunking_error_event", error=str(log_exc))

                    if (
                        severity == ErrorSeverity.RECOVERABLE
                        and task_instance.request.retries < task_instance.max_retries
                    ):
                        backoff_seconds = 2**task_instance.request.retries * 5
                        raise task_instance.retry(exc=exc, countdown=backoff_seconds) from exc

                    # Fatal error or retries exhausted: Synchronize terminal failure state
                    try:
                        from backend.document.services.failure_service import PipelineFailureSynchronizer

                        await PipelineFailureSynchronizer.record_pipeline_failure(
                            session=session,
                            document_id=document_id,
                            failing_stage="chunking",
                            error_code=str(error_code),
                            error_message=str(exc),
                            exception=exc,
                            tenant_id=tenant_id,
                        )
                    except Exception as sync_err:
                        logger.warning("failed_to_sync_chunking_failure", error=str(sync_err))

                    raise exc
    finally:
        from backend.cache.client import disconnect_redis_pool
        await disconnect_redis_pool()

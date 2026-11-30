import uuid

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.auth.context import UserContext
from backend.core.dependencies.auth import get_current_user
from backend.core.dependencies.rbac import require_role
from backend.core.dependencies.workspace import (
    get_workspace_member_or_raise,
    require_workspace_admin_or_owner,
)
from backend.database.engine import get_async_session
from backend.document.repositories.failed_job_repository import FailedJobRepository
from backend.document.repositories.job_audit_repository import JobAuditRepository
from backend.document.repositories.job_repository import JobRepository
from backend.document.repositories.job_step_repository import JobStepRepository
from backend.document.schemas.job import (
    BulkDismissRequest,
    BulkRetryRequest,
    ProcessingJobDetailResponse,
    ProcessingJobResponse,
    RetryJobRequest,
)

router = APIRouter(prefix="/workspaces/{workspace_id}/jobs", tags=["Jobs"])


@router.get("/dlq", response_model=list[ProcessingJobResponse])
async def list_dlq_jobs(
    workspace_id: uuid.UUID,
    page: int = Query(1, ge=1),
    size: int = Query(50, ge=1, le=100),
    error_code: str | None = Query(None),
    current_user: UserContext = Depends(get_current_user),
    session: AsyncSession = Depends(get_async_session),
    _=Depends(require_role(["admin", "owner", "member"])),
):
    """List jobs currently in the Dead Letter Queue for a specific workspace."""
    await get_workspace_member_or_raise(workspace_id, current_user, session)
    repo = JobRepository()
    return await repo.list_dlq_jobs(str(workspace_id), page, size, session, error_code=error_code)


@router.get("/{job_id}", response_model=ProcessingJobDetailResponse)
async def get_job_details(
    workspace_id: uuid.UUID,
    job_id: uuid.UUID,
    current_user: UserContext = Depends(get_current_user),
    session: AsyncSession = Depends(get_async_session),
    _=Depends(require_role(["admin", "owner", "member"])),
):
    """Get detailed state of a processing job, including steps, audit logs, and DLQ diagnostics."""
    await get_workspace_member_or_raise(workspace_id, current_user, session)
    job_repo = JobRepository()
    step_repo = JobStepRepository()
    audit_repo = JobAuditRepository()
    failed_job_repo = FailedJobRepository()

    job = await job_repo.get_by_id(job_id, session, tenant_id=str(workspace_id))
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")

    steps = await step_repo.get_completed_steps(job_id, session)
    audits = await audit_repo.list_for_job(job_id, session)
    diagnostics = await failed_job_repo.get_by_job_id(job_id, session)

    return {
        "id": job.id,
        "document_id": job.document_id,
        "batch_id": job.batch_id,
        "version_id": job.version_id,
        "status": job.status,
        "current_step": job.current_step,
        "priority": job.priority,
        "retry_count": job.retry_count,
        "max_retries": job.max_retries,
        "started_at": job.started_at,
        "completed_at": job.completed_at,
        "error_code": job.error_code,
        "error_message": job.error_message,
        "step_metrics": job.step_metrics,
        "created_at": job.created_at,
        "updated_at": job.updated_at,
        "dlq_reason": job.dlq_reason,
        "dlq_at": job.dlq_at,
        "steps": steps,
        "audits": audits,
        "diagnostics": diagnostics,
    }


@router.post("/{job_id}/retry")
async def retry_job(
    workspace_id: uuid.UUID,
    job_id: uuid.UUID,
    request: RetryJobRequest,
    current_user: UserContext = Depends(get_current_user),
    session: AsyncSession = Depends(get_async_session),
    _=Depends(require_role(["admin", "owner"])),
):
    """Retry a failed or DLQ job, optionally resuming from a specific step."""
    await require_workspace_admin_or_owner(workspace_id, current_user, session)
    job_repo = JobRepository()
    failed_job_repo = FailedJobRepository()
    audit_repo = JobAuditRepository()

    job = await job_repo.get_by_id(job_id, session, tenant_id=str(workspace_id))
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")

    if job.status not in {"FAILED", "DLQ", "CANCELLED"} and getattr(job, "dispatch_state", None) != "FAILED_DISPATCH":
        raise HTTPException(
            status_code=400,
            detail="Job must be in FAILED, DLQ, CANCELLED, or FAILED_DISPATCH state to retry",
        )

    reset_job = await job_repo.reset_job_for_retry(
        job_id=job_id,
        session=session,
        resume_from_step=request.resume_from_step,
    )
    await failed_job_repo.update_remediation_status(
        job_id=job_id, status="RESOLVED_REPLAY", user_id=None, session=session
    )
    await audit_repo.append(
        job_id=job_id,
        event="JOB_RETRY_REQUESTED",
        actor="operator_api",
        payload={"resume_from_step": request.resume_from_step},
        session=session,
    )

    await session.commit()

    # Dispatch back to Celery pipeline with durable dispatch_state tracking
    from backend.document.services.job_dispatcher import JobDispatcher

    target_job = reset_job or job
    disp_result = await JobDispatcher.dispatch_job(
        target_job,
        session=session,
        queue="ingestion",
        force=True,
    )
    await session.commit()
    if not disp_result.success:
        raise HTTPException(
            status_code=503,
            detail=f"Job reset in database (marked FAILED_DISPATCH), but failed to dispatch to worker queue: {disp_result.error}",
        )

    return {"message": "Job successfully queued for retry", "job_id": str(job_id)}


@router.post("/dlq/bulk-retry")
async def bulk_retry_dlq_jobs(
    workspace_id: uuid.UUID,
    request: BulkRetryRequest,
    current_user: UserContext = Depends(get_current_user),
    session: AsyncSession = Depends(get_async_session),
    _=Depends(require_role(["admin", "owner"])),
):
    """Bulk retry DLQ jobs matching ID list or error code filter."""
    await require_workspace_admin_or_owner(workspace_id, current_user, session)
    job_repo = JobRepository()
    failed_job_repo = FailedJobRepository()
    audit_repo = JobAuditRepository()

    target_jobs: list[uuid.UUID] = []
    if request.job_ids:
        target_jobs = request.job_ids
    else:
        dlq_list = await job_repo.list_dlq_jobs(
            tenant_id=str(workspace_id),
            page=1,
            size=100,
            session=session,
            error_code=request.error_code_filter,
        )
        target_jobs = [j.id for j in dlq_list]

    requeued_jobs: list[Any] = []
    for jid in target_jobs:
        job = await job_repo.get_by_id(jid, session, tenant_id=str(workspace_id))
        if job and (
            job.status in {"FAILED", "DLQ", "CANCELLED"}
            or getattr(job, "dispatch_state", None) == "FAILED_DISPATCH"
        ):
            reset_job = await job_repo.reset_job_for_retry(
                job_id=jid, session=session, resume_from_step=request.resume_from_step
            )
            await failed_job_repo.update_remediation_status(
                job_id=jid, status="RESOLVED_REPLAY", user_id=None, session=session
            )
            await audit_repo.append(
                job_id=jid,
                event="JOB_BULK_RETRY_REQUESTED",
                actor="operator_api",
                payload={"resume_from_step": request.resume_from_step},
                session=session,
            )
            requeued_jobs.append(reset_job or job)

    await session.commit()

    from backend.document.services.job_dispatcher import JobDispatcher

    dispatch_failed: list[str] = []
    for r_job in requeued_jobs:
        disp_result = await JobDispatcher.dispatch_job(
            r_job,
            session=session,
            queue="ingestion",
            force=True,
        )
        if not disp_result.success:
            dispatch_failed.append(str(r_job.id))

    if requeued_jobs:
        await session.commit()

    if dispatch_failed:
        raise HTTPException(
            status_code=503,
            detail=f"Reset {len(requeued_jobs)} job(s) (failed jobs marked FAILED_DISPATCH), but failed to dispatch {len(dispatch_failed)} job(s) to worker queue: {dispatch_failed}",
        )

    return {"message": f"Successfully requeued {len(requeued_jobs)} jobs", "count": len(requeued_jobs)}


@router.post("/dlq/bulk-dismiss")
async def bulk_dismiss_dlq_jobs(
    workspace_id: uuid.UUID,
    request: BulkDismissRequest,
    current_user: UserContext = Depends(get_current_user),
    session: AsyncSession = Depends(get_async_session),
    _=Depends(require_role(["admin", "owner"])),
):
    """Bulk dismiss quarantined failed jobs."""
    await require_workspace_admin_or_owner(workspace_id, current_user, session)
    failed_job_repo = FailedJobRepository()
    dismissed_count = await failed_job_repo.bulk_dismiss(
        job_ids=request.job_ids,
        tenant_id=str(workspace_id),
        user_id=None,
        session=session,
    )
    return {"message": f"Successfully dismissed {dismissed_count} jobs", "count": dismissed_count}

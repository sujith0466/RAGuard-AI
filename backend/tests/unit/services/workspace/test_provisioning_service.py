from unittest.mock import MagicMock, patch, AsyncMock
import uuid

import pytest

from backend.models.entities.workspace import ProvisioningStatus, WorkspaceStatus
from backend.services.workspace.provisioning_service import WorkspaceProvisioningService


@pytest.fixture
def mock_workspace_repo():
    repo = AsyncMock()
    # By default, no collision
    repo.exists_by_slug.return_value = False
    repo.exists_by_public_id.return_value = False
    return repo


@pytest.fixture
def mock_workspace_settings_repo():
    return AsyncMock()


@pytest.fixture
def mock_workspace_member_repo():
    repo = AsyncMock()
    repo.count_user_owned_workspaces.return_value = 0
    return repo


@pytest.fixture
def mock_session():
    session = AsyncMock()
    session.add = MagicMock()
    session.add_all = MagicMock()
    session.delete = MagicMock()
    session.flush = AsyncMock()
    session.commit = AsyncMock()
    session.refresh = AsyncMock()
    return session


@pytest.fixture
def service(mock_workspace_repo, mock_workspace_settings_repo, mock_workspace_member_repo):
    return WorkspaceProvisioningService(
        workspace_repo=mock_workspace_repo,
        workspace_settings_repo=mock_workspace_settings_repo,
        workspace_member_repo=mock_workspace_member_repo,
    )


@pytest.mark.asyncio
async def test_provision_workspace_success(service, mock_session, mock_workspace_repo):
    owner_id = uuid.uuid4()

    workspace = await service.provision_workspace(
        session=mock_session,
        name="Test Corp",
        description="A test workspace",
        owner_user_id=owner_id
    )

    # Check slug generation
    assert workspace.slug == "test-corp"
    assert workspace.name == "Test Corp"
    assert workspace.status == WorkspaceStatus.ACTIVE.value
    assert workspace.provisioning_status == ProvisioningStatus.READY.value
    assert workspace.public_id is not None
    assert workspace.public_id.startswith("TESTCORP-")

    # Check DB session interactions
    assert mock_session.add.call_count == 4  # Workspace, Settings, Member, AuditLog
    assert mock_session.flush.call_count == 2
    mock_session.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_provision_workspace_slug_collision(service, mock_session, mock_workspace_repo):
    owner_id = uuid.uuid4()

    # Force collision once
    mock_workspace_repo.exists_by_slug.side_effect = [True, False]

    workspace = await service.provision_workspace(
        session=mock_session,
        name="Collision Corp",
        description=None,
        owner_user_id=owner_id
    )

    assert workspace.slug.startswith("collision-corp-")
    assert len(workspace.slug) > len("collision-corp-")


# ── T-03: Provisioning Audit Attribution & Missing Actor Tests ──────────────

from backend.models.entities.audit_log import AuditLog


@pytest.mark.asyncio
async def test_provision_workspace_user_id_audit_attribution(service, mock_session):
    """T-03: Verifies that provisioning via user_id correctly records AuditLog.user_id and tenant_id."""
    actor_id = uuid.uuid4()

    workspace = await service.provision_workspace(
        session=mock_session,
        name="Actor Attributed Corp",
        description="Testing actor attribution",
        user_id=actor_id,
    )

    # Locate the added AuditLog entity
    audit_logs = [
        call[0][0] for call in mock_session.add.call_args_list
        if isinstance(call[0][0], AuditLog)
    ]
    assert len(audit_logs) == 1
    log = audit_logs[0]

    assert log.action == "WORKSPACE_CREATED"
    assert log.user_id == actor_id
    assert log.tenant_id == workspace.id
    assert log.resource_type == "WORKSPACE"
    assert log.resource_id == str(workspace.id)
    assert log.status == "success"


@pytest.mark.asyncio
async def test_provision_workspace_owner_user_id_audit_attribution(service, mock_session):
    """T-03: Verifies that provisioning via owner_user_id correctly records AuditLog.user_id and tenant_id."""
    actor_id = uuid.uuid4()

    workspace = await service.provision_workspace(
        session=mock_session,
        name="Owner Attributed Corp",
        description="Testing owner attribution",
        owner_user_id=actor_id,
    )

    audit_logs = [
        call[0][0] for call in mock_session.add.call_args_list
        if isinstance(call[0][0], AuditLog)
    ]
    assert len(audit_logs) == 1
    log = audit_logs[0]

    assert log.user_id == actor_id
    assert log.tenant_id == workspace.id


@pytest.mark.asyncio
async def test_provision_workspace_missing_actor_rejected(service, mock_session):
    """T-03: Verifies that provisioning without owner_user_id or user_id raises ValueError before writes."""
    with pytest.raises(ValueError, match="Either owner_user_id or user_id must be provided"):
        await service.provision_workspace(
            session=mock_session,
            name="Orphan Corp",
            owner_user_id=None,
            user_id=None,
        )

    mock_session.commit.assert_not_called()


@pytest.mark.asyncio
async def test_provision_workspace_initializes_canonical_settings_and_hash(service, mock_session):
    """P1-2: Verifies provisioning persists full canonical settings and deterministic SHA-256 hash."""
    from backend.api.v1.schemas.workspace_settings import get_default_workspace_settings
    from backend.models.entities.workspace_settings import WorkspaceSettings
    from backend.services.workspace.settings_service import compute_settings_hash

    owner_id = uuid.uuid4()
    await service.provision_workspace(
        session=mock_session,
        name="Canonical Settings Corp",
        owner_user_id=owner_id,
    )

    settings_objs = [
        call[0][0] for call in mock_session.add.call_args_list
        if isinstance(call[0][0], WorkspaceSettings)
    ]
    assert len(settings_objs) == 1
    ws_settings = settings_objs[0]

    expected_defaults = get_default_workspace_settings()
    assert ws_settings.settings_json == expected_defaults
    assert ws_settings.schema_version == 1
    assert ws_settings.version == 1
    assert ws_settings.settings_hash == compute_settings_hash(expected_defaults)
    assert len(ws_settings.settings_hash) == 64


@pytest.mark.asyncio
async def test_provision_workspace_quota_exceeded_rejected(service, mock_session, mock_workspace_member_repo):
    """Finding 7: Verifies user with 5 active owned workspaces is rejected before writes."""
    from backend.services.workspace.provisioning_service import WorkspaceQuotaExceededError

    mock_workspace_member_repo.count_user_owned_workspaces.return_value = 5
    owner_id = uuid.uuid4()

    with pytest.raises(WorkspaceQuotaExceededError, match="Maximum active owned workspaces limit"):
        await service.provision_workspace(
            session=mock_session,
            name="Sixth Workspace",
            owner_user_id=owner_id,
        )

    mock_session.add.assert_not_called()
    mock_session.commit.assert_not_called()


@pytest.mark.asyncio
async def test_provision_workspace_concurrent_integrity_error_recovers_via_rollback(
    service, mock_session, mock_workspace_repo
):
    """Finding 2: Verifies IntegrityError rolls back the failed transaction and retries cleanly."""
    from sqlalchemy.exc import IntegrityError

    owner_id = uuid.uuid4()
    mock_session.flush.side_effect = [
        IntegrityError("INSERT", {}, Exception("duplicate key")),
        None,
        None,
    ]

    workspace = await service.provision_workspace(
        session=mock_session,
        name="Concurrent Corp",
        owner_user_id=owner_id,
    )

    assert workspace.provisioning_status == ProvisioningStatus.READY.value
    mock_session.rollback.assert_awaited_once()
    mock_session.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_provision_workspace_concurrent_integrity_error_exhausted_raises_conflict(
    service, mock_session
):
    """Finding 2: Verifies repeated IntegrityError raises WorkspaceProvisioningConflictError after rollback."""
    from sqlalchemy.exc import IntegrityError
    from backend.services.workspace.provisioning_service import WorkspaceProvisioningConflictError

    owner_id = uuid.uuid4()
    mock_session.flush.side_effect = IntegrityError("INSERT", {}, Exception("duplicate key"))

    with pytest.raises(WorkspaceProvisioningConflictError):
        await service.provision_workspace(
            session=mock_session,
            name="Always Colliding Corp",
            owner_user_id=owner_id,
        )

    assert mock_session.rollback.await_count == service.MAX_CONFLICT_RETRIES
    mock_session.commit.assert_not_called()


@pytest.mark.asyncio
async def test_provision_workspace_atomic_rollback_on_unexpected_error(service, mock_session):
    """Finding 5: Verifies unexpected errors propagate without committing partial records."""
    owner_id = uuid.uuid4()
    mock_session.flush.side_effect = RuntimeError("DB failure mid-transaction")

    with pytest.raises(RuntimeError, match="DB failure mid-transaction"):
        await service.provision_workspace(
            session=mock_session,
            name="Atomic Failure Corp",
            owner_user_id=owner_id,
        )

    mock_session.commit.assert_not_called()


@pytest.mark.asyncio
async def test_slug_generator_bounded_exhaustion_raises_runtime_error(mock_workspace_repo):
    """Finding 2: Verifies bounded SlugGenerator raises RuntimeError instead of looping forever."""
    from backend.services.workspace.identity import SlugGenerator

    mock_workspace_repo.exists_by_slug.return_value = True

    with pytest.raises(RuntimeError, match="Failed to generate a unique workspace slug"):
        await SlugGenerator.generate_unique_slug(
            workspace_repo=mock_workspace_repo,
            name="Exhausted Slug",
            max_attempts=2,
        )

    assert mock_workspace_repo.exists_by_slug.await_count == 1 + 2 + 2


@pytest.mark.asyncio
async def test_workspace_repository_exists_checks_include_soft_deleted():
    """Finding 2: Verifies exists_by_slug and exists_by_public_id do not filter is_deleted == False."""
    from backend.repositories.workspace import WorkspaceRepository

    session = AsyncMock()
    exec_result = MagicMock()
    exec_result.scalars.return_value.first.return_value = uuid.uuid4()
    session.execute.return_value = exec_result

    repo = WorkspaceRepository(session)
    assert await repo.exists_by_slug("retired-slug") is True
    slug_stmt_sql = str(session.execute.call_args_list[0][0][0])
    assert "is_deleted" not in slug_stmt_sql

    assert await repo.exists_by_public_id("RETIRED-123456") is True
    pub_stmt_sql = str(session.execute.call_args_list[1][0][0])
    assert "is_deleted" not in pub_stmt_sql


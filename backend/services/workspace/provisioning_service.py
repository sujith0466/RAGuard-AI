import inspect
import uuid

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api.v1.schemas.workspace_settings import get_default_workspace_settings
from backend.models.entities.audit_log import AuditLog
from backend.models.entities.user import User
from backend.models.entities.workspace import ProvisioningStatus, Workspace, WorkspaceStatus
from backend.models.entities.workspace_member import MemberStatus, WorkspaceMember, WorkspaceRole
from backend.models.entities.workspace_settings import WorkspaceSettings
from backend.repositories.workspace import WorkspaceRepository
from backend.repositories.workspace_member import WorkspaceMemberRepository
from backend.repositories.workspace_settings import WorkspaceSettingsRepository
from backend.services.workspace.identity import SlugGenerator, WorkspaceIdGenerator
from backend.services.workspace.settings_service import compute_settings_hash


class WorkspaceQuotaExceededError(Exception):
    """Raised when a user has reached the maximum allowed active owned workspaces."""


class WorkspaceProvisioningConflictError(Exception):
    """Raised when workspace identifier allocation fails after concurrent conflict retries."""


class WorkspaceProvisioningService:
    MAX_ACTIVE_OWNED_WORKSPACES = 5
    MAX_CONFLICT_RETRIES = 3

    def __init__(
        self,
        workspace_repo: WorkspaceRepository,
        workspace_settings_repo: WorkspaceSettingsRepository,
        workspace_member_repo: WorkspaceMemberRepository,
    ):
        self.workspace_repo = workspace_repo
        self.workspace_settings_repo = workspace_settings_repo
        self.workspace_member_repo = workspace_member_repo

    async def _generate_slug(self, name: str) -> str:
        return await SlugGenerator.generate_unique_slug(
            workspace_repo=self.workspace_repo,
            name=name,
        )

    async def _lock_and_validate_owner(
        self,
        session: AsyncSession,
        effective_owner_id: uuid.UUID,
    ) -> None:
        """Acquire exclusive row lock on target owner and verify active lifecycle and quota."""
        user_stmt = select(User).where(User.id == effective_owner_id).with_for_update()
        exec_res = await session.execute(user_stmt)
        if hasattr(exec_res, "scalar_one_or_none"):
            target_user = exec_res.scalar_one_or_none()
            if inspect.isawaitable(target_user):
                target_user = await target_user
        else:
            target_user = None

        if target_user is None or target_user.is_active is False or target_user.is_deleted is True:
            raise ValueError(
                f"Cannot provision workspace: target owner user not found, inactive, or deleted: {effective_owner_id}"
            )

        owned_count = await self.workspace_member_repo.count_user_owned_workspaces(effective_owner_id)
        if isinstance(owned_count, int) and owned_count >= self.MAX_ACTIVE_OWNED_WORKSPACES:
            raise WorkspaceQuotaExceededError(
                f"Maximum active owned workspaces limit ({self.MAX_ACTIVE_OWNED_WORKSPACES}) reached."
            )

    async def provision_workspace(
        self,
        session: AsyncSession,
        name: str,
        description: str | None = None,
        owner_user_id: uuid.UUID | None = None,
        user_id: uuid.UUID | None = None,
    ) -> Workspace:
        """Provisions a new workspace with all associated resources atomically."""
        effective_owner_id = owner_user_id or user_id
        if not effective_owner_id:
            raise ValueError("Either owner_user_id or user_id must be provided")

        for attempt in range(self.MAX_CONFLICT_RETRIES):
            await self._lock_and_validate_owner(session, effective_owner_id)

            slug = await self._generate_slug(name)
            public_id = await WorkspaceIdGenerator.generate_unique_public_id(
                workspace_repo=self.workspace_repo,
                name=name,
            )

            workspace_id = uuid.uuid4()
            storage_prefix = f"workspace/{workspace_id}/"
            qdrant_namespace = f"workspace_{workspace_id.hex}"

            default_settings = get_default_workspace_settings()
            settings_hash = compute_settings_hash(default_settings)

            workspace = Workspace(
                id=workspace_id,
                name=name,
                slug=slug,
                public_id=public_id,
                description=description,
                status=WorkspaceStatus.ACTIVE.value,
                provisioning_status=ProvisioningStatus.PENDING.value,
                storage_prefix=storage_prefix,
                qdrant_namespace=qdrant_namespace,
            )
            session.add(workspace)

            settings = WorkspaceSettings(
                workspace_id=workspace_id,
                settings_json=default_settings,
                schema_version=1,
                version=1,
                settings_hash=settings_hash,
            )
            session.add(settings)

            member = WorkspaceMember(
                workspace_id=workspace_id,
                user_id=effective_owner_id,
                role=WorkspaceRole.OWNER.value,
                status=MemberStatus.ACTIVE.value,
                is_deleted=False,
            )
            session.add(member)

            audit_log = AuditLog(
                tenant_id=workspace_id,
                action="WORKSPACE_CREATED",
                user_id=effective_owner_id,
                resource_type="WORKSPACE",
                resource_id=str(workspace_id),
                details={"name": name, "slug": slug},
                status="success",
            )
            session.add(audit_log)

            try:
                await session.flush()
                workspace.provisioning_status = ProvisioningStatus.PROVISIONING.value
                await session.flush()
                workspace.provisioning_status = ProvisioningStatus.READY.value
                await session.commit()
                await session.refresh(workspace)
                return workspace
            except IntegrityError as exc:
                await session.rollback()
                if attempt + 1 >= self.MAX_CONFLICT_RETRIES:
                    raise WorkspaceProvisioningConflictError(
                        "Unable to allocate unique workspace identifiers due to a concurrent conflict. Please retry."
                    ) from exc

        raise WorkspaceProvisioningConflictError(
            "Unable to allocate unique workspace identifiers due to a concurrent conflict. Please retry."
        )

    # Alias for create_workspace
    create_workspace = provision_workspace

"""FastAPI authentication and authorization dependencies.

Provides request-scoped dependency injectors for user identification,
authentication verification, and role/permission enforcement.
"""

from collections.abc import Callable, Coroutine
from typing import Any

from fastapi import Depends, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.auth.context import UserContext
from backend.core.dependencies.database import get_db
from backend.core.exceptions.auth import AuthenticationException, InsufficientRoleException
from backend.core.permissions.guards import evaluate_role_access
from backend.core.permissions.rbac import Role
from backend.models.entities.user import User


async def get_optional_user(
    request: Request,
) -> UserContext | None:
    """Retrieve the UserContext injected by the JWTAuthenticationMiddleware.

    Returns:
        UserContext if a valid token is provided, else None for anonymous requests.
    """
    return getattr(request.state, "user_context", None)


async def get_current_user(
    user_context: UserContext | None = Depends(get_optional_user),
) -> UserContext:
    """Enforce that the request is made by an authenticated user.

    Returns:
        The UserContext from the middleware.

    Raises:
        AuthenticationException: If no valid credentials were provided.
    """
    if not user_context:
        raise AuthenticationException("Authentication required")

    from backend.database.rls import set_rls_context
    role_val = user_context.role.value if hasattr(user_context.role, "value") else str(user_context.role)
    is_pa = (
        role_val.strip().lower() == Role.PLATFORM_ADMIN.value
        and not getattr(user_context, "demo_simulated", False)
    )
    set_rls_context(
        tenant_id=str(user_context.tenant_id) if user_context.tenant_id else "",
        user_id=str(user_context.id),
        is_platform_admin=is_pa,
    )
    return user_context

def require_active_user() -> Callable[..., Coroutine[Any, Any, User]]:
    """Dependency requirement ensuring the request is authenticated and user is active."""
    async def _active_guard(
        user_context: UserContext = Depends(get_current_user),
        session: AsyncSession = Depends(get_db),
    ) -> User:
        user_id = user_context.id
        stmt = select(User).where(User.id == user_id, User.is_deleted.is_(False))
        result = await session.execute(stmt)
        user = result.scalar_one_or_none()
        if not user or not user.is_active:
            raise AuthenticationException("Account is inactive")
        return user
    return _active_guard

def require_verified_user() -> Callable[..., Coroutine[Any, Any, User]]:
    """Dependency requirement ensuring the user is verified."""
    async def _verified_guard(
        user: User = Depends(require_active_user()),
    ) -> User:
        if not user.is_verified:
            raise AuthenticationException("Account is not verified")
        return user
    return _verified_guard

def require_workspace() -> Callable[..., Coroutine[Any, Any, UserContext]]:
    """Dependency requirement ensuring the token has a valid workspace context."""
    async def _workspace_guard(
        user_context: UserContext = Depends(get_current_user),
    ) -> UserContext:
        if not user_context.tenant_id:
            from fastapi import HTTPException
            raise HTTPException(status_code=403, detail="Active workspace required. Please create or join a workspace.")
        user_role_str = ""
        if hasattr(user_context, "role"):
            user_role_str = str(user_context.role).upper()
            if user_role_str.startswith("ROLE."):
                user_role_str = user_role_str.split(".", 1)[1]
        if user_role_str in ("PLATFORM_SUPPORT", "PLATFORM_AUDITOR"):
            from fastapi import HTTPException, status
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Platform diagnostic roles are strictly excluded from workspace session and chat access.",
            )
        return user_context
    return _workspace_guard

def require_role(*roles: Any) -> Callable[..., Coroutine[Any, Any, UserContext]]:
    """Return a dependency requiring the authenticated user to possess one of the roles.

    Evaluates access using evaluate_role_access, honoring the role hierarchy.
    Args:
        *roles: One or more allowed Role enums or string names, or sequences thereof.

    Returns:
        FastAPI dependency function enforcing the role check.
    """
    flat_roles = []
    for r in roles:
        if isinstance(r, (list, tuple, set)):
            flat_roles.extend(r)
        else:
            flat_roles.append(r)

    async def _role_guard(
        user_context: UserContext = Depends(get_current_user),
    ) -> UserContext:
        user_role = Role.from_str(user_context.role) if isinstance(user_context.role, str) else user_context.role
        if not evaluate_role_access(user_role, tuple(flat_roles)):
            raise InsufficientRoleException("Insufficient permissions")
        return user_context
    return _role_guard


async def verify_platform_admin_db(
    session: AsyncSession,
    user_context: UserContext,
) -> User:
    """Verify platform administrator authority against live PostgreSQL user state.

    Rejects workspace-level roles (OWNER/ADMIN/MEMBER), demo-simulated sessions,
    inactive/deleted users, and any user whose DB role is not 'platform_admin'.
    """
    user_role = Role.from_str(user_context.role) if isinstance(user_context.role, str) else user_context.role
    if user_role != Role.PLATFORM_ADMIN:
        raise InsufficientRoleException("Platform administrator privileges required")
    if getattr(user_context, "demo_simulated", False):
        raise InsufficientRoleException("Platform administrator actions are forbidden in demo simulation mode")

    stmt = select(User).where(User.id == user_context.id, User.is_deleted.is_(False))
    result = await session.execute(stmt)
    user = result.scalar_one_or_none()
    if not user or not user.is_active:
        raise AuthenticationException("Account is inactive")
    if (user.role or "").strip().lower() != Role.PLATFORM_ADMIN.value:
        raise InsufficientRoleException("Platform administrator privileges required")
    return user


def require_platform_admin() -> Callable[..., Coroutine[Any, Any, UserContext]]:
    """Dependency enforcing live DB-verified PLATFORM_ADMIN authority (non-simulated)."""
    async def _platform_admin_guard(
        user_context: UserContext = Depends(get_current_user),
        session: AsyncSession = Depends(get_db),
    ) -> UserContext:
        await verify_platform_admin_db(session, user_context)
        return user_context
    return _platform_admin_guard


async def is_verified_platform_admin(
    session: AsyncSession,
    user_context: UserContext,
) -> bool:
    """Return True only when caller is a non-simulated, DB-verified active PLATFORM_ADMIN."""
    try:
        await verify_platform_admin_db(session, user_context)
        return True
    except (AuthenticationException, InsufficientRoleException, ValueError):
        return False


from backend.core.permissions.registry import Permission, get_permission_registry


def require_permission(
    *permissions: Permission | str,
) -> Callable[..., Coroutine[Any, Any, UserContext]]:
    """Return a dependency requiring the user to possess at least one of the specified permissions."""
    async def _permission_guard(
        user_context: UserContext = Depends(get_current_user),
    ) -> UserContext:
        registry = get_permission_registry()
        user_role = Role.from_str(user_context.role) if isinstance(user_context.role, str) else user_context.role
        has_access = any(
            registry.has_permission(user_role, p, is_suspended=False)
            for p in permissions
        )
        if not has_access:
            raise InsufficientRoleException(f"Insufficient permissions. Required: {[str(p) for p in permissions]}")
        return user_context
    return _permission_guard

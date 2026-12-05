"""PostgreSQL Row-Level Security (RLS) transaction context helpers.

Uses transaction-local GUCs (`set_config(..., is_local => true)`) so RLS context
never leaks across PgBouncer transaction pooling or SQLAlchemy connection reuse.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass
from typing import Any, Iterator

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


@dataclass(frozen=True)
class RLSContext:
    tenant_id: str = ""
    user_id: str = ""
    is_platform_admin: bool = False
    bypass: bool = False


_rls_context_var: ContextVar[RLSContext] = ContextVar(
    "raguard_rls_context", default=RLSContext()
)


def get_rls_context() -> RLSContext:
    return _rls_context_var.get()


def set_rls_context(
    *,
    tenant_id: str | None = None,
    user_id: str | None = None,
    is_platform_admin: bool = False,
    bypass: bool = False,
) -> Token[RLSContext]:
    ctx = RLSContext(
        tenant_id=str(tenant_id) if tenant_id else "",
        user_id=str(user_id) if user_id else "",
        is_platform_admin=bool(is_platform_admin),
        bypass=bool(bypass),
    )
    return _rls_context_var.set(ctx)


def reset_rls_context(token: Token[RLSContext]) -> None:
    _rls_context_var.reset(token)


def clear_rls_context() -> None:
    """Reset the active ContextVar to an empty fail-closed RLSContext."""
    _rls_context_var.set(RLSContext())


@contextmanager
def rls_context_scope(
    *,
    tenant_id: str | None = None,
    user_id: str | None = None,
    is_platform_admin: bool = False,
    bypass: bool = False,
) -> Iterator[RLSContext]:
    """Scoped context manager that binds RLSContext and guarantees cleanup on exit."""
    tok = set_rls_context(
        tenant_id=tenant_id,
        user_id=user_id,
        is_platform_admin=is_platform_admin,
        bypass=bypass,
    )
    try:
        yield get_rls_context()
    finally:
        reset_rls_context(tok)


def apply_rls_context_to_sync_connection(conn: Any, ctx: RLSContext | None = None) -> None:
    """Bind transaction-local RLS GUCs on a PostgreSQL DBAPI/SQLAlchemy connection."""
    dialect_name = getattr(getattr(conn, "dialect", None), "name", None)
    if not isinstance(dialect_name, str) or dialect_name != "postgresql":
        return
    resolved = ctx or get_rls_context()
    conn.execute(
        text(
            "SELECT "
            "set_config('app.current_tenant_id', :tenant_id, true), "
            "set_config('app.current_user_id', :user_id, true), "
            "set_config('app.is_platform_admin', :is_platform_admin, true), "
            "set_config('app.rls_bypass', :bypass, true)"
        ),
        {
            "tenant_id": resolved.tenant_id,
            "user_id": resolved.user_id,
            "is_platform_admin": "true" if resolved.is_platform_admin else "false",
            "bypass": "true" if resolved.bypass else "false",
        },
    )


async def apply_rls_context(
    session: AsyncSession,
    *,
    tenant_id: str | None = None,
    user_id: str | None = None,
    is_platform_admin: bool = False,
    bypass: bool = False,
) -> None:
    """Explicitly apply transaction-local RLS GUCs on an active AsyncSession."""
    bind = session.get_bind() if hasattr(session, "get_bind") else None
    dialect_name = getattr(getattr(bind, "dialect", None), "name", None)
    if not isinstance(dialect_name, str) or dialect_name != "postgresql":
        return
    await session.execute(
        text(
            "SELECT "
            "set_config('app.current_tenant_id', :tenant_id, true), "
            "set_config('app.current_user_id', :user_id, true), "
            "set_config('app.is_platform_admin', :is_platform_admin, true), "
            "set_config('app.rls_bypass', :bypass, true)"
        ),
        {
            "tenant_id": str(tenant_id) if tenant_id else "",
            "user_id": str(user_id) if user_id else "",
            "is_platform_admin": "true" if is_platform_admin else "false",
            "bypass": "true" if bypass else "false",
        },
    )

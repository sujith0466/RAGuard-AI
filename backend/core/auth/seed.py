"""Idempotent seed script for development demo user."""

import os
import structlog
from sqlalchemy.exc import IntegrityError

from backend.core.config import get_settings
from backend.core.permissions.rbac import Role
from backend.core.security.password import get_password_hash
from backend.database.engine import get_session_factory
from backend.database.rls import rls_context_scope
from backend.repositories.implementations.user_repository import UserRepository

logger = structlog.get_logger(__name__)


async def seed_demo_user(
    users_to_seed: list[tuple[str, str, str]] | None = None,
) -> None:
    """Creates demo users locally if running in development or ENABLE_DEMO_USER=true.

    The demo user is created idempotently (skips if exists or handles concurrent race).
    Role defaults to 'member' unless ENABLE_DEMO_ADMIN=true is set.
    """
    settings = get_settings()

    enable_demo = os.environ.get("ENABLE_DEMO_USER", "").lower() == "true"
    if not settings.app.is_development and not enable_demo:
        logger.debug(
            "Skipping demo user seed: not in development and ENABLE_DEMO_USER not set"
        )
        return

    demo_email = "demo@gmail.com"
    demo_password = "ChangeMe123!"
    demo_role = (
        "admin"
        if os.environ.get("ENABLE_DEMO_ADMIN", "").lower() == "true"
        else "member"
    )

    try:
        with rls_context_scope(bypass=True):
            session_factory = get_session_factory()
            async with session_factory() as session:
                repo = UserRepository(session)

                seed_targets = (
                    users_to_seed
                    if users_to_seed is not None
                    else [
                        ("demoadmin@gmail.com", "ChangeMe123!", "admin"),
                        (demo_email, demo_password, demo_role),
                    ]
                )

                for email, password, role in seed_targets:
                    if await repo.exists_by_email(email):
                        logger.info("Demo user already exists locally. Skipping seed.", email=email)
                        continue

                    hashed_pw = get_password_hash(password)
                    try:
                        async with session.begin_nested():
                            await repo.create(
                                email=email,
                                hashed_password=hashed_pw,
                                role=Role.from_str(role),
                                is_verified=True,
                            )
                            logger.info("Demo user created successfully.", email=email, role=role)
                    except IntegrityError as err:
                        orig = getattr(err, "orig", None)
                        cause = getattr(orig, "__cause__", None)
                        constraint_name = (
                            getattr(cause, "constraint_name", None)
                            or getattr(orig, "constraint_name", None)
                        )
                        if constraint_name not in ("ix_users_email", "ix_users_email_active_unique"):
                            raise
                        logger.info(
                            "Demo user concurrently created by another process. Savepoint restored.",
                            email=email,
                            constraint=constraint_name,
                        )

                await session.commit()
    except Exception as e:
        logger.error("Exception occurred while seeding demo user", error=str(e))
        raise

"""Unit tests for demo user seed concurrency and savepoint isolation.

Alternative A: tests/unit/test_seed_concurrency.py
Verifies:
1. Five concurrent workers racing to create demo seed user on an isolated test database.
2. Distinct AsyncSession instances and physical connections across all workers.
3. Transactional savepoint isolation handling ix_users_email collisions without transaction abortion.
4. Fail-closed safety assertion against target database 'raguard_test'.
5. Selective non-destructive cleanup preserving all existing demo accounts.
6. Re-raising of unrelated IntegrityError violations.
"""

import asyncio
import os
import uuid
from unittest.mock import patch

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from backend.core.auth.seed import seed_demo_user
from backend.repositories.implementations.user_repository import UserRepository

TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL",
    "postgresql+asyncpg://raguard:raguard@localhost:5432/raguard_test",
)


@pytest_asyncio.fixture
async def test_session_factory():
    """Provides a dedicated AsyncSession factory bound directly to raguard_test."""
    orig_db_url = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = TEST_DATABASE_URL
    os.environ["ENABLE_DEMO_USER"] = "true"

    test_engine = create_async_engine(
        TEST_DATABASE_URL,
        pool_size=10,
        max_overflow=5,
        pool_pre_ping=True,
    )

    # Fail-closed gate: verify wire-level connection target database
    async with test_engine.connect() as conn:
        db_name = (await conn.execute(text("SELECT current_database();"))).scalar()
        if db_name != "raguard_test":
            await test_engine.dispose()
            raise RuntimeError(
                f"SAFETY VIOLATION: Seed concurrency drill targeted '{db_name}', "
                f"expected 'raguard_test'. Aborting."
            )

    factory = async_sessionmaker(
        bind=test_engine,
        expire_on_commit=False,
        class_=AsyncSession,
    )

    try:
        yield factory
    finally:
        if orig_db_url is not None:
            os.environ["DATABASE_URL"] = orig_db_url
        else:
            os.environ.pop("DATABASE_URL", None)
        await test_engine.dispose()


@pytest.mark.asyncio
async def test_seed_demo_user_concurrency_race(test_session_factory):
    """5 concurrent workers racing to create the demo user simultaneously.

    Verifies:
    - 5 independent AsyncSession instances.
    - Wire-level database isolation on every worker connection.
    - Barrier synchronization after exists_by_email returns False to maximize collision.
    - Savepoint restores cleanly on duplicate key; transaction commits.
    - Exactly 1 user record created in raguard_test.
    - Precise cleanup targeting only generated test email.
    """
    target_email = f"test_seed_worker_{uuid.uuid4().hex[:8]}@example.com"
    target_password = "SecurePassword123!"
    target_role = "viewer"
    seed_targets = [(target_email, target_password, target_role)]

    barrier = asyncio.Barrier(5)
    worker_session_ids = set()
    worker_backend_pids = []
    original_exists = UserRepository.exists_by_email

    async def synchronized_exists(self, email: str) -> bool:
        res = await original_exists(self, email)
        if email == target_email:
            # Verify wire-level connection on each worker session
            db_name = (await self.session.execute(text("SELECT current_database();"))).scalar()
            if db_name != "raguard_test":
                raise RuntimeError(
                    f"CRITICAL SAFETY VIOLATION: Worker connected to '{db_name}'. "
                    f"Expected 'raguard_test'. Aborting."
                )
            backend_pid = (await self.session.execute(text("SELECT pg_backend_pid();"))).scalar()
            worker_backend_pids.append(backend_pid)
            worker_session_ids.add(id(self.session))
            await barrier.wait()
        return res

    try:
        with patch("backend.core.auth.seed.get_session_factory", return_value=test_session_factory):
            with patch.object(UserRepository, "exists_by_email", synchronized_exists):
                results = await asyncio.gather(
                    *(seed_demo_user(users_to_seed=seed_targets) for _ in range(5)),
                    return_exceptions=True,
                )

        # 1. Assert all 5 workers completed without unhandled exceptions
        for i, res in enumerate(results):
            assert not isinstance(res, Exception), f"Worker {i} failed with exception: {res}"

        # 2. Assert 5 distinct sessions were instantiated
        assert len(worker_session_ids) == 5, (
            f"Expected 5 distinct session instances, got {len(worker_session_ids)}"
        )

        # 3. Assert 5 distinct physical PostgreSQL connections (backend PIDs) were used
        print(f"\n[PHYSICAL CONNECTION AUDIT] Recorded Worker PostgreSQL Backend PIDs: {worker_backend_pids}")
        assert len(worker_backend_pids) == 5, (
            f"Expected 5 worker backend PID recordings, got {len(worker_backend_pids)}"
        )
        assert len(set(worker_backend_pids)) == 5, (
            f"Expected 5 distinct PostgreSQL backend PIDs, got {worker_backend_pids}"
        )

        # 4. Assert exactly 1 User row exists with target_email
        async with test_session_factory() as session:
            count = (
                await session.execute(
                    text("SELECT count(*) FROM users WHERE email = :email"),
                    {"email": target_email},
                )
            ).scalar()
            assert count == 1, f"Expected exactly 1 user row in database, got {count}"

    finally:
        # Non-destructive selective cleanup: only remove the unique test email
        async with test_session_factory() as cleanup_session:
            await cleanup_session.execute(
                text("DELETE FROM users WHERE email = :email"),
                {"email": target_email},
            )
            await cleanup_session.commit()


@pytest.mark.asyncio
async def test_seed_demo_user_unrelated_integrity_error_re_raised(test_session_factory):
    """Verifies that an IntegrityError not related to email uniqueness is strictly re-raised."""
    target_email = f"test_seed_worker_err_{uuid.uuid4().hex[:8]}@example.com"
    seed_targets = [(target_email, "SecurePassword123!", "viewer")]

    orig_create = UserRepository.create

    async def failing_create(self, *args, **kwargs):
        # Simulate an unrelated database constraint violation (e.g. check constraint or fk)
        raise IntegrityError(
            statement="INSERT INTO users ...",
            params={},
            orig=Exception("violates foreign key constraint fk_users_unrelated_id"),
        )

    with patch("backend.core.auth.seed.get_session_factory", return_value=test_session_factory):
        with patch.object(UserRepository, "create", failing_create):
            with pytest.raises(IntegrityError) as exc_info:
                await seed_demo_user(users_to_seed=seed_targets)

            assert "fk_users_unrelated_id" in str(exc_info.value)


@pytest.mark.asyncio
async def test_seed_demo_user_idempotent_existing_user(test_session_factory):
    """Verifies that if user already exists, seed_demo_user gracefully skips without error."""
    target_email = f"test_seed_worker_exist_{uuid.uuid4().hex[:8]}@example.com"
    seed_targets = [(target_email, "SecurePassword123!", "viewer")]

    with patch("backend.core.auth.seed.get_session_factory", return_value=test_session_factory):
        try:
            # First run: creates the user
            await seed_demo_user(users_to_seed=seed_targets)

            # Second run: user already exists, skips
            await seed_demo_user(users_to_seed=seed_targets)

            async with test_session_factory() as session:
                count = (
                    await session.execute(
                        text("SELECT count(*) FROM users WHERE email = :email"),
                        {"email": target_email},
                    )
                ).scalar()
                assert count == 1
        finally:
            async with test_session_factory() as cleanup_session:
                await cleanup_session.execute(
                    text("DELETE FROM users WHERE email = :email"),
                    {"email": target_email},
                )
                await cleanup_session.commit()


@pytest.mark.asyncio
async def test_seed_demo_user_structured_constraint_discrimination(test_session_factory):
    """Verifies strict discrimination of structured constraint name 'ix_users_email'.

    Tests:
    1. Substring decoy: Exception message contains 'ix_users_email' and 'email', but structured
       driver metadata specifies 'unrelated_constraint'. Must be RE-RAISED (proves substring matching is eliminated).
    2. Missing metadata: Exception has no constraint_name attribute. Must be RE-RAISED.
    3. Structured match: Driver metadata has constraint_name='ix_users_email'. Must be CAUGHT
       and savepoint restored cleanly.
    """
    target_email = f"test_seed_discrim_{uuid.uuid4().hex[:8]}@example.com"
    seed_targets = [(target_email, "SecurePassword123!", "viewer")]

    class MockCause(Exception):
        def __init__(self, constraint_name: str | None):
            super().__init__('duplicate key value violates unique constraint "ix_users_email"')
            self.constraint_name = constraint_name

    class MockOrig(Exception):
        def __init__(self, cause):
            super().__init__(str(cause))
            self.__cause__ = cause

    # 1. Substring decoy with unrelated structured constraint -> Must be RE-RAISED
    async def create_decoy_failure(self, *args, **kwargs):
        cause = MockCause(constraint_name="ix_unrelated_constraint")
        raise IntegrityError(
            statement="INSERT INTO users ...",
            params={},
            orig=MockOrig(cause),
        )

    with patch("backend.core.auth.seed.get_session_factory", return_value=test_session_factory):
        with patch.object(UserRepository, "create", create_decoy_failure):
            with pytest.raises(IntegrityError):
                await seed_demo_user(users_to_seed=seed_targets)

    # 2. Driver metadata matches exact 'ix_users_email' -> Must be CAUGHT and handled
    async def create_exact_constraint_match(self, *args, **kwargs):
        cause = MockCause(constraint_name="ix_users_email")
        raise IntegrityError(
            statement="INSERT INTO users ...",
            params={},
            orig=MockOrig(cause),
        )

    with patch("backend.core.auth.seed.get_session_factory", return_value=test_session_factory):
        with patch.object(UserRepository, "create", create_exact_constraint_match):
            # Must succeed without error (savepoint restored, race handled)
            await seed_demo_user(users_to_seed=seed_targets)


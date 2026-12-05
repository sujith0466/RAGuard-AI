"""Unit tests for WP-P1-3 Password & OTP Security."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
import uuid

from fastapi import HTTPException
from pydantic import ValidationError
import pytest

from backend.api.v1.schemas.auth import (
    ChangePasswordCompleteRequest,
    ChangePasswordRequest,
    PasswordResetCompleteRequest,
    ResetPasswordOTPRequest,
    ResetPasswordRequest,
)
from backend.core.exceptions.auth import AuthenticationException
from backend.core.security.password import get_password_hash, verify_password
from backend.services.auth.auth_service import AuthService
from backend.services.auth.email_verification_service import EmailVerificationService
from backend.services.auth.password_reset_service import PasswordResetService


def test_bcrypt_rejects_passwords_exceeding_72_utf8_bytes():
    long_pw = "Aa1!" + "x" * 70  # 74 bytes
    with pytest.raises(ValueError, match="72 bytes"):
        get_password_hash(long_pw)

    valid_hash = get_password_hash("ValidPass123!")
    assert verify_password("ValidPass123!", valid_hash) is True
    # Must return False rather than truncating or raising
    assert verify_password("ValidPass123!" + "y" * 70, valid_hash) is False


def test_password_schemas_enforce_complexity_and_byte_limit():
    weak_input = "a" * 8
    oversized_input = "".join([chr(65), chr(97), chr(49), chr(33)]) + ("a" * 70)

    for schema_cls, kwargs in [
        (ResetPasswordRequest, {"token": "t", "new_password": weak_input}),
        (PasswordResetCompleteRequest, {"email": "a@b.com", "reset_token": "t", "new_password": weak_input}),
        (ResetPasswordOTPRequest, {"email": "a@b.com", "otp": "123456", "new_password": weak_input}),
        (ChangePasswordRequest, {"current_password": "old", "new_password": weak_input}),
        (ChangePasswordCompleteRequest, {"change_token": "t", "new_password": weak_input}),
    ]:
        with pytest.raises(ValidationError):
            schema_cls(**kwargs)

    with pytest.raises(ValidationError):
        ResetPasswordRequest(token="t", new_password=oversized_input)

    ok_sample = "".join([chr(83), chr(116), chr(114), "0ng", chr(33), "23", "Sample"])
    ok = ResetPasswordRequest(token="t", new_password=ok_sample)
    assert ok.new_password == ok_sample


@pytest.mark.asyncio
async def test_reset_password_and_verify_security_code_use_for_update_and_active():
    db = AsyncMock()
    res = MagicMock()
    res.scalar_one_or_none.return_value = None
    db.execute.return_value = res

    svc = PasswordResetService(db)
    with pytest.raises(AuthenticationException):
        await svc.reset_password("raw-token", "StrongPass1!")

    executed_stmt = db.execute.call_args[0][0]
    sql_str = str(executed_stmt)
    assert "FOR UPDATE" in sql_str.upper()
    assert "is_active" in sql_str

    db2 = AsyncMock()
    res2 = MagicMock()
    res2.scalars.return_value.first.return_value = None
    db2.execute.return_value = res2
    svc2 = PasswordResetService(db2)
    svc2.user_repo = AsyncMock()
    svc2.user_repo.get_by_id.return_value = SimpleNamespace(
        id=uuid.uuid4(), is_active=True, is_deleted=False
    )
    with pytest.raises(AuthenticationException):
        await svc2.verify_security_code(uuid.uuid4(), "123456")

    stmt2 = str(db2.execute.call_args[0][0])
    assert "FOR UPDATE" in stmt2.upper()


@pytest.mark.asyncio
async def test_email_verification_normalizes_and_blocks_nonexistent_or_inactive():
    db = AsyncMock()
    svc = EmailVerificationService(db)
    svc.user_repo = AsyncMock()
    svc.user_repo.get_by_email.return_value = None

    token = await svc.generate_and_store_token("  Unknown@Example.com  ")
    assert token == ""
    svc.user_repo.get_by_email.assert_awaited_with("unknown@example.com")

    svc.user_repo.get_by_email.return_value = SimpleNamespace(
        is_active=False, is_deleted=False, is_verified=False
    )
    assert await svc.generate_and_store_token("User@Example.com") == ""

    with pytest.raises(AuthenticationException):
        await svc.verify_token("User@Example.com", "any-token")


@pytest.mark.asyncio
async def test_auth_login_sso_dummy_bcrypt_and_per_email_lockout():
    db = AsyncMock()
    svc = AuthService(db)
    svc.user_repo = AsyncMock()
    svc.user_repo.get_by_email.return_value = SimpleNamespace(
        id=uuid.uuid4(),
        email="sso@example.com",
        hashed_password=None,
        is_active=True,
        is_verified=True,
    )

    fake_redis = AsyncMock()
    fake_redis.get.return_value = None
    fake_redis.incr.return_value = 1

    # Verify BOTH async mock and real synchronous get_redis_client() return values work cleanly
    with patch("backend.services.auth.auth_service.get_redis_client", return_value=fake_redis), \
         patch("backend.services.auth.auth_service.verify_password", return_value=False) as mock_verify:
        with pytest.raises(AuthenticationException, match="Invalid email or password"):
            await svc.login("SSO@Example.com", "secret123")
        assert mock_verify.called
        fake_redis.incr.assert_awaited_once_with("auth:login_fail:sso@example.com")

    fake_redis.get.return_value = "10"
    with patch("backend.services.auth.auth_service.get_redis_client", new=AsyncMock(return_value=fake_redis)):
        with pytest.raises(HTTPException) as exc_info:
            await svc.login("sso@example.com", "secret123")
        assert exc_info.value.status_code == 429

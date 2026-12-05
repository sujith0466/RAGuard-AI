"""Password Hashing Utility.

Provides bcrypt-based password hashing and verification.
"""

import re
import bcrypt

MAX_BCRYPT_BYTES = 72
_PASSWORD_SPECIAL_RE = re.compile(r"[!@#$%^&*(),.?\":{}|<>\-_\+=\[\]\\/;'~`]")

if not hasattr(bcrypt, "__about__"):
    class About:
        __version__ = bcrypt.__version__
    bcrypt.__about__ = About

# Passlib bug workaround for python 3.12+ and bcrypt 4.1+
_orig_hashpw = bcrypt.hashpw
def _patched_hashpw(password, salt):
    return _orig_hashpw(password[:72], salt)
bcrypt.hashpw = _patched_hashpw

from passlib.context import CryptContext

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")


def validate_password_strength(password: str) -> str:
    """Validate password complexity and bcrypt 72-byte UTF-8 ceiling."""
    if len(password) < 8:
        raise ValueError("Password must be at least 8 characters long.")
    if len(password.encode("utf-8")) > MAX_BCRYPT_BYTES:
        raise ValueError("Password must not exceed 72 bytes.")
    if not re.search(r"[A-Z]", password):
        raise ValueError("Password must contain at least one uppercase letter.")
    if not re.search(r"[a-z]", password):
        raise ValueError("Password must contain at least one lowercase letter.")
    if not re.search(r"\d", password):
        raise ValueError("Password must contain at least one number.")
    if not _PASSWORD_SPECIAL_RE.search(password):
        raise ValueError("Password must contain at least one special character.")
    return password


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verify a plain password against a hashed password."""
    if not plain_password or not hashed_password:
        return False
    if len(plain_password.encode("utf-8")) > MAX_BCRYPT_BYTES:
        return False
    return pwd_context.verify(plain_password, hashed_password)


def get_password_hash(password: str) -> str:
    """Hash a password using bcrypt."""
    if len(password.encode("utf-8")) > MAX_BCRYPT_BYTES:
        raise ValueError("Password exceeds maximum length of 72 bytes.")
    return pwd_context.hash(password)

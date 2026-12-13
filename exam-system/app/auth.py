import os
import hashlib
import secrets
import hmac
import base64
import json
import time
from typing import Optional, List
from fastapi import Request, HTTPException, Depends, status
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session
from app.database import get_db
from app.models import (
    User, StudentAccount, TeacherAccount, AdminAccount,
    RoleEnum, PrivilegeEnum, upsert_user_from_role_record
)

SECRET_KEY = os.getenv("SECRET_KEY", "super-secret-exam-system-key-change-in-prod-2026")
COOKIE_NAME = "exam_session_token"


def generate_otp() -> str:
    """Generate a secure 6-digit numeric OTP."""
    return f"{secrets.randbelow(900000) + 100000}"


def validate_strong_password(password: str) -> tuple[bool, str]:
    """
    Validate that password meets security requirements:
    - Combination of letters (a-z, A-Z)
    - Numbers (0-9)
    - Special characters ($, #, !, @, *, &, ^, %, etc.)
    - At least 8 characters long
    """
    if len(password) < 8:
        return False, "Password must be at least 8 characters long."

    has_letter = any(c.isalpha() for c in password)
    has_digit = any(c.isdigit() for c in password)
    special_chars = set("!@#$%^&*()_+-=[]{}|;:,.<>?/~`'\"\\")
    has_special = any(c in special_chars for c in password)

    if not has_letter:
        return False, "Password must contain letters (a-z, A-Z)."
    if not has_digit:
        return False, "Password must contain numbers (0-9)."
    if not has_special:
        return False, "Password must contain at least one special character (such as $, #, !, @, *, &, ^, %)."

    return True, ""


def validate_faculty_password(password: str) -> tuple[bool, str]:
    """
    Password policy for Teacher and Standard Admin accounts:
    - At least 6 characters long
    - Either a mix of letters, numbers, and symbols OR a 4+ word passphrase
    """
    if len(password) < 6:
        return False, "Password must be at least 6 characters long."

    words = [w for w in password.replace("-", " ").replace("_", " ").split() if len(w) >= 2]
    if len(words) >= 4:
        return True, ""

    has_letter = any(c.isalpha() for c in password)
    has_digit = any(c.isdigit() for c in password)
    special_chars = set("!@#$%^&*()_+-=[]{}|;:,.<>?/~`'\"\\")
    has_special = any(c in special_chars for c in password)

    if has_letter and has_digit and has_special:
        return True, ""

    return False, "Password must be at least 6 characters with a mix of letters, numbers, and symbols, OR a 4+ word passphrase."


def hash_password(password: str) -> str:
    """Hash a password using PBKDF2-HMAC-SHA256 with a unique random salt."""
    salt = secrets.token_hex(16)
    key = hashlib.pbkdf2_hmac(
        'sha256',
        password.encode('utf-8'),
        salt.encode('utf-8'),
        100000
    )
    return f"{salt}${key.hex()}"


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verify a plain password against the stored salt$hash string."""
    try:
        salt, key_hex = hashed_password.split("$")
        key = hashlib.pbkdf2_hmac(
            'sha256',
            plain_password.encode('utf-8'),
            salt.encode('utf-8'),
            100000
        )
        return hmac.compare_digest(key.hex(), key_hex)
    except Exception:
        return False


def create_session_token(user_id: str, role: str, exp_hours: int = 12) -> str:
    """Create a signed, tamper-proof session token."""
    payload = {
        "user_id": user_id,
        "role": role,
        "exp": int(time.time()) + (exp_hours * 3600)
    }
    raw_json = json.dumps(payload, separators=(',', ':'))
    encoded_payload = base64.urlsafe_b64encode(raw_json.encode('utf-8')).decode('utf-8')
    signature = hmac.new(SECRET_KEY.encode('utf-8'), encoded_payload.encode('utf-8'), hashlib.sha256).hexdigest()
    return f"{encoded_payload}.{signature}"


def decode_session_token(token: str) -> Optional[dict]:
    """Verify signature and expiration of a session token."""
    try:
        parts = token.split(".")
        if len(parts) != 2:
            return None
        encoded_payload, signature = parts
        expected_sig = hmac.new(SECRET_KEY.encode('utf-8'), encoded_payload.encode('utf-8'), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(signature, expected_sig):
            return None
        payload_bytes = base64.urlsafe_b64decode(encoded_payload.encode('utf-8'))
        payload = json.loads(payload_bytes.decode('utf-8'))
        if payload.get("exp", 0) < time.time():
            return None
        return payload
    except Exception:
        return None


def get_current_user_optional(request: Request, db: Session = Depends(get_db)) -> Optional[User]:
    """Resolve current logged-in account from students, teachers, or admins tables."""
    token = request.cookies.get(COOKIE_NAME)
    if not token:
        auth_header = request.headers.get("Authorization")
        if auth_header and auth_header.startswith("Bearer "):
            token = auth_header[7:]

    if not token:
        return None

    payload = decode_session_token(token)
    if not payload:
        return None

    uid = payload.get("user_id")
    role_hint = str(payload.get("role") or "").upper()

    role_rec = None
    if role_hint in ("SUPER_ADMIN", "STANDARD_ADMIN"):
        role_rec = db.query(AdminAccount).filter(AdminAccount.id == uid).first()
    elif role_hint == "TEACHER":
        role_rec = db.query(TeacherAccount).filter(TeacherAccount.id == uid).first()
    elif role_hint == "STUDENT":
        role_rec = db.query(StudentAccount).filter(StudentAccount.id == uid).first()

    if role_rec is None:
        role_rec = (
            db.query(AdminAccount).filter(AdminAccount.id == uid).first()
            or db.query(TeacherAccount).filter(TeacherAccount.id == uid).first()
            or db.query(StudentAccount).filter(StudentAccount.id == uid).first()
        )

    if role_rec is not None:
        return upsert_user_from_role_record(db, role_rec, commit=False)

    return db.query(User).filter(User.id == uid).first()


def get_current_user(request: Request, db: Session = Depends(get_db)) -> User:
    """Enforce authentication, raising 401 Unauthorized if not logged in."""
    user = get_current_user_optional(request, db)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required. Please sign in."
        )
    return user


require_current_user = get_current_user


def require_roles(allowed_roles: List[RoleEnum]):
    """Enforce Role-Based Access Control (RBAC)."""
    def role_checker(user: User = Depends(get_current_user)) -> User:
        if user.role not in allowed_roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You're not allowed to this page, please contact your administrator."
            )
        return user
    return role_checker


def has_privilege(user: User, privilege_key: str) -> bool:
    """Check if a user has a specific privilege."""
    if user.role == RoleEnum.SUPER_ADMIN:
        return True
    if user.has_privilege(privilege_key):
        return True
    return False


def require_privilege(privilege_key: str):
    """FastAPI dependency that enforces privilege checking."""
    def privilege_checker(user: User = Depends(get_current_user)) -> User:
        if not has_privilege(user, privilege_key):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You're not allowed to this page, please contact your administrator."
            )
        return user
    return privilege_checker

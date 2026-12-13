import json
from datetime import datetime
from sqlalchemy.orm import sessionmaker

from app.database import engine
from app.models import AuditLog

# Keys that must never be persisted in audit details.
SENSITIVE_KEYS = frozenset({
    "password", "password_hash", "otp_code", "otp_expires_at",
    "confirm_password", "token", "access_token", "refresh_token",
    "secret", "api_key", "authorization",
})


def _redact(value):
    """Recursively redact sensitive keys from dicts/lists. Never raises."""
    try:
        if isinstance(value, dict):
            return {
                k: ("***REDACTED***" if str(k).lower() in SENSITIVE_KEYS else _redact(v))
                for k, v in value.items()
            }
        if isinstance(value, list):
            return [_redact(v) for v in value]
    except Exception:
        return value
    return value


def _serialize_details(details):
    """Serialize details for storage, supporting Before -> After. Never raises."""
    try:
        if details is None:
            return None
        if isinstance(details, str):
            try:
                parsed = json.loads(details)
            except (ValueError, TypeError):
                return details
            if isinstance(parsed, dict):
                return _serialize_details(parsed)
            return details
        if isinstance(details, dict):
            redacted = _redact(details)
            before = redacted.get("before")
            after = redacted.get("after")
            if before is not None or after is not None:
                return f"Before: {before} -> After: {after}"
            return json.dumps(redacted, default=str)
        return str(details)
    except Exception:
        return None


def get_ip(request):
    """Best-effort client IP extraction from a request object. Never raises."""
    try:
        if request is None:
            return ""
        headers = getattr(request, "headers", None) or {}
        xff = headers.get("X-Forwarded-For") or headers.get("x-forwarded-for")
        if xff:
            return xff.split(",")[0].strip()
        real_ip = headers.get("X-Real-IP") or headers.get("x-real-ip")
        if real_ip:
            return real_ip.strip()
        client = getattr(request, "client", None)
        if client is not None:
            host = getattr(client, "host", None)
            if host:
                return str(host)
        return ""
    except Exception:
        return ""


def _normalize_role(role) -> str:
    try:
        if role is None:
            return "ANON"
        val = getattr(role, "value", role)
        cleaned = str(val).strip().upper()
        return cleaned or "ANON"
    except Exception:
        return "ANON"


def _role_prefix(role):
    """Map a role to its audit prefix: STU, TCH, ADM, SUP, ANON."""
    mapping = {
        "STUDENT": "STU",
        "TEACHER": "TCH",
        "STANDARD_ADMIN": "ADM",
        "SUPER_ADMIN": "SUP",
    }
    return mapping.get(_normalize_role(role), "ANON")


def _actor_identifier(user, fallback_identifier):
    """Pick the safest non-sensitive identifier for a user."""
    try:
        for attr in ("full_name", "email", "student_id_number", "faculty_id"):
            val = getattr(user, attr, None)
            if val:
                return str(val)
        if fallback_identifier:
            return str(fallback_identifier)
        uid = getattr(user, "id", None)
        if uid:
            return str(uid)
    except Exception:
        pass
    return fallback_identifier or ""


def format_actor_label(user, fallback_identifier=""):
    """Return 'PREFIX: Identifier' e.g. 'STU: John Doe', 'ANON:'. Never raises."""
    try:
        role = getattr(user, "role", None) if user is not None else None
        prefix = _role_prefix(role)
        identifier = _actor_identifier(user, fallback_identifier) if user is not None else fallback_identifier
        label = f"{prefix}: {identifier}"
        return label if identifier else f"{prefix}:"
    except Exception:
        return f"ANON: {fallback_identifier}".strip() or "ANON:"


def log_audit(
    db,
    action,
    user=None,
    request=None,
    target_type=None,
    target_id=None,
    details=None,
    fallback_identifier="",
):
    """Append an audit row on an isolated session.

    Never raises and never rolls back the caller's transaction. Never logs
    passwords or OTPs (redacted from details).
    """
    try:
        actor_label = format_actor_label(user, fallback_identifier)
        actor_role = _normalize_role(getattr(user, "role", None) if user is not None else None)
        ip_address = get_ip(request)
        safe_details = _serialize_details(details)

        bind = getattr(db, "bind", None) or engine
        local_session = sessionmaker(autocommit=False, autoflush=False, bind=bind)()
        try:
            entry = AuditLog(
                actor_id=getattr(user, "id", None) if user is not None else None,
                actor_role=actor_role,
                actor_label=actor_label,
                action=str(action),
                target_type=str(target_type) if target_type is not None else None,
                target_id=str(target_id) if target_id is not None else None,
                details=safe_details,
                ip_address=ip_address,
                created_at=datetime.utcnow(),
            )
            local_session.add(entry)
            local_session.commit()
        except Exception:
            local_session.rollback()
        finally:
            local_session.close()
    except Exception:
        pass
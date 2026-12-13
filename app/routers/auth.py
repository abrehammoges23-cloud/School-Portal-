import os
import hashlib
import secrets
import hmac
import base64
import json
import time
from datetime import datetime, timedelta
from typing import Optional, List
from fastapi import APIRouter, Request, HTTPException, Depends, Body, Form, status
from fastapi.responses import JSONResponse, HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import text, func, or_
from sqlalchemy.orm import Session
from app.database import get_db
from app.models import (
    User, StudentAccount, TeacherAccount, AdminAccount,
    AuthToken, RoleEnum, ROLE_PRIVILEGE_DEFAULTS,
    upsert_user_from_role_record, upsert_role_table_from_user
)
from app.audit import log_audit
from app.auth import (
    SECRET_KEY,
    COOKIE_NAME,
    generate_otp,
    validate_strong_password,
    validate_faculty_password,
    hash_password,
    verify_password,
    create_session_token,
    decode_session_token,
    get_current_user_optional,
    get_current_user,
    require_roles,
    has_privilege,
    require_privilege,
)

router = APIRouter(prefix="/auth", tags=["Authentication"])
templates = Jinja2Templates(
    directory=os.path.join(os.path.dirname(os.path.dirname(__file__)), "templates")
)

ALLOWED_THEMES = {"default", "dark", "emerald", "contrast"}
ALLOWED_LAYOUTS = {"comfortable", "compact", "expanded-rail"}

_RESET_FORM_GRANTS: dict[str, str] = {}


def normalize_theme(raw: Optional[str]) -> str:
    val = str(raw or "default").strip().lower()
    return val if val in ALLOWED_THEMES else "default"


def normalize_layout(raw: Optional[str]) -> str:
    val = str(raw or "comfortable").strip().lower()
    return val if val in ALLOWED_LAYOUTS else "comfortable"


def ensure_appearance_columns(db: Session) -> None:
    """Safely add preferred_theme and preferred_layout if missing on existing tables."""
    try:
        dialect = db.bind.dialect.name if db.bind is not None else ""
        tables = ("users", "students", "teachers", "admins")
        if dialect == "sqlite":
            for tbl in tables:
                cols = [r[1] for r in db.execute(text(f"PRAGMA table_info({tbl})")).fetchall()]
                if cols and "preferred_theme" not in cols:
                    db.execute(text(f"ALTER TABLE {tbl} ADD COLUMN preferred_theme VARCHAR(32) NOT NULL DEFAULT 'default'"))
                if cols and "preferred_layout" not in cols:
                    db.execute(text(f"ALTER TABLE {tbl} ADD COLUMN preferred_layout VARCHAR(32) NOT NULL DEFAULT 'comfortable'"))
            db.commit()
        else:
            for tbl in tables:
                db.execute(text(f"ALTER TABLE IF EXISTS {tbl} ADD COLUMN IF NOT EXISTS preferred_theme VARCHAR(32) NOT NULL DEFAULT 'default'"))
                db.execute(text(f"ALTER TABLE IF EXISTS {tbl} ADD COLUMN IF NOT EXISTS preferred_layout VARCHAR(32) NOT NULL DEFAULT 'comfortable'"))
            db.commit()
    except Exception:
        db.rollback()


def _redirect_for_role(user: User) -> str:
    if user.role in [RoleEnum.SUPER_ADMIN, RoleEnum.STANDARD_ADMIN]:
        return "/admin/dashboard"
    if user.role == RoleEnum.TEACHER:
        return "/teacher/dashboard"
    return "/student/dashboard"


def _set_auth_cookie(response: RedirectResponse, token: str) -> None:
    response.set_cookie(
        key=COOKIE_NAME,
        value=token,
        max_age=12 * 3600,
        httponly=True,
        samesite="lax",
        path="/",
    )


def _find_account_across_tables(db: Session, identifier: str):
    """Look up an account across admins, teachers, students (and fallback users)."""
    ident = identifier.strip()
    if not ident:
        return None, None
    ident_lower = ident.lower()

    admin_rec = (
        db.query(AdminAccount)
        .filter(
            or_(
                func.lower(AdminAccount.email) == ident_lower,
                func.lower(AdminAccount.faculty_id) == ident_lower,
            )
        )
        .first()
    )
    if admin_rec:
        return admin_rec, upsert_user_from_role_record(db, admin_rec, commit=False)

    teacher_rec = (
        db.query(TeacherAccount)
        .filter(
            or_(
                func.lower(TeacherAccount.email) == ident_lower,
                func.lower(TeacherAccount.faculty_id) == ident_lower,
            )
        )
        .first()
    )
    if teacher_rec:
        return teacher_rec, upsert_user_from_role_record(db, teacher_rec, commit=False)

    student_rec = (
        db.query(StudentAccount)
        .filter(
            or_(
                func.lower(StudentAccount.email) == ident_lower,
                func.lower(StudentAccount.student_id_number) == ident_lower,
            )
        )
        .first()
    )
    if student_rec:
        return student_rec, upsert_user_from_role_record(db, student_rec, commit=False)

    legacy_user = (
        db.query(User)
        .filter(
            or_(
                func.lower(User.email) == ident_lower,
                func.lower(User.student_id_number) == ident_lower,
                func.lower(User.faculty_id) == ident_lower,
            )
        )
        .first()
    )
    if legacy_user:
        role_rec = upsert_role_table_from_user(db, legacy_user, commit=False)
        return role_rec, legacy_user

    return None, None


def _validate_role_password(role: RoleEnum, password: str) -> tuple[bool, str]:
    if role == RoleEnum.STUDENT:
        if len(password.strip()) < 4:
            return False, "Student PIN or password must be at least 4 characters long."
        return True, ""
    if role in [RoleEnum.TEACHER, RoleEnum.STANDARD_ADMIN]:
        return validate_faculty_password(password)
    return validate_strong_password(password)


@router.get("/login", response_class=HTMLResponse)
def login_page(
    request: Request,
    success: Optional[str] = None,
    error: Optional[str] = None,
    db: Session = Depends(get_db),
):
    user = get_current_user_optional(request, db)
    if user:
        return RedirectResponse(url=_redirect_for_role(user), status_code=status.HTTP_302_FOUND)

    return templates.TemplateResponse(
        request=request,
        name="login.html",
        context={"success": success, "error": error},
    )


@router.post("/login", response_class=HTMLResponse)
def login_submit(
    request: Request,
    email: str = Form(...),
    password: str = Form(...),
    db: Session = Depends(get_db),
):
    now = datetime.utcnow()
    client_ip = request.client.host if request.client else "unknown"
    role_rec, user = _find_account_across_tables(db, email)

    if not role_rec or not user:
        return templates.TemplateResponse(
            request=request,
            name="login.html",
            context={"error": "Invalid credentials. Please check your Email / ID and password."},
            status_code=status.HTTP_401_UNAUTHORIZED,
        )

    if role_rec.locked_until and role_rec.locked_until > now:
        remaining_min = max(1, int((role_rec.locked_until - now).total_seconds() // 60) + 1)
        return templates.TemplateResponse(
            request=request,
            name="login.html",
            context={"error": f"Account temporarily locked due to failed attempts. Try again in {remaining_min} minute(s)."},
            status_code=status.HTTP_423_LOCKED,
        )

    if not role_rec.is_active:
        return templates.TemplateResponse(
            request=request,
            name="login.html",
            context={"error": "This account is inactive. Please complete account activation or contact ICT support."},
            status_code=status.HTTP_403_FORBIDDEN,
        )

    password_ok = False
    if role_rec.password_hash:
        password_ok = verify_password(password, role_rec.password_hash)
    elif role_rec.otp_code and role_rec.otp_expires_at and role_rec.otp_expires_at > now:
        password_ok = hmac.compare_digest(password.strip(), role_rec.otp_code.strip())
    elif isinstance(role_rec, StudentAccount) and role_rec.student_id_number:
        password_ok = password.strip() == role_rec.student_id_number.strip()

    if not password_ok:
        role_rec.login_attempts = (role_rec.login_attempts or 0) + 1
        if role_rec.login_attempts >= 5:
            role_rec.locked_until = now + timedelta(minutes=15)
            role_rec.locked_ip = client_ip
        user = upsert_user_from_role_record(db, role_rec, commit=True)
        log_audit(
            db,
            "LOGIN_FAILED",
            user=user,
            request=request,
            target_type="user",
            target_id=str(user.id),
            details={"attempts": role_rec.login_attempts, "ip": client_ip},
        )
        return templates.TemplateResponse(
            request=request,
            name="login.html",
            context={"error": "Invalid Email / Student ID or password."},
            status_code=status.HTTP_401_UNAUTHORIZED,
        )

    role_rec.login_attempts = 0
    role_rec.locked_until = None
    role_rec.locked_ip = None
    user = upsert_user_from_role_record(db, role_rec, commit=True)

    token = create_session_token(user_id=str(user.id), role=user.role.value, exp_hours=12)
    log_audit(
        db,
        "LOGIN_SUCCESS",
        user=user,
        request=request,
        target_type="user",
        target_id=str(user.id),
        details={"role": user.role.value, "ip": client_ip},
    )

    resp = RedirectResponse(url=_redirect_for_role(user), status_code=status.HTTP_302_FOUND)
    _set_auth_cookie(resp, token)
    return resp


@router.get("/logout")
def logout(request: Request, db: Session = Depends(get_db)):
    user = get_current_user_optional(request, db)
    if user:
        log_audit(db, "LOGOUT", user=user, request=request, target_type="user", target_id=str(user.id))
    resp = RedirectResponse(url="/", status_code=status.HTTP_302_FOUND)
    resp.delete_cookie(key=COOKIE_NAME, path="/")
    return resp


@router.get("/signup", response_class=HTMLResponse)
def signup_page(request: Request, error: Optional[str] = None):
    return templates.TemplateResponse(
        request=request,
        name="signup.html",
        context={"error": error},
    )


@router.post("/signup", response_class=HTMLResponse)
def signup_submit(
    request: Request,
    full_name: str = Form(""),
    email: str = Form(...),
    password: str = Form(""),
    confirm_password: str = Form(""),
    role: str = Form("STUDENT"),
    id_number: str = Form(""),
    student_id_number: str = Form(""),
    faculty_id: str = Form(""),
    otp: str = Form(""),
    grade_level: Optional[str] = Form(None),
    section: Optional[str] = Form(None),
    subject: Optional[str] = Form(None),
    department: Optional[str] = Form(None),
    db: Session = Depends(get_db),
):
    clean_email = email.strip().lower()
    raw_id = (id_number or student_id_number or faculty_id or "").strip()

    try:
        role_enum = RoleEnum(role.strip().upper())
    except Exception:
        role_enum = RoleEnum.STUDENT

    wants_json = "application/json" in (request.headers.get("accept") or "").lower()

    def _json_or_html(msg: str, code: int, ok: bool = False):
        if wants_json:
            return JSONResponse(status_code=code, content={"success": ok, "message": msg})
        ctx = {"success": msg} if ok else {"error": msg, "prev_id": raw_id, "prev_email": clean_email}
        return templates.TemplateResponse(request=request, name="signup.html", context=ctx, status_code=code)

    # Step 1: Link-based Sign-Up (no password submitted yet)
    if not password:
        # Check if email already exists across ALL separate role tables + users
        email_exists = (
            db.query(StudentAccount).filter(func.lower(func.trim(StudentAccount.email)) == clean_email).first()
            or db.query(TeacherAccount).filter(func.lower(func.trim(TeacherAccount.email)) == clean_email).first()
            or db.query(AdminAccount).filter(func.lower(func.trim(AdminAccount.email)) == clean_email).first()
            or db.query(User).filter(func.lower(func.trim(User.email)) == clean_email).first()
        )
        if email_exists:
            return _json_or_html("This email address is already registered.", status.HTTP_409_CONFLICT)

        # Find ID in the selected role's separate table
        target_rec = None
        if role_enum == RoleEnum.STUDENT:
            target_rec = db.query(StudentAccount).filter(func.lower(StudentAccount.student_id_number) == raw_id.lower()).first()
        elif role_enum == RoleEnum.TEACHER:
            target_rec = db.query(TeacherAccount).filter(func.lower(TeacherAccount.faculty_id) == raw_id.lower()).first()
        else:
            target_rec = db.query(AdminAccount).filter(func.lower(AdminAccount.faculty_id) == raw_id.lower()).first()

        if not target_rec:
            return _json_or_html("The system does not have this ID. Please check your ID.", status.HTTP_400_BAD_REQUEST)

        if target_rec.password_hash is not None:
            return _json_or_html("This ID is already registered.", status.HTTP_409_CONFLICT)

        # Send registration link to the new email
        token_str = secrets.token_urlsafe(32)
        auth_token = AuthToken(
            token=token_str,
            user_id=None,
            role=role_enum.value,
            target_id_number=raw_id,
            email=clean_email,
            purpose="SIGNUP",
            is_used=False,
            expires_at=datetime.utcnow() + timedelta(minutes=30),
        )
        db.add(auth_token)
        db.commit()

        base_url = str(request.base_url).rstrip("/")
        registration_url = f"{base_url}/auth/signup/complete?token={token_str}"
        try:
            from app.email_service import send_signup_verification_link_email
            mail_ok, mail_msg = send_signup_verification_link_email(clean_email, role_enum.value, raw_id, registration_url)
            if not mail_ok:
                return _json_or_html(f"Email could not be sent: {mail_msg}", status.HTTP_500_INTERNAL_SERVER_ERROR)
        except Exception as mail_exc:
            print(f"[SIGNUP EMAIL ERROR] {mail_exc}")
            return _json_or_html(f"Email could not be sent: {mail_exc}", status.HTTP_500_INTERNAL_SERVER_ERROR)
        return _json_or_html("The registration link is emailed, check your email.", status.HTTP_200_OK, ok=True)

    if confirm_password and password != confirm_password:
        return templates.TemplateResponse(
            request=request,
            name="signup.html",
            context={"error": "Passwords do not match."},
            status_code=status.HTTP_400_BAD_REQUEST,
        )

    is_valid_pw, pw_msg = _validate_role_password(role_enum, password)
    if not is_valid_pw:
        return templates.TemplateResponse(
            request=request,
            name="signup.html",
            context={"error": pw_msg},
            status_code=status.HTTP_400_BAD_REQUEST,
        )

    role_rec = None
    if role_enum == RoleEnum.STUDENT:
        if raw_id:
            role_rec = db.query(StudentAccount).filter(func.lower(StudentAccount.student_id_number) == raw_id.lower()).first()
        if not role_rec:
            role_rec = db.query(StudentAccount).filter(func.lower(StudentAccount.email) == clean_email).first()
    elif role_enum == RoleEnum.TEACHER:
        if raw_id:
            role_rec = db.query(TeacherAccount).filter(func.lower(TeacherAccount.faculty_id) == raw_id.lower()).first()
        if not role_rec:
            role_rec = db.query(TeacherAccount).filter(func.lower(TeacherAccount.email) == clean_email).first()
    else:
        if raw_id:
            role_rec = db.query(AdminAccount).filter(func.lower(AdminAccount.faculty_id) == raw_id.lower()).first()
        if not role_rec:
            role_rec = db.query(AdminAccount).filter(func.lower(AdminAccount.email) == clean_email).first()

    if role_rec:
        if role_rec.password_hash and role_rec.activation_status == "Active & Set" and role_rec.email.lower() == clean_email:
            return templates.TemplateResponse(
                request=request,
                name="signup.html",
                context={"error": "An active account already exists with this email. Please sign in instead."},
                status_code=status.HTTP_400_BAD_REQUEST,
            )

        if role_rec.otp_code and otp.strip() and not hmac.compare_digest(otp.strip(), role_rec.otp_code.strip()):
            return templates.TemplateResponse(
                request=request,
                name="signup.html",
                context={"error": "Invalid verification / OTP code for this account."},
                status_code=status.HTTP_400_BAD_REQUEST,
            )

        if full_name.strip():
            role_rec.full_name = full_name.strip()
        role_rec.email = clean_email
        role_rec.password_hash = hash_password(password)
        role_rec.activation_status = "Active & Set"
        role_rec.otp_code = None
        role_rec.otp_expires_at = None
        role_rec.is_active = True
        if hasattr(role_rec, "grade_level") and grade_level and grade_level.strip():
            role_rec.grade_level = grade_level.strip()
        if hasattr(role_rec, "section") and section and section.strip():
            role_rec.section = section.strip()
        if hasattr(role_rec, "subject") and subject and subject.strip():
            role_rec.subject = subject.strip()
        if department and department.strip():
            role_rec.department = department.strip()
        target_user = upsert_user_from_role_record(db, role_rec, commit=True)
    else:
        default_privs = ROLE_PRIVILEGE_DEFAULTS.get(role_enum, [])
        priv_str = ",".join([p.value if hasattr(p, "value") else str(p) for p in default_privs]) or None
        display_name = full_name.strip() or clean_email.split("@")[0]

        if role_enum == RoleEnum.STUDENT:
            role_rec = StudentAccount(
                student_id_number=raw_id or None,
                full_name=display_name,
                email=clean_email,
                grade_level=grade_level.strip() if grade_level and grade_level.strip() else None,
                section=section.strip() if section and section.strip() else None,
                password_hash=hash_password(password),
                department=department.strip() if department and department.strip() else None,
                activation_status="Active & Set",
                is_active=True,
            )
        elif role_enum == RoleEnum.TEACHER:
            role_rec = TeacherAccount(
                faculty_id=raw_id or None,
                full_name=display_name,
                email=clean_email,
                grade_level=grade_level.strip() if grade_level and grade_level.strip() else None,
                section=section.strip() if section and section.strip() else None,
                subject=subject.strip() if subject and subject.strip() else None,
                password_hash=hash_password(password),
                department=department.strip() if department and department.strip() else None,
                privileges=priv_str,
                activation_status="Active & Set",
                is_active=True,
            )
        else:
            role_rec = AdminAccount(
                faculty_id=raw_id or None,
                full_name=display_name,
                email=clean_email,
                role=role_enum,
                password_hash=hash_password(password),
                department=department.strip() if department and department.strip() else None,
                privileges=priv_str,
                activation_status="Active & Set",
                is_active=True,
            )

        db.add(role_rec)
        db.flush()
        target_user = upsert_user_from_role_record(db, role_rec, commit=True)

    log_audit(
        db,
        "ACCOUNT_ACTIVATED",
        user=target_user,
        request=request,
        target_type="user",
        target_id=str(target_user.id),
        details={"role": target_user.role.value, "email": target_user.email},
    )

    token = create_session_token(user_id=str(target_user.id), role=target_user.role.value, exp_hours=12)
    resp = RedirectResponse(url=_redirect_for_role(target_user), status_code=status.HTTP_302_FOUND)
    _set_auth_cookie(resp, token)
    return resp


@router.get("/forgot-password", response_class=HTMLResponse)
def forgot_password_page(request: Request):
    return templates.TemplateResponse(request=request, name="forgot_password.html", context={})


@router.post("/forgot-password", response_class=HTMLResponse)
def forgot_password_submit(
    request: Request,
    role: str = Form("STUDENT"),
    id_number: str = Form(...),
    email: str = Form(...),
    db: Session = Depends(get_db),
):
    clean_id = id_number.strip()
    clean_email = email.strip().lower()
    try:
        return _forgot_password_impl(request, role, clean_id, clean_email, db)
    except Exception as exc:
        import traceback
        traceback.print_exc()
        return templates.TemplateResponse(
            request=request,
            name="forgot_password.html",
            context={"error": f"Reset error: {exc}", "prev_id": clean_id, "prev_email": clean_email},
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )


def _forgot_password_impl(request: Request, role: str, clean_id: str, clean_email: str, db: Session):

    try:
        role_enum = RoleEnum(role.strip().upper())
    except Exception:
        role_enum = RoleEnum.STUDENT

    wants_json = "application/json" in (request.headers.get("accept") or "").lower()

    role_rec = None
    if role_enum == RoleEnum.STUDENT:
        role_rec = db.query(StudentAccount).filter(func.lower(StudentAccount.student_id_number) == clean_id.lower()).first()
    elif role_enum == RoleEnum.TEACHER:
        role_rec = db.query(TeacherAccount).filter(func.lower(TeacherAccount.faculty_id) == clean_id.lower()).first()
    else:
        role_rec = db.query(AdminAccount).filter(
            AdminAccount.role == role_enum,
            func.lower(AdminAccount.faculty_id) == clean_id.lower()
        ).first()

    if not role_rec or (role_rec.email and not role_rec.email.endswith("@pending.local") and role_rec.email.lower() != clean_email):
        return templates.TemplateResponse(
            request=request,
            name="forgot_password.html",
            context={
                "error": "The ID or Gmail is not registered yet, please create your account.",
                "prev_id": clean_id,
                "prev_email": clean_email,
            },
            status_code=status.HTTP_400_BAD_REQUEST,
        )

    user = upsert_user_from_role_record(db, role_rec, commit=False)
    db.flush()
    now = datetime.utcnow()
    raw_token = secrets.token_urlsafe(32)
    auth_tok = AuthToken(
        token=raw_token,
        user_id=user.id,
        role=role_enum.value,
        target_id_number=clean_id,
        email=clean_email,
        purpose="PASSWORD_RESET",
        is_used=False,
        created_at=now,
        expires_at=now + timedelta(days=1),
    )
    db.add(auth_tok)
    db.commit()

    reset_url = str(request.url_for("reset_password_page")) + f"?token={raw_token}"

    try:
        from app.email_service import send_password_reset_link_email
        mail_ok, mail_msg = send_password_reset_link_email(clean_email, role_enum.value, clean_id, reset_url)
        if not mail_ok:
            return templates.TemplateResponse(
                request=request,
                name="forgot_password.html",
                context={"error": f"Email could not be sent: {mail_msg}", "prev_id": clean_id, "prev_email": clean_email},
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )
    except Exception as mail_exc:
        return templates.TemplateResponse(
            request=request,
            name="forgot_password.html",
            context={"error": f"Error: {mail_exc}", "prev_id": clean_id, "prev_email": clean_email},
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )

    log_audit(
        db,
        "PASSWORD_RESET_REQUESTED",
        user=user,
        request=request,
        target_type="user",
        target_id=str(user.id),
        details=f"email={clean_email}, id={clean_id}",
    )

    return templates.TemplateResponse(
        request=request,
        name="forgot_password.html",
        context={
            "success_dispatch": True,
            "email_dispatched": clean_email,
            "id_dispatched": clean_id,
        },
    )


@router.get("/forgot-password/reset", response_class=HTMLResponse, name="reset_password_page")
def reset_password_page(
    request: Request,
    token: Optional[str] = None,
    db: Session = Depends(get_db),
):
    now = datetime.utcnow()
    tok_record = (
        db.query(AuthToken)
        .filter(
            AuthToken.token == (token or ""),
            AuthToken.purpose == "PASSWORD_RESET",
            AuthToken.is_used == False,
            AuthToken.expires_at > now,
        )
        .first()
    )

    if not tok_record:
        return templates.TemplateResponse(
            request=request,
            name="reset_password.html",
            context={"invalid_token": True, "role": "USER", "id_number": ""},
        )

    grant_id = secrets.token_urlsafe(24)
    _RESET_FORM_GRANTS[grant_id] = tok_record.token

    return templates.TemplateResponse(
        request=request,
        name="reset_password.html",
        context={
            "invalid_token": False,
            "token": tok_record.token,
            "form_grant": grant_id,
            "role": tok_record.role,
            "id_number": tok_record.target_id_number,
        },
    )


@router.post("/forgot-password/reset", response_class=HTMLResponse)
def reset_password_submit(
    request: Request,
    token: str = Form(...),
    form_grant: str = Form(""),
    password: str = Form(...),
    confirm_password: str = Form(...),
    db: Session = Depends(get_db),
):
    now = datetime.utcnow()
    expected_token = _RESET_FORM_GRANTS.pop(form_grant, None) if form_grant else token

    tok_record = (
        db.query(AuthToken)
        .filter(
            AuthToken.token == token,
            AuthToken.purpose == "PASSWORD_RESET",
            AuthToken.is_used == False,
            AuthToken.expires_at > now,
        )
        .first()
    )

    if not tok_record or (expected_token and not hmac.compare_digest(token, expected_token)):
        return templates.TemplateResponse(
            request=request,
            name="reset_password.html",
            context={"invalid_token": True, "role": "USER", "id_number": ""},
        )

    if password != confirm_password:
        return templates.TemplateResponse(
            request=request,
            name="reset_password.html",
            context={
                "invalid_token": False,
                "token": token,
                "form_grant": form_grant,
                "role": tok_record.role,
                "id_number": tok_record.target_id_number,
                "error": "Passwords do not match.",
            },
            status_code=status.HTTP_400_BAD_REQUEST,
        )

    try:
        role_enum = RoleEnum(tok_record.role)
    except Exception:
        role_enum = RoleEnum.STUDENT

    is_valid_pw, pw_msg = _validate_role_password(role_enum, password)
    if not is_valid_pw:
        return templates.TemplateResponse(
            request=request,
            name="reset_password.html",
            context={
                "invalid_token": False,
                "token": token,
                "form_grant": form_grant,
                "role": tok_record.role,
                "id_number": tok_record.target_id_number,
                "error": pw_msg,
            },
            status_code=status.HTTP_400_BAD_REQUEST,
        )

    role_rec = (
        db.query(AdminAccount).filter(AdminAccount.id == tok_record.user_id).first()
        or db.query(TeacherAccount).filter(TeacherAccount.id == tok_record.user_id).first()
        or db.query(StudentAccount).filter(StudentAccount.id == tok_record.user_id).first()
    )
    if not role_rec:
        role_rec, _ = _find_account_across_tables(db, tok_record.email)
    if not role_rec:
        role_rec, _ = _find_account_across_tables(db, tok_record.target_id_number)

    if not role_rec:
        return templates.TemplateResponse(
            request=request,
            name="reset_password.html",
            context={"invalid_token": True, "role": tok_record.role, "id_number": tok_record.target_id_number},
        )

    role_rec.password_hash = hash_password(password)
    role_rec.activation_status = "Active & Set"
    role_rec.login_attempts = 0
    role_rec.locked_until = None
    role_rec.locked_ip = None
    role_rec.otp_code = None
    role_rec.otp_expires_at = None
    tok_record.is_used = True
    user = upsert_user_from_role_record(db, role_rec, commit=True)

    log_audit(
        db,
        "PASSWORD_RESET_COMPLETED",
        user=user,
        request=request,
        target_type="user",
        target_id=str(user.id),
        details={"role": user.role.value},
    )

    return RedirectResponse(
        url="/auth/login?success=Password+reset+successfully.+Please+sign+in+with+your+new+password.",
        status_code=status.HTTP_302_FOUND,
    )


@router.post("/appearance")
async def update_appearance_preference(
    request: Request,
    payload: dict = Body(default={}),
    db: Session = Depends(get_db),
):
    """Persist color theme and layout preference across all pages for the current user."""
    ensure_appearance_columns(db)
    theme = normalize_theme(payload.get("theme"))
    layout = normalize_layout(payload.get("layout"))

    user = get_current_user_optional(request, db)
    if user:
        user.preferred_theme = theme
        user.preferred_layout = layout
        upsert_role_table_from_user(db, user, commit=True)

    return JSONResponse({"ok": True, "theme": theme, "layout": layout})


@router.get("/signup/complete", response_class=HTMLResponse)
def signup_complete_page(
    request: Request,
    token: str,
    db: Session = Depends(get_db),
):
    auth_token = db.query(AuthToken).filter(
        AuthToken.token == token,
        AuthToken.purpose == "SIGNUP",
        AuthToken.is_used == False,
    ).first()

    if not auth_token or auth_token.expires_at < datetime.utcnow():
        return templates.TemplateResponse(
            request=request,
            name="signup_complete.html",
            context={"token_invalid": True, "error": "This registration link is invalid or has expired. Please sign up again."},
            status_code=status.HTTP_400_BAD_REQUEST,
        )

    grade_levels = [
        "Grade 6", "Grade 7", "Grade 8", "Grade 9", "Grade 10",
        "Grade 11 Natural Science", "Grade 11 Social Science",
        "Grade 12 Natural Science", "Grade 12 Social Science",
    ]
    curriculum_subjects = [
        "English", "Mathematics", "Biology", "Chemistry", "Physics",
        "History", "Geography", "Civics", "Economics", "ICT",
    ]

    return templates.TemplateResponse(
        request=request,
        name="signup_complete.html",
        context={
            "token": token,
            "role": auth_token.role,
            "id_number": auth_token.target_id_number,
            "email": auth_token.email,
            "grade_levels": grade_levels,
            "curriculum_subjects": curriculum_subjects,
        },
    )


@router.post("/signup/complete", response_class=HTMLResponse)
def process_signup_complete(
    request: Request,
    token: str = Form(...),
    first_name: str = Form(...),
    last_name: str = Form(...),
    birthday: str = Form(""),
    gender: str = Form(""),
    password: str = Form(...),
    confirm_password: str = Form(...),
    department: Optional[str] = Form(None),
    departments: List[str] = Form([]),
    sections: List[str] = Form([]),
    grade_levels: List[str] = Form([]),
    subjects: List[str] = Form([]),
    student_grade: Optional[str] = Form(None),
    student_stream: Optional[str] = Form(None),
    student_section: Optional[str] = Form(None),
    db: Session = Depends(get_db),
):
    auth_token = db.query(AuthToken).filter(
        AuthToken.token == token,
        AuthToken.purpose == "SIGNUP",
        AuthToken.is_used == False,
    ).first()

    if not auth_token or auth_token.expires_at < datetime.utcnow():
        return templates.TemplateResponse(
            request=request,
            name="signup_complete.html",
            context={"token_invalid": True, "error": "This registration link is invalid or has expired."},
            status_code=status.HTTP_400_BAD_REQUEST,
        )

    if password != confirm_password:
        return templates.TemplateResponse(
            request=request,
            name="signup_complete.html",
            context={"token": token, "role": auth_token.role, "id_number": auth_token.target_id_number, "email": auth_token.email, "error": "Passwords do not match."},
            status_code=status.HTTP_400_BAD_REQUEST,
        )

    full_name = f"{first_name.strip()} {last_name.strip()}".strip()
    pw_hash = hash_password(password)
    clean_email = auth_token.email.strip().lower()
    role_enum = RoleEnum(auth_token.role)

    final_grade = student_grade
    if role_enum == RoleEnum.STUDENT and student_grade in ("Grade 11", "Grade 12") and student_stream:
        final_grade = f"{student_grade} {student_stream}"
    elif role_enum == RoleEnum.TEACHER and grade_levels:
        final_grade = ", ".join(grade_levels)

    final_dept = department
    if role_enum == RoleEnum.TEACHER and departments:
        final_dept = ", ".join(departments)
    elif role_enum == RoleEnum.STUDENT and student_stream:
        final_dept = student_stream

    final_section = student_section if role_enum == RoleEnum.STUDENT else (", ".join(sections) if sections else None)
    final_subject = ", ".join(subjects) if subjects else None

    if role_enum == RoleEnum.STUDENT:
        rec = db.query(StudentAccount).filter(func.lower(StudentAccount.student_id_number) == auth_token.target_id_number.lower()).first()
        if rec:
            rec.full_name = full_name
            rec.email = clean_email
            rec.password_hash = pw_hash
            rec.grade_level = final_grade or rec.grade_level
            rec.department = final_dept or rec.department
            rec.section = final_section or rec.section
            rec.activation_status = "Active & Set"
            rec.is_active = True
    elif role_enum == RoleEnum.TEACHER:
        rec = db.query(TeacherAccount).filter(func.lower(TeacherAccount.faculty_id) == auth_token.target_id_number.lower()).first()
        if rec:
            rec.full_name = full_name
            rec.email = clean_email
            rec.password_hash = pw_hash
            rec.grade_level = final_grade or rec.grade_level
            rec.department = final_dept or rec.department
            rec.section = final_section or rec.section
            rec.subject = final_subject or rec.subject
            rec.activation_status = "Active & Set"
            rec.is_active = True
    else:
        rec = db.query(AdminAccount).filter(func.lower(AdminAccount.faculty_id) == auth_token.target_id_number.lower()).first()
        if rec:
            rec.full_name = full_name
            rec.email = clean_email
            rec.password_hash = pw_hash
            rec.department = final_dept or rec.department
            rec.activation_status = "Active & Set"
            rec.is_active = True

    user = db.query(User).filter(func.lower(User.email) == clean_email).first()
    if not user:
        user = User(
            email=clean_email,
            password_hash=pw_hash,
            full_name=full_name,
            role=role_enum,
            student_id_number=auth_token.target_id_number if role_enum == RoleEnum.STUDENT else None,
            faculty_id=auth_token.target_id_number if role_enum != RoleEnum.STUDENT else None,
            grade_level=final_grade,
            department=final_dept,
            section=final_section,
            subject=final_subject,
            activation_status="Active & Set",
            is_active=True,
        )
        db.add(user)
    else:
        user.password_hash = pw_hash
        user.full_name = full_name
        user.activation_status = "Active & Set"
        user.is_active = True

    auth_token.is_used = True
    auth_token.purpose = "SIGNUP_COMPLETED"
    db.commit()

    try:
        from app.email_service import send_welcome_email
        send_welcome_email(clean_email, full_name, role_enum.value.replace("_", " ").title())
    except Exception:
        pass

    return RedirectResponse(url="/auth/login?activated=1", status_code=status.HTTP_302_FOUND)

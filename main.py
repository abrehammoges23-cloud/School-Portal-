import enum
import json
import os
from dotenv import load_dotenv

load_dotenv()

import uvicorn
from contextlib import asynccontextmanager
from fastapi import FastAPI, Request, Depends, status, WebSocket, WebSocketDisconnect
from fastapi.responses import RedirectResponse, HTMLResponse
from fastapi.templating import Jinja2Templates
from fastapi.staticfiles import StaticFiles
from sqlalchemy import inspect, text
from sqlalchemy.orm import Session, sessionmaker
from app.database import get_db, engine, Base
from app import models as app_models
from app.models import (
    RoleEnum, User, StudentAccount, TeacherAccount, AdminAccount,
    upsert_role_table_from_user, upsert_user_from_role_record, migrate_all_accounts_to_separate_tables
)
from app.auth import get_current_user, get_current_user_optional, decode_session_token, COOKIE_NAME
from app.audit import log_audit
from app.seed_data import seed_database
from app.routers import auth, admin, teacher, student, reports, messages, live_class, library, roster, assignments, lesson_plans
from app.websocket_manager import ws_manager

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
static_dir = os.path.join(BASE_DIR, "app", "static")
uploads_dir = os.path.join(static_dir, "uploads", "questions")
os.makedirs(uploads_dir, exist_ok=True)
templates = Jinja2Templates(directory=os.path.join(BASE_DIR, "app", "templates"))


def _sql_type_for_column(col) -> str:
    col_type = col.type.__class__.__name__.upper()
    if "BOOL" in col_type:
        sql_type = "BOOLEAN"
    elif "INT" in col_type:
        sql_type = "INTEGER"
    elif "FLOAT" in col_type or "NUMERIC" in col_type or "REAL" in col_type:
        sql_type = "DOUBLE PRECISION"
    elif "DATETIME" in col_type or "TIMESTAMP" in col_type:
        sql_type = "TIMESTAMP"
    elif "DATE" in col_type:
        sql_type = "DATE"
    elif "JSON" in col_type:
        sql_type = "TEXT"
    elif "VARCHAR" in col_type or "STRING" in col_type:
        length = getattr(col.type, "length", None)
        sql_type = f"VARCHAR({length})" if length else "TEXT"
    else:
        sql_type = "TEXT"

    if col.default is not None and getattr(col.default, "arg", None) is not None and not callable(col.default.arg):
        val = col.default.arg
        if isinstance(val, bool):
            sql_type += f" DEFAULT {'TRUE' if val else 'FALSE'}"
        elif isinstance(val, (int, float)):
            sql_type += f" DEFAULT {val}"
        elif isinstance(val, str):
            escaped = val.replace("'", "''")
            sql_type += f" DEFAULT '{escaped}'"

    return sql_type


def ensure_all_enum_values():
    enum_values_by_type: dict[str, list[str]] = {}
    for attr_name in dir(app_models):
        attr = getattr(app_models, attr_name)
        if isinstance(attr, type) and issubclass(attr, enum.Enum) and attr_name.endswith("Enum"):
            enum_key = attr_name.lower()
            bucket = enum_values_by_type.setdefault(enum_key, [])
            for member in attr:
                val = str(member.value)
                if val not in bucket:
                    bucket.append(val)

    for table in Base.metadata.tables.values():
        for col in table.columns:
            col_type = col.type
            enum_name = getattr(col_type, "name", None)
            enum_vals = getattr(col_type, "enums", None)
            if enum_name and enum_vals:
                bucket = enum_values_by_type.setdefault(enum_name.lower(), [])
                for v in enum_vals:
                    val_str = str(v)
                    if val_str not in bucket:
                        bucket.append(val_str)

    if not enum_values_by_type:
        return

    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        rows = conn.execute(
            text(
                """
                SELECT t.typname AS actual_name, lower(t.typname) AS enum_name, e.enumlabel AS enum_label
                FROM pg_type t
                JOIN pg_enum e ON t.oid = e.enumtypid
                JOIN pg_namespace n ON n.oid = t.typnamespace
                WHERE n.nspname = 'public'
                """
            )
        ).fetchall()

        pg_enum_actual_names: dict[str, str] = {}
        existing_by_type: dict[str, set[str]] = {}
        for r in rows:
            pg_enum_actual_names[r.enum_name] = r.actual_name
            existing_by_type.setdefault(r.enum_name, set()).add(r.enum_label)

        for enum_name, expected_vals in enum_values_by_type.items():
            if enum_name not in existing_by_type:
                continue
            actual_type_name = pg_enum_actual_names[enum_name]
            existing_vals = existing_by_type[enum_name]
            for val in expected_vals:
                if val not in existing_vals:
                    escaped_val = val.replace("'", "''")
                    conn.execute(
                        text(f'ALTER TYPE "{actual_type_name}" ADD VALUE IF NOT EXISTS \'{escaped_val}\'')
                    )


def ensure_all_model_columns():
    inspector = inspect(engine)
    existing_tables = set(inspector.get_table_names())

    with engine.begin() as conn:
        for table_name, table in Base.metadata.tables.items():
            if table_name not in existing_tables:
                continue
            existing_cols = {c["name"] for c in inspector.get_columns(table_name)}
            for col in table.columns:
                if col.name not in existing_cols:
                    col_def = _sql_type_for_column(col)
                    conn.execute(
                        text(f'ALTER TABLE "{table_name}" ADD COLUMN IF NOT EXISTS "{col.name}" {col_def}')
                    )


@asynccontextmanager
async def lifespan(app: FastAPI):
    ensure_all_enum_values()
    ensure_all_model_columns()
    seed_database()
    _sync_db = sessionmaker(autocommit=False, autoflush=False, bind=engine)()
    try:
        migrate_all_accounts_to_separate_tables(_sync_db)
    finally:
        _sync_db.close()
    yield


app = FastAPI(
    title="SmartExam - School Portal",
    description="High-concurrency exam system with role-based access control, simultaneous scheduling, and live supervision.",
    version="2.0.0",
    lifespan=lifespan,
)

AUDIT_SKIP_PREFIXES = ("/static", "/favicon.ico")
AUDIT_SKIP_GET_PATHS: set[str] = set()
STATE_CHANGING_GET_PATHS: set[str] = {"/auth/logout"}


@app.middleware("http")
async def audit_middleware(request: Request, call_next):
    path = request.url.path
    if path.startswith(AUDIT_SKIP_PREFIXES):
        return await call_next(request)
    if path.startswith("/live-class/") and path.endswith("/state") and request.method == "GET":
        return await call_next(request)
    if request.method == "GET" and path in AUDIT_SKIP_GET_PATHS:
        return await call_next(request)

    response = await call_next(request)
    if request.method not in ("POST", "PUT", "PATCH", "DELETE") and path not in STATE_CHANGING_GET_PATHS:
        return response

    local_db = sessionmaker(autocommit=False, autoflush=False, bind=engine)()
    try:
        user = get_current_user_optional(request, local_db)
        if user is not None:
            log_audit(
                local_db,
                action=f"{request.method} {path}",
                user=user,
                request=request,
                target_type="http",
                target_id=None,
                details={
                    "route": path,
                    "method": request.method,
                    "status_code": response.status_code,
                },
                fallback_identifier=(
                    getattr(user, "email", None)
                    or getattr(user, "full_name", None)
                    or str(getattr(user, "id", ""))
                ),
            )
    except Exception:
        pass
    finally:
        local_db.close()

    return response


app.mount("/static", StaticFiles(directory=static_dir), name="static")

app.include_router(auth.router)
app.include_router(admin.router)
app.include_router(teacher.router)
app.include_router(student.router)
app.include_router(reports.router)
app.include_router(messages.router)
app.include_router(live_class.router)
app.include_router(library.router)
app.include_router(roster.router)
app.include_router(assignments.router)
app.include_router(lesson_plans.router)

from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

ACCESS_DENIED_MESSAGE = "You're not allowed to this page, please contact your administrator."

TEACHER_PRIVILEGE_DEFS = [
    ("student_db_access", "Student Database", "View and manage student records for assigned classes"),
    ("facility_db_access", "Faculty Database", "View faculty and staff directory records"),
    ("announcements_manage", "Announcement", "Create and manage school announcements"),
]

STANDARD_ADMIN_PRIVILEGE_DEFS = [
    ("roster_management", "Roster Management", "Manage and access academic and student rosters"),
    ("student_db_access", "Student Database", "Access and administer student records"),
    ("facility_db_access", "Faculty Database", "Access and administer faculty records"),
    ("announcements_manage", "Announcement", "Manage and publish institutional announcements"),
    ("audit_log_access", "Audit Log", "Review system audit logs and user activity"),
    ("main_roster_access", "Main Roster", "Access and manage master academic rosters"),
    ("exam_management", "Exam Management", "Configure, schedule, and launch examinations"),
    ("supervise_live_exam", "Supervise Live Exam", "Monitor and supervise active live exam sessions"),
]


@app.exception_handler(StarletteHTTPException)
async def custom_http_exception_handler(request: Request, exc: StarletteHTTPException):
    if exc.status_code == status.HTTP_403_FORBIDDEN:
        accept = request.headers.get("accept", "")
        if "application/json" in accept and "text/html" not in accept:
            return JSONResponse(status_code=403, content={"detail": ACCESS_DENIED_MESSAGE})
        html_content = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Access Restricted — School Portal</title>
  <style>
    body {{
      margin: 0;
      min-height: 100vh;
      display: flex;
      align-items: center;
      justify-content: center;
      padding: 24px;
      background: #FBF8F1;
      color: #2C352E;
      font-family: "Segoe UI", Tahoma, Geneva, Verdana, sans-serif;
    }}
    .notice-card {{
      max-width: 520px;
      width: 100%;
      background: #FFFDF9;
      border: 2px solid #D8CEB8;
      border-top: 6px solid #2F6F4E;
      border-radius: 16px;
      padding: 32px 28px;
      text-align: center;
      box-shadow: 0 10px 28px rgba(44, 53, 46, 0.08);
    }}
    .badge {{
      display: inline-block;
      background: #E8F3EC;
      color: #24583D;
      border: 1px solid #B8D8C5;
      font-size: 12px;
      font-weight: 700;
      letter-spacing: 0.04em;
      text-transform: uppercase;
      padding: 5px 12px;
      border-radius: 999px;
      margin-bottom: 14px;
    }}
    h1 {{
      margin: 0 0 12px;
      font-size: 22px;
      color: #24583D;
    }}
    p {{
      margin: 0 0 24px;
      font-size: 15px;
      line-height: 1.6;
      color: #49564C;
    }}
    .btn-home {{
      display: inline-block;
      background: #2F6F4E;
      color: #FFFDF9;
      text-decoration: none;
      font-weight: 700;
      font-size: 14px;
      padding: 11px 22px;
      border-radius: 10px;
    }}
    .btn-home:hover {{
      background: #24583D;
    }}
  </style>
</head>
<body>
  <div class="notice-card">
    <div class="badge">Academic Access Notice</div>
    <h1>Access Restricted</h1>
    <p>{ACCESS_DENIED_MESSAGE}</p>
    <a href="/" class="btn-home">Dashboard</a>
  </div>
</body>
</html>"""
        return HTMLResponse(content=html_content, status_code=403)

    return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})


def _role_str(u) -> str:
    r = getattr(u, "role", "")
    return str(getattr(r, "value", r) or "").upper()


def _user_has_priv(u, key: str) -> bool:
    if callable(getattr(u, "has_privilege", None)):
        try:
            return bool(u.has_privilege(key))
        except Exception:
            pass
    privs = getattr(u, "privileges", None)
    if isinstance(privs, (list, set, tuple)):
        return key in privs
    return False


def _set_user_privs(u, priv_list: list[str], db: Session):
    if callable(getattr(u, "set_privileges", None)):
        u.set_privileges(priv_list)
    elif hasattr(u, "privileges"):
        setattr(u, "privileges", priv_list)
    db.add(u)
    upsert_role_table_from_user(db, u, commit=True)


def _build_privilege_cards(user_obj, account_type: str):
    defs = TEACHER_PRIVILEGE_DEFS if account_type == "teacher" else STANDARD_ADMIN_PRIVILEGE_DEFS
    cards = []
    for key, label, desc in defs:
        cards.append({
            "key": key,
            "label": label,
            "description": desc,
            "enabled": _user_has_priv(user_obj, key) if user_obj is not None else False,
        })
    return cards


def _get_standard_admin_targets(db: Session) -> list[AdminAccount]:
    return (
        db.query(AdminAccount)
        .filter(AdminAccount.role == RoleEnum.STANDARD_ADMIN)
        .order_by(AdminAccount.full_name, AdminAccount.email)
        .all()
    )


def _render_privileges_page(
    request: Request,
    db: Session,
    current_user: User,
    account_type: str = "standard_admin",
    selected_user_id: str | None = None,
    updated: str | None = None,
    error: str | None = None,
):
    filtered_users = _get_standard_admin_targets(db)

    selected_user = None
    if selected_user_id:
        for u in filtered_users:
            if str(u.id) == str(selected_user_id):
                selected_user = u
                break
    if selected_user is None and filtered_users:
        selected_user = filtered_users[0]

    privilege_cards = _build_privilege_cards(selected_user, "standard_admin")

    return templates.TemplateResponse(
        request=request,
        name="privileges.html",
        context={
            "user": current_user,
            "account_type": "standard_admin",
            "users_list": filtered_users,
            "selected_user": selected_user,
            "target_is_super_admin": False,
            "privilege_cards": privilege_cards,
            "updated": updated,
            "error": error,
        },
    )


@app.get("/admin/privileges", response_class=HTMLResponse)
def super_admin_privileges_view(
    request: Request,
    account_type: str = "standard_admin",
    selected_user_id: str | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    if _role_str(current_user) != "SUPER_ADMIN":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ACCESS_DENIED_MESSAGE)
    return _render_privileges_page(
        request=request,
        db=db,
        current_user=current_user,
        account_type="standard_admin",
        selected_user_id=selected_user_id,
    )


@app.post("/admin/privileges/update", response_class=HTMLResponse)
async def super_admin_privileges_update(
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    if _role_str(current_user) != "SUPER_ADMIN":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=ACCESS_DENIED_MESSAGE)

    form = await request.form()
    target_user_id = str(form.get("target_user_id") or "")
    action = str(form.get("action") or "save").strip().lower()
    submitted_privs = [str(x) for x in form.getlist("privileges")]

    allowed_keys = {k for k, _, _ in STANDARD_ADMIN_PRIVILEGE_DEFS}
    standard_admins = _get_standard_admin_targets(db)
    target_admin = next((a for a in standard_admins if str(a.id) == str(target_user_id)), None)

    if not target_admin:
        return _render_privileges_page(
            request=request,
            db=db,
            current_user=current_user,
            account_type="standard_admin",
            selected_user_id=target_user_id,
            error="Target Standard Admin account was not found. Privileges can only be assigned to Standard Admins.",
        )

    target_user = upsert_user_from_role_record(db, target_admin, commit=False)

    if action == "reset_default":
        default_keys = [k for k, _, _ in STANDARD_ADMIN_PRIVILEGE_DEFS]
        _set_user_privs(target_user, default_keys, db)
        msg = f"Privileges reset to default for {target_admin.full_name or target_admin.email}."
    else:
        filtered_privs = [k for k in submitted_privs if k in allowed_keys]
        _set_user_privs(target_user, filtered_privs, db)
        msg = f"Privileges updated for {target_admin.full_name or target_admin.email}."

    return _render_privileges_page(
        request=request,
        db=db,
        current_user=current_user,
        account_type="standard_admin",
        selected_user_id=str(target_admin.id),
        updated=msg,
    )



@app.websocket("/ws/proctor")
async def websocket_proctor_endpoint(websocket: WebSocket):
    await ws_manager.connect_proctor(websocket)
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        ws_manager.disconnect_proctor(websocket)
    except Exception:
        ws_manager.disconnect_proctor(websocket)


@app.websocket("/ws/exam/{session_id}")
async def websocket_exam_endpoint(websocket: WebSocket, session_id: str):
    exam_id = websocket.query_params.get("exam_id", "")
    await ws_manager.connect_student(session_id, exam_id, websocket)
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        ws_manager.disconnect_student(session_id, websocket)
    except Exception:
        ws_manager.disconnect_student(session_id, websocket)


def _lookup_user_display_name(user_id: str, fallback: str) -> str:
    db = sessionmaker(autocommit=False, autoflush=False, bind=engine)()
    try:
        u = db.query(User).filter(User.id == user_id).first()
        if u and getattr(u, "full_name", None):
            return str(u.full_name)
    except Exception:
        pass
    finally:
        db.close()
    return fallback


@app.websocket("/ws/live-class/{session_id}")
async def websocket_live_class_endpoint(websocket: WebSocket, session_id: str):
    token = websocket.cookies.get(COOKIE_NAME) or websocket.query_params.get("token", "")
    payload = decode_session_token(token) if token else None
    if not payload or not payload.get("user_id"):
        await websocket.close(code=4401)
        return

    user_id = str(payload["user_id"])
    role = str(payload.get("role", ""))
    raw_name = str(payload.get("full_name") or payload.get("name") or "")
    full_name = raw_name or _lookup_user_display_name(user_id, user_id)

    await ws_manager.connect_live_room(session_id, user_id, role, websocket, full_name=full_name)
    existing_peers = ws_manager.get_live_room_peers(session_id, exclude_ws=websocket)
    await websocket.send_json({"type": "room_peers", "peers": existing_peers})
    await ws_manager.broadcast_live_room(
        session_id,
        {"type": "peer_joined", "user_id": user_id, "role": role, "full_name": full_name},
        exclude_ws=websocket,
    )

    try:
        while True:
            raw_text = await websocket.receive_text()
            try:
                msg = json.loads(raw_text)
            except Exception:
                continue
            msg_type = msg.get("type")
            if msg_type in ("webrtc_offer", "webrtc_answer", "ice_candidate"):
                target_user_id = msg.get("target_user_id")
                forward_payload = {
                    "type": msg_type,
                    "from_user_id": user_id,
                    "from_role": role,
                    "from_name": full_name,
                    "payload": msg.get("payload"),
                }
                if target_user_id:
                    await ws_manager.send_to_live_user(session_id, str(target_user_id), forward_payload)
                else:
                    await ws_manager.broadcast_live_room(session_id, forward_payload, exclude_ws=websocket)
            elif msg_type == "reaction":
                await ws_manager.broadcast_live_room(
                    session_id,
                    {"type": "reaction", "from_user_id": user_id, "from_name": full_name, "emoji": msg.get("emoji", "👍")},
                    exclude_ws=websocket,
                )
            elif msg_type == "chat_message":
                body_txt = str(msg.get("body") or "").strip()
                if body_txt:
                    await ws_manager.broadcast_live_room(
                        session_id,
                        {
                            "type": "chat_message",
                            "from_user_id": user_id,
                            "from_name": full_name,
                            "from_role": role,
                            "body": body_txt,
                        },
                        exclude_ws=None,
                    )
            elif msg_type == "hand_raised":
                await ws_manager.broadcast_live_room(
                    session_id,
                    {
                        "type": "hand_raised",
                        "from_user_id": user_id,
                        "from_name": full_name,
                        "raised": bool(msg.get("raised", True)),
                    },
                    exclude_ws=websocket,
                )
    except WebSocketDisconnect:
        left_uid = ws_manager.disconnect_live_room(session_id, websocket)
        if left_uid:
            await ws_manager.broadcast_live_room(session_id, {"type": "peer_left", "user_id": left_uid})
    except Exception:
        left_uid = ws_manager.disconnect_live_room(session_id, websocket)
        if left_uid:
            await ws_manager.broadcast_live_room(session_id, {"type": "peer_left", "user_id": left_uid})


@app.get("/", response_class=HTMLResponse)
def root_router(request: Request, db: Session = Depends(get_db)):
    user = get_current_user_optional(request, db)
    if not user:
        return templates.TemplateResponse(request=request, name="index.html")

    if user.role in [RoleEnum.SUPER_ADMIN, RoleEnum.STANDARD_ADMIN]:
        return RedirectResponse(url="/admin/dashboard", status_code=status.HTTP_302_FOUND)
    elif user.role == RoleEnum.TEACHER:
        return RedirectResponse(url="/teacher/dashboard", status_code=status.HTTP_302_FOUND)
    else:
        return RedirectResponse(url="/student/dashboard", status_code=status.HTTP_302_FOUND)


if __name__ == "__main__":
    port = int(os.getenv("PORT", 8000))
    host = os.getenv("HOST", "0.0.0.0")

    try:
        from app.email_service import get_lan_ip
        lan_ip = get_lan_ip()
    except Exception:
        lan_ip = "127.0.0.1"

    print("=" * 70)
    print("  EXAMINATION MANAGEMENT PORTAL - ABRESNET SOFTWARE AND IT LTD")
    print("=" * 70)
    print("  High-Concurrency Examination Engine & RBAC Supervision")
    print("  Database: PostgreSQL (smartexam_db)")
    print("-" * 70)
    print("  >>> OPEN THE PORTAL ON THIS SERVER COMPUTER:")
    print(f"      http://localhost:{port}")
    print(f"      http://127.0.0.1:{port}")
    print("")
    print("  >>> OPEN THE PORTAL FROM OTHER PCS / TABLETS (School LAN / Wi-Fi):")
    print(f"      http://{lan_ip}:{port}")
    print("-" * 70)
    print("  [!] NOTE: Do NOT type '0.0.0.0:8000' in web browsers (Windows rejects it).")
    print(f"      Always use: http://localhost:{port} or http://{lan_ip}:{port}")
    print("=" * 70 + "\n")

    uvicorn.run("main:app", host=host, port=port, reload=False)

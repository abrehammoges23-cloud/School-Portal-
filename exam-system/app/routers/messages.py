import os
import uuid
import shutil
from typing import Optional
from fastapi import APIRouter, Request, Depends, Form, File, UploadFile, HTTPException, status
from fastapi.responses import HTMLResponse, RedirectResponse, FileResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session
from sqlalchemy import or_, and_

from app.database import get_db
from app.models import User, Course, DirectMessage, RoleEnum
from app.auth import require_roles
from app.audit import log_audit

router = APIRouter(prefix="/messages", tags=["messages"])
templates = Jinja2Templates(directory=os.path.join(os.path.dirname(os.path.dirname(__file__)), "templates"))

UPLOAD_CHAT_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), "uploads", "chat")
os.makedirs(UPLOAD_CHAT_DIR, exist_ok=True)


def _detect_attachment_type(filename: str) -> str:
    ext = os.path.splitext(filename.lower())[1]
    if ext in {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}:
        return "image"
    if ext in {".mp3", ".wav", ".ogg", ".webm", ".m4a", ".aac"}:
        return "audio"
    if ext == ".pdf":
        return "pdf"
    if ext in {".ppt", ".pptx"}:
        return "ppt"
    return "doc"


def _search_users_by_full_name(db: Session, current_user_id: str, query: str):
    cleaned = " ".join(query.strip().split())
    if not cleaned:
        return []

    filters = [User.full_name.ilike(f"%{cleaned}%")]
    for part in cleaned.split(" "):
        if part:
            filters.append(User.full_name.ilike(f"%{part}%"))

    return (
        db.query(User)
        .filter(
            User.id != current_user_id,
            User.is_active == True,
            and_(*filters),
        )
        .order_by(User.full_name.asc())
        .limit(30)
        .all()
    )


@router.get("", response_class=HTMLResponse)
def messages_page(
    request: Request,
    peer_id: Optional[str] = None,
    course_id: Optional[str] = None,
    q: Optional[str] = None,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.STUDENT, RoleEnum.TEACHER, RoleEnum.STANDARD_ADMIN, RoleEnum.SUPER_ADMIN]))
):
    conversations = []
    search_results = []
    active_peer = None
    active_course = None
    thread_messages = []

    all_msgs = db.query(DirectMessage).filter(
        or_(DirectMessage.sender_id == user.id, DirectMessage.recipient_id == user.id)
    ).order_by(DirectMessage.created_at.desc()).all()

    seen_peers = {}
    for m in all_msgs:
        other = m.recipient if m.sender_id == user.id else m.sender
        if other and other.id not in seen_peers:
            preview = m.body or (f"[{m.attachment_type.upper()}] {m.attachment_name}" if m.attachment_name else "Attachment")
            seen_peers[other.id] = {
                "peer": other,
                "last_message": preview,
                "last_time": m.created_at,
                "unread": (m.recipient_id == user.id and not m.is_read)
            }
    conversations = list(seen_peers.values())

    if q and q.strip():
        search_results = _search_users_by_full_name(db, user.id, q)

    if peer_id:
        active_peer = db.query(User).filter(User.id == peer_id).first()
        if course_id:
            active_course = db.query(Course).filter(Course.id == course_id).first()
        if active_peer:
            thread_messages = db.query(DirectMessage).filter(
                or_(
                    and_(DirectMessage.sender_id == user.id, DirectMessage.recipient_id == active_peer.id),
                    and_(DirectMessage.sender_id == active_peer.id, DirectMessage.recipient_id == user.id)
                )
            ).order_by(DirectMessage.created_at.asc()).all()

            updated = False
            for tm in thread_messages:
                if tm.recipient_id == user.id and not tm.is_read:
                    tm.is_read = True
                    updated = True
            if updated:
                db.commit()

    return templates.TemplateResponse(
        request=request,
        name="messages.html",
        context={
            "user": user,
            "conversations": conversations,
            "search_results": search_results,
            "search_query": q or "",
            "active_peer": active_peer,
            "active_course": active_course,
            "thread_messages": thread_messages,
        }
    )


@router.post("/send")
async def send_message(
    request: Request,
    recipient_id: str = Form(...),
    course_id: Optional[str] = Form(None),
    body: Optional[str] = Form(""),
    file: Optional[UploadFile] = File(None),
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.STUDENT, RoleEnum.TEACHER, RoleEnum.STANDARD_ADMIN, RoleEnum.SUPER_ADMIN]))
):
    clean_body = (body or "").strip()
    c_id = course_id.strip() if course_id and course_id.strip() else None

    att_path = None
    att_name = None
    att_type = None
    att_size = 0
    msg = None

    if file and file.filename:
        safe_name = f"{uuid.uuid4().hex}_{os.path.basename(file.filename)}"
        dest_path = os.path.join(UPLOAD_CHAT_DIR, safe_name)
        with open(dest_path, "wb") as buffer:
            shutil.copyfileobj(file.file, buffer)
        att_path = dest_path
        att_name = file.filename
        att_type = _detect_attachment_type(file.filename)
        att_size = os.path.getsize(dest_path)

    if clean_body or att_path:
        msg = DirectMessage(
            sender_id=user.id,
            recipient_id=recipient_id,
            course_id=c_id,
            subject_line="Chat",
            body=clean_body,
            attachment_path=att_path,
            attachment_name=att_name,
            attachment_type=att_type,
            attachment_size=att_size,
            is_read=False
        )
        db.add(msg)
        db.commit()
    log_audit(db, "MESSAGE_SENT", user=user, request=request, target_type="direct_message", target_id=str(msg.id) if msg else None,
              details={"recipient_id": recipient_id, "course_id": c_id, "has_attachment": bool(att_path)})

    redirect_url = f"/messages?peer_id={recipient_id}"
    if c_id:
        redirect_url += f"&course_id={c_id}"
    return RedirectResponse(url=redirect_url, status_code=status.HTTP_303_SEE_OTHER)


@router.get("/attachment/{message_id}")
def get_chat_attachment(
    message_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.STUDENT, RoleEnum.TEACHER, RoleEnum.STANDARD_ADMIN, RoleEnum.SUPER_ADMIN]))
):
    msg = db.query(DirectMessage).filter(DirectMessage.id == message_id).first()
    if not msg or not msg.attachment_path or not os.path.exists(msg.attachment_path):
        raise HTTPException(status_code=404, detail="Attachment not found")
    if msg.sender_id != user.id and msg.recipient_id != user.id:
        raise HTTPException(status_code=403, detail="Access denied")

    if msg.attachment_type in ("image", "audio"):
        return FileResponse(msg.attachment_path)
    return FileResponse(msg.attachment_path, filename=msg.attachment_name or "attachment")
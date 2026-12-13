import os
import random
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from pydantic import BaseModel
from fastapi import APIRouter, Request, Depends, Form, status, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session
from sqlalchemy import text
from app.database import get_db
from app.models import (
    User, Course, Enrollment, Exam, Question, QuestionOption,
    ExamSession, StudentAnswer, RoleEnum, ExamStatusEnum,
    SessionStatusEnum, Announcement, LibraryBook
)
from app.auth import require_roles
from app.audit import log_audit
from app.grading import (
    finalize_session, is_past_deadline, seconds_remaining,
)
from app.websocket_manager import ws_manager
from app.routers.library import parse_youtube_url

router = APIRouter(prefix="/student", tags=["student"])
templates = Jinja2Templates(directory=os.path.join(os.path.dirname(os.path.dirname(__file__)), "templates"))

UNIT_CHOICES: List[str] = [f"Unit {i}" for i in range(1, 15)]
SECTION_CHOICES: List[str] = [f"Section {i}" for i in range(1, 11)]


class AutosaveRequest(BaseModel):
    session_id: str
    question_id: str
    selected_option_id: Optional[str] = None
    text_response: Optional[str] = None


class ViolationReportRequest(BaseModel):
    session_id: str
    violation_type: str
    details: Optional[str] = None


def _ensure_postgres_library_schema(db: Session) -> None:
    """Ensure section and media metadata columns exist in PostgreSQL/SQLite library_books."""
    try:
        bind = db.get_bind()
        dialect_name = (bind.dialect.name if bind and bind.dialect else "").lower()
        if dialect_name == "sqlite":
            rows = db.execute(text("PRAGMA table_info(library_books)")).fetchall()
            cols = {r[1] for r in rows}
            stmts = []
            if "section" not in cols:
                stmts.append("ALTER TABLE library_books ADD COLUMN section VARCHAR(100) NOT NULL DEFAULT 'ALL'")
            if "unit" not in cols:
                stmts.append("ALTER TABLE library_books ADD COLUMN unit VARCHAR(50) NOT NULL DEFAULT 'Unit 1'")
            if "media_category" not in cols:
                stmts.append("ALTER TABLE library_books ADD COLUMN media_category VARCHAR(32) NOT NULL DEFAULT 'book'")
            if "youtube_url" not in cols:
                stmts.append("ALTER TABLE library_books ADD COLUMN youtube_url TEXT")
            if "youtube_video_id" not in cols:
                stmts.append("ALTER TABLE library_books ADD COLUMN youtube_video_id VARCHAR(64)")
            if "mime_type" not in cols:
                stmts.append("ALTER TABLE library_books ADD COLUMN mime_type VARCHAR(128)")
            if "file_data" not in cols:
                stmts.append("ALTER TABLE library_books ADD COLUMN file_data BLOB")
            for sql_cmd in stmts:
                db.execute(text(sql_cmd))
            if stmts:
                db.commit()
        else:
            db.execute(text("ALTER TABLE library_books ADD COLUMN IF NOT EXISTS section VARCHAR(100) NOT NULL DEFAULT 'ALL'"))
            db.execute(text("ALTER TABLE library_books ADD COLUMN IF NOT EXISTS unit VARCHAR(50) NOT NULL DEFAULT 'Unit 1'"))
            db.execute(text("ALTER TABLE library_books ADD COLUMN IF NOT EXISTS media_category VARCHAR(32) NOT NULL DEFAULT 'book'"))
            db.execute(text("ALTER TABLE library_books ADD COLUMN IF NOT EXISTS youtube_url TEXT"))
            db.execute(text("ALTER TABLE library_books ADD COLUMN IF NOT EXISTS youtube_video_id VARCHAR(64)"))
            db.execute(text("ALTER TABLE library_books ADD COLUMN IF NOT EXISTS mime_type VARCHAR(128)"))
            db.execute(text("ALTER TABLE library_books ADD COLUMN IF NOT EXISTS file_data BYTEA"))
            db.commit()
    except Exception:
        try:
            db.rollback()
        except Exception:
            pass


def check_and_activate_scheduled_exams(db: Session):
    """Auto-launch scheduled exams that have reached their scheduled start time."""
    now = datetime.utcnow()
    scheduled_exams = db.query(Exam).filter(
        Exam.status == ExamStatusEnum.SCHEDULED,
        Exam.scheduled_at <= now
    ).all()
    for ex in scheduled_exams:
        ex.status = ExamStatusEnum.ACTIVE
        ex.start_window = now
        if ex.exam_mode == "PRACTICE":
            ex.end_window = datetime(2099, 1, 1)
        else:
            h = ex.availability_hours or 3
            m = ex.availability_minutes or 0
            ex.end_window = now + timedelta(hours=h, minutes=m)
    if scheduled_exams:
        db.commit()


def _resolve_target_grade_key(user: User) -> Optional[str]:
    s_grade = user.grade_level or ""
    if "Grade 6" in s_grade:
        return "Grade 6"
    if "Grade 7" in s_grade:
        return "Grade 7"
    if "Grade 8" in s_grade:
        return "Grade 8"
    if "Grade 9" in s_grade:
        return "Grade 9"
    if "Grade 10" in s_grade:
        return "Grade 10"
    if "Grade 11" in s_grade:
        if (user.department and "Social" in user.department) or "Social" in s_grade:
            return "Grade 11 Social Science"
        return "Grade 11 Natural Science"
    if "Grade 12" in s_grade:
        if (user.department and "Social" in user.department) or "Social" in s_grade:
            return "Grade 12 Social Science"
        return "Grade 12 Natural Science"
    return None


def _normalize_section_key(raw_val: Optional[str]) -> str:
    cleaned = " ".join(str(raw_val or "").strip().lower().split())
    if not cleaned or cleaned in {"all", "all sections", "any"}:
        return "ALL"
    m = re.search(r"(?:sec(?:tion)?\s*)?(\d{1,2})$", cleaned)
    if m:
        num = int(m.group(1))
        if 1 <= num <= 20:
            return f"section {num}"
    return cleaned


def _section_matches(student_section_raw: Optional[str], item_section_raw: Optional[str]) -> bool:
    item_key = _normalize_section_key(item_section_raw)
    if item_key == "ALL":
        return True
    student_key = _normalize_section_key(student_section_raw)
    if not student_key or student_key == "ALL":
        return True
    return student_key == item_key


def _normalize_unit_label(raw_unit: Optional[str], title: Optional[str] = None) -> str:
    for candidate in (raw_unit or "", title or ""):
        match = re.search(r"\bunit\s*(\d{1,2})\b", str(candidate), flags=re.IGNORECASE)
        if match:
            num = int(match.group(1))
            if 1 <= num <= 14:
                return f"Unit {num}"
    return "Unit 1"


def _classify_library_item(item: LibraryBook) -> Dict[str, Any]:
    raw_name = item.original_filename or item.title or ""
    ext = Path(raw_name).suffix.lower()
    cat = (getattr(item, "media_category", None) or "").strip().lower()
    canonical_yt, yt_vid = parse_youtube_url(getattr(item, "youtube_video_id", None) or getattr(item, "youtube_url", None))
    is_yt = bool(yt_vid)

    if is_yt:
        viewer_type = "youtube"
        kind_label = "YOUTUBE AUDIO" if cat == "audio" else "YOUTUBE VIDEO"
        icon_class = "fa-brands fa-youtube"
        badge_classes = "bg-red-100 text-red-800 border-red-200"
        open_btn_classes = "bg-red-600 hover:bg-red-700 text-white"
    elif ext in {".mp4", ".webm", ".mov", ".ogg", ".mkv", ".avi"} or cat == "video":
        viewer_type = "video"
        kind_label = ext.lstrip(".").upper() or "VIDEO"
        icon_class = "fa-solid fa-film"
        badge_classes = "bg-rose-100 text-rose-800 border-rose-200"
        open_btn_classes = "bg-rose-600 hover:bg-rose-700 text-white"
    elif ext in {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac"} or cat in {"audio", "music"}:
        viewer_type = "audio"
        kind_label = ext.lstrip(".").upper() or "AUDIO"
        icon_class = "fa-solid fa-music"
        badge_classes = "bg-purple-100 text-purple-800 border-purple-200"
        open_btn_classes = "bg-purple-600 hover:bg-purple-700 text-white"
    elif ext in {".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg"} or cat in {"diagram", "image"}:
        viewer_type = "image"
        kind_label = ext.lstrip(".").upper() or "IMAGE"
        icon_class = "fa-solid fa-image"
        badge_classes = "bg-amber-100 text-amber-800 border-amber-200"
        open_btn_classes = "bg-amber-600 hover:bg-amber-700 text-white"
    elif ext == ".pdf":
        viewer_type = "pdf"
        kind_label = "PDF"
        icon_class = "fa-solid fa-book"
        badge_classes = "bg-indigo-100 text-indigo-800 border-indigo-200"
        open_btn_classes = "bg-indigo-600 hover:bg-indigo-700 text-white"
    elif ext == ".epub":
        viewer_type = "epub"
        kind_label = "EPUB"
        icon_class = "fa-solid fa-book"
        badge_classes = "bg-indigo-100 text-indigo-800 border-indigo-200"
        open_btn_classes = "bg-indigo-600 hover:bg-indigo-700 text-white"
    elif ext in {".docx", ".doc"}:
        viewer_type = "docx"
        kind_label = ext.lstrip(".").upper()
        icon_class = "fa-solid fa-book"
        badge_classes = "bg-blue-100 text-blue-800 border-blue-200"
        open_btn_classes = "bg-blue-600 hover:bg-blue-700 text-white"
    elif ext in {".pptx", ".ppt"}:
        viewer_type = "pptx"
        kind_label = ext.lstrip(".").upper()
        icon_class = "fa-solid fa-book"
        badge_classes = "bg-orange-100 text-orange-800 border-orange-200"
        open_btn_classes = "bg-orange-600 hover:bg-orange-700 text-white"
    elif ext in {".xlsx", ".xls", ".csv"}:
        viewer_type = "xlsx"
        kind_label = ext.lstrip(".").upper()
        icon_class = "fa-solid fa-table"
        badge_classes = "bg-emerald-100 text-emerald-800 border-emerald-200"
        open_btn_classes = "bg-emerald-600 hover:bg-emerald-700 text-white"
    elif ext == ".txt":
        viewer_type = "txt"
        kind_label = "TXT"
        icon_class = "fa-solid fa-file-lines"
        badge_classes = "bg-cyan-100 text-cyan-800 border-cyan-200"
        open_btn_classes = "bg-cyan-700 hover:bg-cyan-800 text-white"
    else:
        viewer_type = "generic"
        kind_label = ext.lstrip(".").upper() or "DOC"
        icon_class = "fa-solid fa-book"
        badge_classes = "bg-slate-100 text-slate-700 border-slate-200"
        open_btn_classes = "bg-indigo-600 hover:bg-indigo-700 text-white"

    has_db_blob = bool(getattr(item, "file_data", None))
    if is_yt:
        download_url = item.youtube_url or canonical_yt
        stream_url = f"/library/watch/{item.id}"
    else:
        download_url = f"/library/file/{item.id}?download=1" if has_db_blob else f"/teacher/library/{item.id}/download"
        stream_url = f"/library/file/{item.id}?inline=1" if has_db_blob else download_url

    raw_sec = (getattr(item, "section", None) or "ALL").strip()
    sec_display = "All Sections" if raw_sec.upper() == "ALL" else raw_sec.title()

    return {
        "id": item.id,
        "title": item.title,
        "filename": item.original_filename or raw_name,
        "ext": ext,
        "mime_type": getattr(item, "mime_type", None) or "application/octet-stream",
        "subject": (item.subject or "General").strip(),
        "grade_level": (item.grade_level or "").strip(),
        "section": sec_display,
        "unit": _normalize_unit_label(getattr(item, "unit", None), item.title),
        "description": item.description or "",
        "teacher_name": item.teacher.full_name if getattr(item, "teacher", None) else "Instructor",
        "file_size_mb": round(((item.file_size_bytes or 0) / 1024 / 1024), 2),
        "is_youtube": is_yt,
        "youtube_url": item.youtube_url or canonical_yt,
        "youtube_video_id": yt_vid,
        "embed_url": f"https://www.youtube-nocookie.com/embed/{yt_vid}" if yt_vid else None,
        "viewer_type": viewer_type,
        "media_category": cat or viewer_type,
        "kind_label": kind_label,
        "icon_class": icon_class,
        "badge_classes": badge_classes,
        "open_btn_classes": open_btn_classes,
        "download_url": download_url,
        "stream_url": stream_url,
    }


def _build_student_library_hierarchy(
    db: Session,
    user: User,
    enrollments: List[Enrollment],
    target_key: Optional[str],
    grade_courses: List[Course],
) -> Tuple[List[str], List[Dict[str, Any]], List[Dict[str, Any]]]:
    _ensure_postgres_library_schema(db)

    enrolled_subjects: List[str] = []
    for enr in enrollments:
        if enr.course and enr.course.title:
            title = enr.course.title.strip()
            if title and not any(title.lower() == existing.lower() for existing in enrolled_subjects):
                enrolled_subjects.append(title)

    if not enrolled_subjects:
        for c in grade_courses:
            if c.title:
                title = c.title.strip()
                if title and not any(title.lower() == existing.lower() for existing in enrolled_subjects):
                    enrolled_subjects.append(title)

    def _grade_tokens(raw_val: Optional[str]) -> set:
        tokens = set()
        if not raw_val:
            return tokens
        for part in re.split(r"[,;/|]+", str(raw_val)):
            p = " ".join(part.strip().lower().split())
            if not p:
                continue
            tokens.add(p)
            if p.startswith("grade "):
                tokens.add(p[6:].strip())
            m_num = re.search(r"\b(\d{1,2})\b", p)
            if m_num:
                tokens.add(m_num.group(1))
        return tokens

    student_grade_tokens = _grade_tokens(user.grade_level) | _grade_tokens(target_key)
    student_section = getattr(user, "section", None)
    all_books = db.query(LibraryBook).order_by(LibraryBook.created_at.desc()).all()

    matched_items: List[Dict[str, Any]] = []
    for b in all_books:
        b_raw = (b.grade_level or "").strip().lower()
        b_tokens = _grade_tokens(b.grade_level)

        grade_ok = False
        if not b_raw or b_raw in {"all", "all grades"}:
            grade_ok = True
        elif not student_grade_tokens:
            grade_ok = True
        elif student_grade_tokens & b_tokens:
            grade_ok = True
        else:
            for st in student_grade_tokens:
                for bt in b_tokens:
                    if len(st) >= 3 and len(bt) >= 3 and (st in bt or bt in st):
                        grade_ok = True
                        break
                if grade_ok:
                    break

        if not grade_ok:
            continue

        if not _section_matches(student_section, getattr(b, "section", None)):
            continue

        subj_clean = (b.subject or "").strip()
        if enrolled_subjects:
            if not any(subj_clean.lower() == es.lower() for es in enrolled_subjects):
                continue

        matched_items.append(_classify_library_item(b))

    subjects_order: List[str] = list(enrolled_subjects)
    for it in matched_items:
        s_title = (it.get("subject") or "").strip()
        if s_title and not any(s_title.lower() == existing.lower() for existing in subjects_order):
            subjects_order.append(s_title)

    subject_hierarchy: List[Dict[str, Any]] = []
    for subj in subjects_order:
        subj_items = [
            it for it in matched_items
            if (it.get("subject") or "General").strip().lower() == subj.lower()
        ]
        subject_hierarchy.append({
            "subject": subj,
            "units": [],
            "materials": subj_items,
            "items": subj_items,
            "total_items": len(subj_items),
        })

    return subjects_order, matched_items, subject_hierarchy


@router.get("/dashboard", response_class=HTMLResponse)
def student_dashboard(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.STUDENT]))
):
    check_and_activate_scheduled_exams(db)

    enrollments = db.query(Enrollment).filter(Enrollment.student_id == user.id).all()
    enrolled_course_ids = [e.course_id for e in enrollments]

    target_key = _resolve_target_grade_key(user)
    if target_key:
        grade_courses = db.query(Course).filter(Course.grade_level == target_key).all()
        grade_course_ids = [c.id for c in grade_courses]
    else:
        grade_courses = []
        grade_course_ids = []

    all_course_ids = list(set(enrolled_course_ids + grade_course_ids))

    raw_active_exams = (
        db.query(Exam)
        .filter(Exam.course_id.in_(all_course_ids), Exam.status == ExamStatusEnum.ACTIVE)
        .all()
    )

    active_exams = []
    for ex in raw_active_exams:
        if ex.target_grade_level and ex.target_grade_level != "ALL":
            if target_key and ex.target_grade_level != target_key:
                continue
            elif not target_key and user.grade_level and ex.target_grade_level not in user.grade_level:
                continue
        active_exams.append(ex)

    ended_sessions = (
        db.query(ExamSession)
        .filter(
            ExamSession.student_id == user.id,
            ExamSession.status.in_([SessionStatusEnum.SUBMITTED, SessionStatusEnum.TIMED_OUT])
        )
        .all()
    )

    ended_sessions_map = {s.exam_id: s for s in ended_sessions}

    submitted_exam_ids = {
        s.exam_id for s in ended_sessions
        if s.status == SessionStatusEnum.SUBMITTED
    }
    now = datetime.utcnow()
    in_progress_exam_ids = {
        s.exam_id for s in db.query(ExamSession).filter(
            ExamSession.student_id == user.id,
            ExamSession.status == SessionStatusEnum.IN_PROGRESS
        ).all()
    }
    available_active_exams = [
        e for e in active_exams
        if e.id not in submitted_exam_ids
        and (e.id in in_progress_exam_ids or e.start_window <= now <= e.end_window)
    ]

    announcements = db.query(Announcement).filter(
        (Announcement.target_role == "ALL") |
        (Announcement.target_role == "STUDENT")
    ).order_by(Announcement.created_at.desc()).limit(5).all()

    enrolled_subjects, library_books, library_hierarchy = _build_student_library_hierarchy(
        db=db,
        user=user,
        enrollments=enrollments,
        target_key=target_key,
        grade_courses=grade_courses,
    )

    return templates.TemplateResponse(
        request=request,
        name="student/dashboard.html",
        context={
            "user": user,
            "show_welcome_banner": (datetime.utcnow() - user.created_at).total_seconds() < 86400 if getattr(user, "created_at", None) else False,
            "active_exams": available_active_exams,
            "ended_sessions_map": ended_sessions_map,
            "completed_sessions": ended_sessions,
            "announcements": announcements,
            "enrolled_subjects": enrolled_subjects,
            "library_books": library_books,
            "library_hierarchy": library_hierarchy,
            "unit_choices": UNIT_CHOICES,
            "section_choices": SECTION_CHOICES,
        }
    )


@router.get("/exam/{exam_id}", response_class=HTMLResponse)
def enter_exam_room(
    exam_id: str,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.STUDENT]))
):
    exam = db.query(Exam).filter(Exam.id == exam_id).first()
    if not exam:
        raise HTTPException(status_code=404, detail="Exam not found.")

    target_key = _resolve_target_grade_key(user)

    if exam.target_grade_level and exam.target_grade_level != "ALL":
        if target_key and exam.target_grade_level != target_key:
            raise HTTPException(status_code=403, detail=f"This exam is restricted to {exam.target_grade_level} students.")

    is_enrolled = db.query(Enrollment).filter(
        Enrollment.student_id == user.id,
        Enrollment.course_id == exam.course_id
    ).first()
    if not is_enrolled:
        if target_key and exam.course.grade_level == target_key:
            db.add(Enrollment(student_id=user.id, course_id=exam.course_id))
            db.commit()
        else:
            raise HTTPException(status_code=403, detail="You are not enrolled in this exam's course.")

    session = db.query(ExamSession).filter(
        ExamSession.exam_id == exam.id,
        ExamSession.student_id == user.id
    ).first()

    now = datetime.utcnow()
    if not session:
        if exam.status != ExamStatusEnum.ACTIVE:
            raise HTTPException(status_code=403, detail="This exam is not open for students.")
        if now < exam.start_window:
            raise HTTPException(status_code=403, detail="This exam has not started yet.")
        if now > exam.end_window:
            raise HTTPException(status_code=403, detail="This exam window has closed.")
        session = ExamSession(
            exam_id=exam.id,
            student_id=user.id,
            started_at=now,
            last_heartbeat=now,
            status=SessionStatusEnum.IN_PROGRESS
        )
        db.add(session)
        db.commit()
        db.refresh(session)
        log_audit(
            db, "EXAM_ATTEMPT_STARTED", user=user, request=request,
            target_type="exam_session", target_id=str(session.id),
            details={"exam_id": str(exam.id), "title": exam.title}
        )

    elif session.status in [SessionStatusEnum.SUBMITTED, SessionStatusEnum.TIMED_OUT]:
        return RedirectResponse(url="/student/dashboard", status_code=status.HTTP_302_FOUND)

    remaining_seconds = seconds_remaining(session, exam, now)

    if remaining_seconds <= 0:
        finalize_session(db, session, SessionStatusEnum.TIMED_OUT, now)
        db.commit()
        log_audit(
            db, "EXAM_SUBMITTED_TIMEOUT", user=user, request=request,
            target_type="exam_session", target_id=str(session.id),
            details={"exam_id": str(exam.id), "reason": "Exam timer expired"}
        )
        return RedirectResponse(url="/student/dashboard", status_code=status.HTTP_302_FOUND)

    questions = list(exam.questions)
    if exam.shuffle_questions:
        random.Random(user.id + exam.id).shuffle(questions)

    existing_answers = db.query(StudentAnswer).filter(StudentAnswer.session_id == session.id).all()
    answers_map = {a.question_id: a for a in existing_answers}

    return templates.TemplateResponse(
        request=request,
        name="student/exam_room.html",
        context={
            "user": user,
            "exam": exam,
            "session": session,
            "questions": questions,
            "answers_map": answers_map,
            "remaining_seconds": remaining_seconds
        }
    )


@router.post("/exam/autosave")
def autosave_student_answer(
    payload: AutosaveRequest,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.STUDENT]))
):
    session = db.query(ExamSession).filter(
        ExamSession.id == payload.session_id,
        ExamSession.student_id == user.id,
        ExamSession.status == SessionStatusEnum.IN_PROGRESS
    ).first()
    if not session:
        return JSONResponse(status_code=403, content={"status": "error", "message": "Invalid or closed session."})

    now = datetime.utcnow()

    if is_past_deadline(session, session.exam, now):
        finalize_session(db, session, SessionStatusEnum.TIMED_OUT, now)
        db.commit()
        return JSONResponse(status_code=403, content={"status": "error", "message": "Time is up. This exam has been closed."})

    question = db.query(Question).filter(
        Question.id == payload.question_id,
        Question.exam_id == session.exam_id
    ).first()
    if not question:
        return JSONResponse(status_code=400, content={"status": "error", "message": "Unknown question."})
    if payload.selected_option_id:
        option = db.query(QuestionOption).filter(
            QuestionOption.id == payload.selected_option_id,
            QuestionOption.question_id == question.id
        ).first()
        if not option:
            return JSONResponse(status_code=400, content={"status": "error", "message": "Unknown answer option."})

    session.last_heartbeat = now

    answer = db.query(StudentAnswer).filter(
        StudentAnswer.session_id == session.id,
        StudentAnswer.question_id == payload.question_id
    ).first()

    if not answer:
        answer = StudentAnswer(
            session_id=session.id,
            question_id=payload.question_id,
            selected_option_id=payload.selected_option_id,
            text_response=payload.text_response,
            updated_at=now
        )
        db.add(answer)
    else:
        answer.selected_option_id = payload.selected_option_id
        answer.text_response = payload.text_response
        answer.updated_at = now

    db.commit()
    return {"status": "success", "saved_at": now.isoformat()}


@router.post("/exam/violation")
async def log_exam_violation(
    request: Request,
    payload: ViolationReportRequest,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.STUDENT]))
):
    session = db.query(ExamSession).filter(
        ExamSession.id == payload.session_id,
        ExamSession.student_id == user.id,
        ExamSession.status == SessionStatusEnum.IN_PROGRESS
    ).first()
    if not session:
        return JSONResponse(status_code=403, content={"status": "error", "message": "Invalid or closed session."})

    now = datetime.utcnow()
    now_str = now.strftime("%H:%M:%S")

    if payload.violation_type == "tab_switch":
        session.tab_switch_count += 1
    elif payload.violation_type == "fullscreen_exit":
        session.fullscreen_exit_count += 1
    else:
        session.tab_switch_count += 1

    total_alerts = (session.tab_switch_count or 0) + (session.fullscreen_exit_count or 0)
    session.last_heartbeat = now

    if total_alerts >= 7:
        session.status = SessionStatusEnum.TIMED_OUT
        session.submitted_at = now
        session.is_flagged = True
        session.total_score = 0.0
        session.is_passed = False
        termination_message = "Examination Disqualified: You have accumulated 7 security infractions (tab switches / window blur / focus loss). Your examination has been automatically locked and disqualified."
        log_entry = f"[{now_str}] DISQUALIFIED: System automatically terminated session due to exceeding security threshold (7 infractions: {session.tab_switch_count} tab switches, {session.fullscreen_exit_count} fullscreen exits)."
        session.violation_log = (session.violation_log + "\n" if session.violation_log else "") + log_entry
        db.commit()
        log_audit(
            db, "EXAM_SUBMITTED_TIMEOUT", user=user, request=request,
            target_type="exam_session", target_id=session.id,
            details={"reason": "Auto-submitted after 7 proctoring faults", "total_violations": total_alerts}
        )

        await ws_manager.broadcast_to_proctors({
            "type": "student_auto_terminated",
            "session_id": session.id,
            "student_name": user.full_name,
            "student_id": user.student_id_number or user.email,
            "total_violations": total_alerts,
            "reason": "7 security infractions exceeded",
            "timestamp": now_str
        })

        return {
            "status": "terminated",
            "is_terminated": True,
            "tab_switch_count": session.tab_switch_count,
            "fullscreen_exit_count": session.fullscreen_exit_count,
            "total_violations": total_alerts,
            "is_flagged": True,
            "message": termination_message
        }
    else:
        if total_alerts >= 3:
            session.is_flagged = True

        log_entry = f"[{now_str}] {payload.violation_type.upper()}: {payload.details or 'Focus lost / window blur'}"
        session.violation_log = (session.violation_log + "\n" if session.violation_log else "") + log_entry
        db.commit()
        log_audit(
            db, "EXAM_VIOLATION_LOGGED", user=user, request=request,
            target_type="exam_session", target_id=session.id,
            details={
                "violation_type": payload.violation_type,
                "total_violations": total_alerts,
                "is_flagged": session.is_flagged,
                "details": payload.details or "Focus lost / window blur",
            }
        )

        await ws_manager.broadcast_to_proctors({
            "type": "violation",
            "session_id": session.id,
            "student_name": user.full_name,
            "student_id": user.student_id_number or user.email,
            "violation_type": payload.violation_type,
            "total_violations": total_alerts,
            "is_flagged": session.is_flagged,
            "is_terminated": False,
            "timestamp": now_str
        })

        return {
            "status": "logged",
            "is_terminated": False,
            "tab_switch_count": session.tab_switch_count,
            "fullscreen_exit_count": session.fullscreen_exit_count,
            "total_violations": total_alerts,
            "is_flagged": session.is_flagged
        }


@router.post("/exam/{exam_id}/submit")
async def submit_exam(
    request: Request,
    exam_id: str,
    session_id: str = Form(...),
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.STUDENT]))
):
    session = db.query(ExamSession).filter(
        ExamSession.id == session_id,
        ExamSession.exam_id == exam_id,
        ExamSession.student_id == user.id
    ).first()
    if not session or session.status != SessionStatusEnum.IN_PROGRESS:
        return RedirectResponse(url="/student/dashboard", status_code=status.HTTP_302_FOUND)

    now = datetime.utcnow()
    final_status = (
        SessionStatusEnum.TIMED_OUT
        if is_past_deadline(session, session.exam, now)
        else SessionStatusEnum.SUBMITTED
    )
    finalize_session(db, session, final_status, now)
    db.commit()
    log_audit(
        db, "EXAM_SUBMITTED", user=user, request=request,
        target_type="exam_session", target_id=str(session.id),
        details={"exam_id": str(exam_id), "status": final_status.value, "score": session.total_score}
    )

    await ws_manager.broadcast_to_proctors({
        "type": "student_submitted",
        "session_id": session.id,
        "student_name": user.full_name,
        "student_id": user.student_id_number or user.email,
        "score": session.total_score,
        "status": session.status.value,
        "timestamp": now.strftime("%H:%M:%S")
    })

    return RedirectResponse(url="/student/dashboard", status_code=status.HTTP_302_FOUND)

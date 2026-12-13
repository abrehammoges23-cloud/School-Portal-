import csv
import io
import re
from datetime import datetime
from typing import List, Optional

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, StreamingResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app.auth import require_current_user
from app.database import get_db
from app.models import (
    Course,
    LiveClassMessage,
    LiveClassParticipant,
    LiveClassSection,
    LiveClassSession,
    LiveSessionStatusEnum,
    RoleEnum,
    User,
)
from app.websocket_manager import ws_manager

router = APIRouter(prefix="/live-class", tags=["Online Live Class"])
templates = Jinja2Templates(directory="app/templates")


def _norm_text(val: Optional[str]) -> str:
    return re.sub(r"\s+", " ", (val or "").strip()).lower()


def _grade_matches(session_grade: Optional[str], student_grade: Optional[str]) -> bool:
    sg = _norm_text(session_grade)
    ug = _norm_text(student_grade)
    if not sg:
        return True
    if not ug:
        return False
    if sg == ug:
        return True

    s_num = re.search(r"\b(6|7|8|9|10|11|12)\b", sg)
    u_num = re.search(r"\b(6|7|8|9|10|11|12)\b", ug)
    if s_num and u_num and s_num.group(1) == u_num.group(1):
        s_has_nat = "natural" in sg
        s_has_soc = "social" in sg
        u_has_nat = "natural" in ug
        u_has_soc = "social" in ug
        if not s_has_nat and not s_has_soc:
            return True
        if s_has_nat and u_has_nat:
            return True
        if s_has_soc and u_has_soc:
            return True
    return False


def _section_matches(session_sections: List[str], student_section: Optional[str]) -> bool:
    if not session_sections:
        return True
    us = _norm_text(student_section)
    if not us:
        return False
    for sec in session_sections:
        ss = _norm_text(sec)
        if ss == us:
            return True
        s_num = re.search(r"\b(\d+)\b", ss)
        u_num = re.search(r"\b(\d+)\b", us)
        if s_num and u_num and s_num.group(1) == u_num.group(1):
            return True
    return False


def compute_attendance_for_session(session: LiveClassSession, db: Session):
    now = session.ended_at or datetime.utcnow()
    started = session.started_at or now
    total_minutes = max(1, int((now - started).total_seconds() // 60))

    section_names = [s.section_name for s in session.sections]
    all_students = (
        db.query(User)
        .filter(User.role == RoleEnum.STUDENT)
        .order_by(User.student_id_number.asc(), User.full_name.asc())
        .all()
    )
    roster_students = [
        st for st in all_students
        if _grade_matches(session.grade_level, st.grade_level)
        and _section_matches(section_names, st.section)
    ]

    roster_ids = {st.id for st in roster_students}
    for p in session.participants:
        if p.student_id not in roster_ids and p.student:
            roster_students.append(p.student)
            roster_ids.add(p.student_id)

    # Only students who actually joined (have a LiveClassParticipant record with joined_at and either active or attended > 0 min)
    p_map = {p.student_id: p for p in session.participants}
    rows = []
    roll_idx = 0
    for st in roster_students:
        p = p_map.get(st.id)
        if not p or p.joined_at is None:
            continue
        # Guard against stale pre-created rows from earlier versions where left_at == joined_at and is_active == False
        if not p.is_active and p.left_at is not None and p.left_at <= p.joined_at and (p.minutes_attended or 0) <= 0:
            continue

        roll_idx += 1
        if p.is_active and session.status != LiveSessionStatusEnum.ENDED:
            end_ref = p.last_seen_at or now
            mins = max(1, int((end_ref - p.joined_at).total_seconds() // 60))
        else:
            end_ref = p.left_at or p.last_seen_at or now
            mins = max(1, int((end_ref - p.joined_at).total_seconds() // 60))

        status_label = "Present" if mins > 0 else "Absent"
        p.minutes_attended = mins
        p.attendance_status = status_label
        rows.append({
            "roll_number": roll_idx,
            "student_id": st.id,
            "student_code": st.student_id_number or "N/A",
            "full_name": st.full_name,
            "grade_level": st.grade_level or session.grade_level,
            "section": st.section or (section_names[0] if section_names else "N/A"),
            "status": status_label,
            "duration_minutes": mins,
            "hand_raised": p.hand_raised,
            "can_speak": p.can_speak,
            "is_active": p.is_active,
            "has_joined": True,
        })

    db.commit()
    return total_minutes, rows


def _teacher_assigned_subjects(user: User, db: Session) -> List[str]:
    subjects = []
    if user.subject:
        for part in str(user.subject).split(","):
            clean = part.strip()
            if clean and clean not in subjects:
                subjects.append(clean)
    courses = db.query(Course).filter(Course.instructor_id == user.id).all()
    for c in courses:
        if c.title and c.title not in subjects:
            subjects.append(c.title)
    if not subjects:
        subjects = ["General Studies"]
    return subjects


@router.get("", response_class=HTMLResponse)
def live_class_portal(
    request: Request,
    session_id: Optional[str] = None,
    view: Optional[str] = None,
    db: Session = Depends(get_db),
    user: User = Depends(require_current_user),
):
    grade_choices = [
        *[f"Grade {g}" for g in range(6, 11)],
        "Grade 11 Natural Science",
        "Grade 11 Social Science",
        "Grade 12 Natural Science",
        "Grade 12 Social Science",
    ]
    section_choices = [f"Section {s}" for s in range(1, 11)]

    if user.role in (RoleEnum.TEACHER, RoleEnum.SUPER_ADMIN, RoleEnum.STANDARD_ADMIN):
        assigned_subjects = _teacher_assigned_subjects(user, db)
        q = db.query(LiveClassSession)
        if user.role == RoleEnum.TEACHER:
            q = q.filter(LiveClassSession.teacher_id == user.id)
        all_sessions = q.order_by(LiveClassSession.started_at.desc()).all()

        active_session = None
        if session_id:
            active_session = next(
                (s for s in all_sessions if s.id == session_id and s.status in (LiveSessionStatusEnum.LIVE, LiveSessionStatusEnum.PAUSED)),
                None,
            )
        if not active_session:
            active_session = next(
                (s for s in all_sessions if s.status in (LiveSessionStatusEnum.LIVE, LiveSessionStatusEnum.PAUSED)),
                None,
            )

        previous_sessions_data = []
        for s in all_sessions:
            if s.status == LiveSessionStatusEnum.ENDED:
                dur_mins, att_rows = compute_attendance_for_session(s, db)
                joined_rows = [r for r in att_rows if r.get("has_joined")]
                secs = [x.section_name for x in s.sections]
                previous_sessions_data.append({
                    "session": s,
                    "sections_label": ", ".join(secs) if secs else "All Sections",
                    "duration_minutes": dur_mins,
                    "student_count": len(joined_rows),
                    "attendance_rows": joined_rows,
                })

        summary_session = None
        summary_duration = 0
        summary_attendance = []
        if session_id:
            ended_match = next(
                (s for s in all_sessions if s.id == session_id and s.status == LiveSessionStatusEnum.ENDED),
                None,
            )
            if ended_match:
                summary_session = ended_match
                summary_duration, all_att = compute_attendance_for_session(ended_match, db)
                summary_attendance = [r for r in all_att if r.get("has_joined")]

        active_duration = 0
        active_attendance = []
        if active_session:
            active_duration, all_active_att = compute_attendance_for_session(active_session, db)
            active_attendance = [r for r in all_active_att if r.get("has_joined")]

        resolved_tab = view or ("summary" if summary_session else "home")

        return templates.TemplateResponse(
            request=request,
            name="live_class_teacher.html",
            context={
                "user": user,
                "active_tab": resolved_tab,
                "grade_choices": grade_choices,
                "section_choices": section_choices,
                "assigned_subjects": assigned_subjects,
                "active_session": active_session,
                "active_duration": active_duration,
                "active_attendance": active_attendance,
                "summary_session": summary_session,
                "summary_duration": summary_duration,
                "summary_attendance": summary_attendance,
                "previous_sessions": previous_sessions_data,
            },
        )

    live_sessions = (
        db.query(LiveClassSession)
        .filter(LiveClassSession.status.in_([LiveSessionStatusEnum.LIVE, LiveSessionStatusEnum.PAUSED]))
        .order_by(LiveClassSession.started_at.desc())
        .all()
    )
    matching_live = []
    for s in live_sessions:
        sec_names = [sec.section_name for sec in s.sections]
        grade_ok = _grade_matches(s.grade_level, user.grade_level)
        sec_ok = _section_matches(sec_names, user.section)
        if grade_ok and sec_ok:
            matching_live.append(s)

    joined_participations = (
        db.query(LiveClassParticipant)
        .filter(LiveClassParticipant.student_id == user.id)
        .order_by(LiveClassParticipant.joined_at.desc())
        .all()
    )
    previous_classes = []
    for p in joined_participations:
        if p.session and p.session.status == LiveSessionStatusEnum.ENDED:
            previous_classes.append({
                "session": p.session,
                "minutes_attended": p.minutes_attended,
                "attendance_status": p.attendance_status,
            })

    current_session = None
    if session_id:
        current_session = next((s for s in matching_live if s.id == session_id), None)
    if not current_session and matching_live:
        current_session = matching_live[0]

    my_participant = None
    teacher_name = "Teacher"
    if current_session:
        if current_session.teacher:
            teacher_name = current_session.teacher.full_name
        my_participant = (
            db.query(LiveClassParticipant)
            .filter(
                LiveClassParticipant.session_id == current_session.id,
                LiveClassParticipant.student_id == user.id,
            )
            .first()
        )

    return templates.TemplateResponse(
        request=request,
        name="live_class_student.html",
        context={
            "user": user,
            "active_tab": view or "home",
            "matching_live": matching_live,
            "current_session": current_session,
            "teacher_name": teacher_name,
            "my_participant": my_participant,
            "previous_classes": previous_classes,
        },
    )


@router.get("/{session_id}/state")
def get_live_class_state(
    session_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_current_user),
):
    session = db.query(LiveClassSession).filter(LiveClassSession.id == session_id).first()
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    _, att_rows = compute_attendance_for_session(session, db)
    return {
        "ok": True,
        "session_id": session.id,
        "topic": session.topic or session.subject,
        "subject": session.subject,
        "grade_level": session.grade_level,
        "status": session.status.value,
        "participants": att_rows,
    }


@router.post("/start", response_class=HTMLResponse)
def start_live_class(
    request: Request,
    grade_level: str = Form(...),
    sections: List[str] = Form([]),
    section: Optional[str] = Form(None),
    subject: str = Form(...),
    topic: str = Form(...),
    description: str = Form(""),
    db: Session = Depends(get_db),
    user: User = Depends(require_current_user),
):
    if user.role not in (RoleEnum.TEACHER, RoleEnum.SUPER_ADMIN, RoleEnum.STANDARD_ADMIN):
        raise HTTPException(status_code=403, detail="Only teachers can start a live class.")

    chosen_sections: List[str] = []
    for raw_sec in (sections or []) + ([section] if section else []):
        cleaned = (raw_sec or "").strip()
        if cleaned and cleaned not in chosen_sections:
            chosen_sections.append(cleaned)
    if not chosen_sections:
        raise HTTPException(status_code=400, detail="Please select at least one section (Section 1 to Section 10).")

    # Mark any previous open live sessions by this teacher as ENDED so students only see the new active class
    older_live = (
        db.query(LiveClassSession)
        .filter(
            LiveClassSession.teacher_id == user.id,
            LiveClassSession.status.in_([LiveSessionStatusEnum.LIVE, LiveSessionStatusEnum.PAUSED]),
        )
        .all()
    )
    now = datetime.utcnow()
    for old_s in older_live:
        old_s.status = LiveSessionStatusEnum.ENDED
        old_s.ended_at = now
        for p in old_s.participants:
            if p.is_active:
                p.is_active = False
                p.left_at = now

    session = LiveClassSession(
        teacher_id=user.id,
        subject=subject.strip(),
        grade_level=grade_level.strip(),
        topic=topic.strip(),
        description=description.strip(),
        status=LiveSessionStatusEnum.LIVE,
        started_at=now,
    )
    db.add(session)
    db.flush()
    for sec_name in chosen_sections:
        db.add(LiveClassSection(session_id=session.id, section_name=sec_name))
    db.commit()
    return RedirectResponse(url=f"/live-class?session_id={session.id}&view=classroom", status_code=303)


@router.post("/{session_id}/join")
async def join_live_class(
    session_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_current_user),
):
    session = db.query(LiveClassSession).filter(LiveClassSession.id == session_id).first()
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")

    now = datetime.utcnow()
    p = (
        db.query(LiveClassParticipant)
        .filter(LiveClassParticipant.session_id == session.id, LiveClassParticipant.student_id == user.id)
        .first()
    )
    if not p:
        p = LiveClassParticipant(
            session_id=session.id,
            student_id=user.id,
            section_name=user.section,
            is_active=True,
            joined_at=now,
            last_seen_at=now,
        )
        db.add(p)
    else:
        p.is_active = True
        p.left_at = None
        if not p.joined_at:
            p.joined_at = now
        p.last_seen_at = now
    db.commit()

    await ws_manager.broadcast_live_room(
        session.id,
        {
            "type": "peer_joined",
            "user_id": user.id,
            "role": user.role.value if hasattr(user.role, "value") else str(user.role),
            "full_name": user.full_name,
        },
    )
    return {"ok": True, "session_id": session.id}


@router.post("/{session_id}/status")
def update_session_status(
    session_id: str,
    action: str = Form(...),
    db: Session = Depends(get_db),
    user: User = Depends(require_current_user),
):
    session = db.query(LiveClassSession).filter(LiveClassSession.id == session_id).first()
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")

    if action == "pause":
        session.status = LiveSessionStatusEnum.PAUSED
    elif action == "resume":
        session.status = LiveSessionStatusEnum.LIVE
    elif action == "end":
        session.status = LiveSessionStatusEnum.ENDED
        session.ended_at = datetime.utcnow()
        for p in session.participants:
            if p.is_active:
                p.is_active = False
                p.left_at = session.ended_at
        compute_attendance_for_session(session, db)

    db.commit()
    return {"ok": True, "status": session.status.value}


@router.post("/{session_id}/raise-hand")
def raise_hand(
    session_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_current_user),
):
    p = (
        db.query(LiveClassParticipant)
        .filter(LiveClassParticipant.session_id == session_id, LiveClassParticipant.student_id == user.id)
        .first()
    )
    if not p:
        p = LiveClassParticipant(
            session_id=session_id,
            student_id=user.id,
            section_name=user.section,
            is_active=True,
            joined_at=datetime.utcnow(),
            last_seen_at=datetime.utcnow(),
            hand_raised=True,
        )
        db.add(p)
    else:
        p.hand_raised = not p.hand_raised
        p.is_active = True
        p.last_seen_at = datetime.utcnow()
    db.commit()
    return {"ok": True, "hand_raised": p.hand_raised}


@router.post("/{session_id}/permission/{student_id}")
def toggle_speak_permission(
    session_id: str,
    student_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_current_user),
):
    p = (
        db.query(LiveClassParticipant)
        .filter(LiveClassParticipant.session_id == session_id, LiveClassParticipant.student_id == student_id)
        .first()
    )
    if not p:
        raise HTTPException(status_code=404, detail="Participant not found")
    p.can_speak = not p.can_speak
    p.mic_enabled = p.can_speak
    if not p.can_speak:
        p.hand_raised = False
    db.commit()
    return {"ok": True, "can_speak": p.can_speak}


@router.post("/{session_id}/chat")
def post_chat_message(
    session_id: str,
    body: str = Form(...),
    db: Session = Depends(get_db),
    user: User = Depends(require_current_user),
):
    msg = LiveClassMessage(
        session_id=session_id,
        sender_id=user.id,
        body=body.strip(),
        is_question=False,
    )
    db.add(msg)
    db.commit()
    return {"ok": True, "id": msg.id}


@router.get("/{session_id}/export")
def export_attendance(
    session_id: str,
    fmt: str = "csv",
    db: Session = Depends(get_db),
    user: User = Depends(require_current_user),
):
    session = db.query(LiveClassSession).filter(LiveClassSession.id == session_id).first()
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")

    _, rows = compute_attendance_for_session(session, db)
    headers = ["Roll No", "Student Full Name", "ID", "Grade Level", "Section", "Attendance", "Duration (Minutes)"]

    if fmt == "csv":
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(headers)
        for r in rows:
            writer.writerow([
                r["roll_number"],
                r["full_name"],
                r["student_code"],
                r["grade_level"],
                r["section"],
                r["status"],
                r["duration_minutes"],
            ])
        return StreamingResponse(
            iter([buf.getvalue()]),
            media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="attendance_{session.id[:8]}.csv"'},
        )

    if fmt == "xlsx":
        try:
            import openpyxl
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = "Attendance"
            ws.append(headers)
            for r in rows:
                ws.append([
                    r["roll_number"],
                    r["full_name"],
                    r["student_code"],
                    r["grade_level"],
                    r["section"],
                    r["status"],
                    r["duration_minutes"],
                ])
            out = io.BytesIO()
            wb.save(out)
            out.seek(0)
            return StreamingResponse(
                out,
                media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                headers={"Content-Disposition": f'attachment; filename="attendance_{session.id[:8]}.xlsx"'},
            )
        except Exception:
            pass

    lines = [
        f"ATTENDANCE REPORT - {session.topic or session.subject}",
        f"Subject: {session.subject} | Grade: {session.grade_level}",
        "-" * 72,
        " | ".join(headers),
    ]
    for r in rows:
        lines.append(
            f"{r['roll_number']} | {r['full_name']} | {r['student_code']} | {r['grade_level']} | {r['section']} | {r['status']} | {r['duration_minutes']} min"
        )
    return StreamingResponse(
        iter(["\n".join(lines)]),
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="attendance_{session.id[:8]}.pdf"'},
    )

import csv
import io
import mimetypes
import os
import urllib.parse
from datetime import datetime
from typing import List, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app.audit import log_audit
from app.auth import require_roles
from app.database import get_db
from app.models import (
    Assignment,
    AssignmentDocument,
    AssignmentSubmission,
    Course,
    Enrollment,
    GradedAssignment,
    RoleEnum,
    User,
)

router = APIRouter(tags=["assignments"])
templates = Jinja2Templates(
    directory=os.path.join(os.path.dirname(os.path.dirname(__file__)), "templates")
)

ALL_GRADE_CHOICES = [
    "6",
    "7",
    "8",
    "9",
    "10",
    "11 Natural Science",
    "11 Social Science",
    "12 Natural Science",
    "12 Social Science",
]
SECTION_CHOICES = ["1", "2", "3", "4", "5", "6", "7", "8", "9", "10"]

ALLOWED_SUBMISSION_EXTS = {
    ".pdf", ".doc", ".docx", ".ppt", ".pptx",
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp",
}
ALLOWED_DOC_EXTS = ALLOWED_SUBMISSION_EXTS | {".txt", ".csv", ".xlsx", ".xls"}


def _canonical_grade_label(val: Optional[str]) -> str:
    """
    Normalizes grade strings into canonical choices while preserving
    Grade 11/12 Natural Science vs Social Science distinctions.
    """
    if not val:
        return ""
    s = " ".join(str(val).strip().split())
    low = s.lower()

    for prefix in ("grade level", "grade"):
        if low.startswith(prefix):
            s = s[len(prefix):].strip(" :-_/")
            low = s.lower()
            break

    # Check stream keywords for grades 11 and 12
    is_nat = any(k in low for k in ("natural", "nat sci", "nat_sci", "ns"))
    is_soc = any(k in low for k in ("social", "soc sci", "soc_sci", "ss"))

    digits = ""
    for ch in s:
        if ch.isdigit():
            digits += ch
        elif digits:
            break

    if digits == "11":
        if is_soc:
            return "11 Social Science"
        if is_nat:
            return "11 Natural Science"
        return "11 Natural Science"

    if digits == "12":
        if is_soc:
            return "12 Social Science"
        if is_nat:
            return "12 Natural Science"
        return "12 Natural Science"

    if digits in {"6", "7", "8", "9", "10"}:
        return digits

    return s


def _normalize_grade(val: Optional[str]) -> str:
    return _canonical_grade_label(val)


def _normalize_section(val: Optional[str]) -> str:
    if not val:
        return ""
    s = str(val).strip()
    low = s.lower()
    if low.startswith("section"):
        s = s[len("section"):].strip(" :-_")
    digits = ""
    for ch in s:
        if ch.isdigit():
            digits += ch
        else:
            break
    return digits if digits else s.strip()


def _extract_tokens_from_field(raw_val: Optional[str]) -> list[str]:
    if not raw_val:
        return []
    parts = []
    for chunk in str(raw_val).replace(";", ",").replace("|", ",").split(","):
        cleaned = chunk.strip()
        if cleaned:
            parts.append(cleaned)
    return parts


def _teacher_registered_grade_choices(db: Session, teacher: User) -> list[str]:
    """
    Returns ONLY the grade levels/streams the teacher is registered or assigned to teach.
    If no registered grade metadata is found on the teacher or their courses, returns []
    so the UI can display a clear message instead of listing unrelated grades.
    """
    found: list[str] = []

    def _add_grade_candidate(raw_g: Optional[str]):
        if not raw_g:
            return
        # Handle comma/semicolon-separated lists on teacher profile fields
        for item in _extract_tokens_from_field(raw_g):
            # If a raw string contains both natural and social science mentions without comma separation
            low_item = item.lower()
            if ("11" in low_item or "12" in low_item) and ("natural" in low_item and "social" in low_item):
                for g_num in ("11", "12"):
                    if g_num in low_item:
                        if "natural" in low_item:
                            c = _canonical_grade_label(f"{g_num} Natural Science")
                            if c in ALL_GRADE_CHOICES and c not in found:
                                found.append(c)
                        if "social" in low_item:
                            c = _canonical_grade_label(f"{g_num} Social Science")
                            if c in ALL_GRADE_CHOICES and c not in found:
                                found.append(c)
                continue

            canon = _canonical_grade_label(item)
            if canon in ALL_GRADE_CHOICES and canon not in found:
                found.append(canon)

    # Check common attributes on User / Teacher profile
    for attr in (
        "grade_level",
        "grade_levels",
        "assigned_grades",
        "grades",
        "teaching_grades",
        "stream",
        "department",
    ):
        val = getattr(teacher, attr, None)
        if isinstance(val, (list, tuple, set)):
            for v in val:
                _add_grade_candidate(str(v))
        else:
            _add_grade_candidate(val)

    # Check courses taught by this teacher
    courses = db.query(Course).filter(Course.instructor_id == teacher.id).all()
    for c in courses:
        for c_attr in ("grade_level", "grade", "stream", "department", "title"):
            c_val = getattr(c, c_attr, None)
            if c_attr == "title" and c_val:
                # Only extract grade if explicitly mentioned in course title like "Grade 11 Natural Science"
                low_t = str(c_val).lower()
                if "grade" in low_t or "11" in low_t or "12" in low_t:
                    _add_grade_candidate(c_val)
            else:
                _add_grade_candidate(c_val)

    # Preserve canonical order from ALL_GRADE_CHOICES
    ordered = [g for g in ALL_GRADE_CHOICES if g in found]
    return ordered


def _teacher_registered_section_choices(db: Session, teacher: User) -> list[str]:
    """
    Returns registered sections for the teacher if present, otherwise default sections 1-10.
    """
    found: list[str] = []

    def _add_sec(raw_s: Optional[str]):
        if not raw_s:
            return
        for tok in _extract_tokens_from_field(raw_s):
            norm = _normalize_section(tok)
            if norm and norm not in found:
                found.append(norm)

    for attr in ("section", "sections", "assigned_sections"):
        val = getattr(teacher, attr, None)
        if isinstance(val, (list, tuple, set)):
            for v in val:
                _add_sec(str(v))
        else:
            _add_sec(val)

    courses = db.query(Course).filter(Course.instructor_id == teacher.id).all()
    for c in courses:
        _add_sec(getattr(c, "section", None))

    if found:
        return sorted(found, key=lambda x: (int(x) if x.isdigit() else 999, x))
    return SECTION_CHOICES


def _guess_mime(filename: str, content_type: Optional[str]) -> str:
    if content_type and content_type != "application/octet-stream":
        return content_type
    guessed, _ = mimetypes.guess_type(filename or "")
    return guessed or "application/octet-stream"


def _ext_allowed(filename: str, allowed: set[str]) -> bool:
    _, ext = os.path.splitext((filename or "").lower())
    return ext in allowed


def _parse_deadline(deadline_str: str) -> datetime:
    raw = (deadline_str or "").strip()
    for fmt in ("%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(raw, fmt)
            if fmt == "%Y-%m-%d":
                dt = dt.replace(hour=23, minute=59, second=0)
            return dt
        except ValueError:
            continue
    return datetime.fromisoformat(raw)


def _student_matches_assignment(student: User, assignment: Assignment, db: Session) -> bool:
    """
    Strictly matches BOTH Grade Level (including 11/12 Natural vs Social Science)
    AND Section (when student has a section) so assignments only appear for the
    selected grade level and section.
    """
    s_grade_raw = getattr(student, "grade_level", None)
    s_stream_raw = getattr(student, "stream", None)
    combined_student_grade = f"{s_grade_raw or ''} {s_stream_raw or ''}".strip()
    s_grade = _canonical_grade_label(combined_student_grade)
    a_grade = _canonical_grade_label(assignment.grade_level)

    if s_grade and a_grade:
        # If assignment specifies Natural/Social Science, student must match that exact stream/grade
        if s_grade != a_grade:
            # Also handle case where student's grade_level is "11" and stream is separately set
            if s_grade in {"11", "12"} and s_stream_raw:
                s_with_stream = _canonical_grade_label(f"{s_grade} {s_stream_raw}")
                if s_with_stream != a_grade:
                    return False
            else:
                return False

    s_sec = _normalize_section(getattr(student, "section", None))
    a_sec = _normalize_section(assignment.section)
    if s_sec and a_sec and s_sec != a_sec:
        return False

    if assignment.subject and assignment.subject.strip().lower() not in {"general subject", "general", ""}:
        a_subj = assignment.subject.strip().lower()
        student_courses = (
            db.query(Course)
            .join(Enrollment, Enrollment.course_id == Course.id)
            .filter(Enrollment.student_id == student.id)
            .all()
        )
        enrolled_titles = {(c.title or "").strip().lower() for c in student_courses}
        enrolled_codes = {(c.code or "").strip().lower() for c in student_courses}
        user_subj = (getattr(student, "subject", None) or "").strip().lower()
        if enrolled_titles or enrolled_codes or user_subj:
            matched = (
                (a_subj in enrolled_titles)
                or (a_subj in enrolled_codes)
                or (a_subj == user_subj)
                or any(a_subj in t or t in a_subj for t in enrolled_titles if t)
            )
            if not matched:
                return False

    return True


def _teacher_default_subject(db: Session, teacher: User) -> str:
    if getattr(teacher, "subject", None) and teacher.subject.strip():
        return teacher.subject.strip().split(",")[0].strip()
    c = db.query(Course).filter(Course.instructor_id == teacher.id).first()
    if c and c.title:
        return c.title.strip()
    return "General Subject"


@router.get("/teacher/assignments", response_class=HTMLResponse)
def teacher_assignments_home(
    request: Request,
    msg: Optional[str] = None,
    error: Optional[str] = None,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.TEACHER])),
):
    all_mine = (
        db.query(Assignment)
        .filter(Assignment.teacher_id == user.id)
        .order_by(Assignment.created_at.desc())
        .all()
    )
    published = [a for a in all_mine if a.status == "PUBLISHED"]
    drafts = [a for a in all_mine if a.status == "DRAFT"]
    total_submissions = sum(len(a.submissions) for a in published)
    total_graded = sum(len(a.graded_records) for a in published)

    return templates.TemplateResponse(
        request=request,
        name="teacher/assignments_home.html",
        context={
            "user": user,
            "published_count": len(published),
            "drafts_count": len(drafts),
            "submissions_count": total_submissions,
            "graded_count": total_graded,
            "msg": msg,
            "error": error,
        },
    )


@router.get("/teacher/assignments/create", response_class=HTMLResponse)
def teacher_create_assignment_page(
    request: Request,
    error: Optional[str] = None,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.TEACHER])),
):
    courses = db.query(Course).filter(Course.instructor_id == user.id).all()
    subjects = sorted({c.title.strip() for c in courses if c.title and c.title.strip()})
    if getattr(user, "subject", None):
        for s in user.subject.split(","):
            if s.strip() and s.strip() not in subjects:
                subjects.append(s.strip())
    if not subjects:
        subjects = ["Mathematics", "Physics", "Chemistry", "Biology", "English", "History", "Geography", "Information Technology"]

    grade_choices = _teacher_registered_grade_choices(db, user)
    section_choices = _teacher_registered_section_choices(db, user)

    return templates.TemplateResponse(
        request=request,
        name="teacher/assignment_create.html",
        context={
            "user": user,
            "grade_choices": grade_choices,
            "section_choices": section_choices,
            "subjects": subjects,
            "error": error,
        },
    )


@router.post("/teacher/assignments/create")
def teacher_create_assignment_submit(
    request: Request,
    title: str = Form(...),
    grade_level: str = Form(...),
    section: str = Form(...),
    total_points: float = Form(...),
    deadline: str = Form(...),
    subject: Optional[str] = Form(None),
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.TEACHER])),
):
    allowed_grades = _teacher_registered_grade_choices(db, user)
    clean_title = (title or "").strip()
    clean_grade = _canonical_grade_label(grade_level)
    clean_section = _normalize_section(section)

    if not clean_title:
        err = urllib.parse.quote("Assignment title is required.")
        return RedirectResponse(url=f"/teacher/assignments/create?error={err}", status_code=status.HTTP_302_FOUND)

    if not allowed_grades:
        err = urllib.parse.quote("No registered grade levels found for your teacher profile. Contact your administrator.")
        return RedirectResponse(url=f"/teacher/assignments/create?error={err}", status_code=status.HTTP_302_FOUND)

    if clean_grade not in allowed_grades:
        err = urllib.parse.quote("You can only create assignments for a grade level you are registered to teach.")
        return RedirectResponse(url=f"/teacher/assignments/create?error={err}", status_code=status.HTTP_302_FOUND)

    if not clean_section:
        err = urllib.parse.quote("Please select a valid section.")
        return RedirectResponse(url=f"/teacher/assignments/create?error={err}", status_code=status.HTTP_302_FOUND)

    if total_points <= 0:
        err = urllib.parse.quote("Total point (mark) must be greater than 0.")
        return RedirectResponse(url=f"/teacher/assignments/create?error={err}", status_code=status.HTTP_302_FOUND)

    try:
        dt_deadline = _parse_deadline(deadline)
    except Exception:
        err = urllib.parse.quote("Please choose a valid assignment deadline date.")
        return RedirectResponse(url=f"/teacher/assignments/create?error={err}", status_code=status.HTTP_302_FOUND)

    subj_val = (subject or "").strip() or _teacher_default_subject(db, user)
    now = datetime.utcnow()
    assignment = Assignment(
        title=clean_title,
        subject=subj_val,
        grade_level=clean_grade,
        section=clean_section,
        total_points=float(total_points),
        deadline=dt_deadline,
        questions_text="",
        status="DRAFT",
        teacher_id=user.id,
        teacher_name=user.full_name or user.email,
        given_at=now,
        created_at=now,
        updated_at=now,
    )
    db.add(assignment)
    db.commit()
    db.refresh(assignment)

    log_audit(
        db,
        "ASSIGNMENT_CREATED",
        user=user,
        request=request,
        target_type="assignment",
        target_id=str(assignment.id),
        details={"title": assignment.title, "grade": clean_grade, "section": clean_section, "points": assignment.total_points},
    )

    return RedirectResponse(
        url=f"/teacher/assignments/{assignment.id}/questions",
        status_code=status.HTTP_302_FOUND,
    )


@router.get("/teacher/assignments/{assignment_id}/questions", response_class=HTMLResponse)
def teacher_assignment_questions_page(
    assignment_id: str,
    request: Request,
    saved: Optional[str] = None,
    error: Optional[str] = None,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.TEACHER])),
):
    assignment = db.query(Assignment).filter(Assignment.id == assignment_id, Assignment.teacher_id == user.id).first()
    if not assignment:
        raise HTTPException(status_code=404, detail="Assignment not found.")

    return templates.TemplateResponse(
        request=request,
        name="teacher/assignment_questions.html",
        context={
            "user": user,
            "assignment": assignment,
            "saved": saved,
            "error": error,
        },
    )


@router.post("/teacher/assignments/{assignment_id}/questions")
async def teacher_assignment_questions_save(
    assignment_id: str,
    request: Request,
    questions_text: str = Form(""),
    action: str = Form("give"),
    files: List[UploadFile] = File(default=[]),
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.TEACHER])),
):
    assignment = db.query(Assignment).filter(Assignment.id == assignment_id, Assignment.teacher_id == user.id).first()
    if not assignment:
        raise HTTPException(status_code=404, detail="Assignment not found.")

    clean_q = (questions_text or "").strip()
    if not clean_q and not any(f and f.filename for f in (files or [])):
        err = urllib.parse.quote("Please write assignment questions or upload a document before continuing.")
        return RedirectResponse(
            url=f"/teacher/assignments/{assignment.id}/questions?error={err}",
            status_code=status.HTTP_302_FOUND,
        )

    for up in files or []:
        if up and up.filename:
            if not _ext_allowed(up.filename, ALLOWED_DOC_EXTS):
                err = urllib.parse.quote(f"Unsupported document format: {up.filename}")
                return RedirectResponse(
                    url=f"/teacher/assignments/{assignment.id}/questions?error={err}",
                    status_code=status.HTTP_302_FOUND,
                )
            raw_bytes = await up.read()
            doc = AssignmentDocument(
                assignment_id=assignment.id,
                original_filename=up.filename,
                mime_type=_guess_mime(up.filename, up.content_type),
                file_size_bytes=len(raw_bytes),
                file_data=raw_bytes,
            )
            db.add(doc)

    now = datetime.utcnow()
    assignment.questions_text = clean_q
    assignment.updated_at = now
    if action == "draft":
        assignment.status = "DRAFT"
        db.commit()
        log_audit(
            db,
            "ASSIGNMENT_SAVED_DRAFT",
            user=user,
            request=request,
            target_type="assignment",
            target_id=str(assignment.id),
            details={"title": assignment.title},
        )
        msg = urllib.parse.quote(f"Saved '{assignment.title}' to Assignment Drafts.")
        return RedirectResponse(
            url=f"/teacher/assignments/drafts?msg={msg}",
            status_code=status.HTTP_302_FOUND,
        )

    assignment.status = "PUBLISHED"
    assignment.given_at = now
    db.commit()
    log_audit(
        db,
        "ASSIGNMENT_GIVEN",
        user=user,
        request=request,
        target_type="assignment",
        target_id=str(assignment.id),
        details={"title": assignment.title, "grade": assignment.grade_level, "section": assignment.section},
    )
    msg = urllib.parse.quote(
        f"Assignment '{assignment.title}' has been given to {assignment.grade_level}, Section {assignment.section}."
    )
    return RedirectResponse(
        url=f"/teacher/assignments?msg={msg}",
        status_code=status.HTTP_302_FOUND,
    )


@router.get("/teacher/assignments/drafts", response_class=HTMLResponse)
def teacher_assignment_drafts_page(
    request: Request,
    msg: Optional[str] = None,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.TEACHER])),
):
    drafts = (
        db.query(Assignment)
        .filter(Assignment.teacher_id == user.id, Assignment.status == "DRAFT")
        .order_by(Assignment.updated_at.desc())
        .all()
    )
    return templates.TemplateResponse(
        request=request,
        name="teacher/assignment_drafts.html",
        context={
            "user": user,
            "drafts": drafts,
            "msg": msg,
        },
    )


@router.post("/teacher/assignments/{assignment_id}/delete")
def teacher_delete_assignment(
    assignment_id: str,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.TEACHER])),
):
    assignment = db.query(Assignment).filter(Assignment.id == assignment_id, Assignment.teacher_id == user.id).first()
    if assignment:
        title = assignment.title
        db.delete(assignment)
        db.commit()
        log_audit(
            db,
            "ASSIGNMENT_DELETED",
            user=user,
            request=request,
            target_type="assignment",
            target_id=assignment_id,
            details={"title": title},
        )
    msg = urllib.parse.quote("Assignment removed.")
    return RedirectResponse(url=f"/teacher/assignments/drafts?msg={msg}", status_code=status.HTTP_302_FOUND)


@router.get("/teacher/assignments/grade", response_class=HTMLResponse)
def teacher_grade_assignments_page(
    request: Request,
    selected_submission_id: Optional[str] = None,
    msg: Optional[str] = None,
    error: Optional[str] = None,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.TEACHER])),
):
    assignments = (
        db.query(Assignment)
        .filter(Assignment.teacher_id == user.id, Assignment.status == "PUBLISHED")
        .order_by(Assignment.given_at.desc())
        .all()
    )

    grouped_items = []
    selected_submission = None
    selected_assignment = None
    selected_graded = None

    for a in assignments:
        subs = (
            db.query(AssignmentSubmission)
            .filter(AssignmentSubmission.assignment_id == a.id)
            .order_by(AssignmentSubmission.submitted_at.desc())
            .all()
        )
        if not subs:
            continue
        sub_rows = []
        for s in subs:
            graded_obj = db.query(GradedAssignment).filter(GradedAssignment.submission_id == s.id).first()
            sub_rows.append({
                "submission": s,
                "graded": graded_obj,
                "is_selected": bool(selected_submission_id and str(s.id) == str(selected_submission_id)),
            })
            if selected_submission_id and str(s.id) == str(selected_submission_id):
                selected_submission = s
                selected_assignment = a
                selected_graded = graded_obj
        grouped_items.append({
            "assignment": a,
            "submissions": sub_rows,
            "expanded": any(r["is_selected"] for r in sub_rows),
        })

    return templates.TemplateResponse(
        request=request,
        name="teacher/assignment_grade.html",
        context={
            "user": user,
            "grouped_items": grouped_items,
            "selected_submission": selected_submission,
            "selected_assignment": selected_assignment,
            "selected_graded": selected_graded,
            "msg": msg,
            "error": error,
        },
    )


@router.post("/teacher/assignments/submissions/{submission_id}/grade")
def teacher_submit_grade(
    submission_id: str,
    request: Request,
    awarded_points: float = Form(...),
    feedback_description: str = Form(""),
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.TEACHER])),
):
    submission = db.query(AssignmentSubmission).filter(AssignmentSubmission.id == submission_id).first()
    if not submission:
        raise HTTPException(status_code=404, detail="Submitted assignment not found.")

    assignment = db.query(Assignment).filter(Assignment.id == submission.assignment_id, Assignment.teacher_id == user.id).first()
    if not assignment:
        raise HTTPException(status_code=403, detail="Not authorized to grade this assignment.")

    if awarded_points < 0 or awarded_points > float(assignment.total_points):
        err = urllib.parse.quote(f"Grade must be between 0 and {assignment.total_points}.")
        return RedirectResponse(
            url=f"/teacher/assignments/grade?selected_submission_id={submission.id}&error={err}",
            status_code=status.HTTP_302_FOUND,
        )

    now = datetime.utcnow()
    graded = db.query(GradedAssignment).filter(GradedAssignment.submission_id == submission.id).first()
    if not graded:
        graded = GradedAssignment(
            assignment_id=assignment.id,
            submission_id=submission.id,
            student_id=submission.student_id,
            student_name=submission.student_name,
            student_id_number=submission.student_id_number,
            grade_level=submission.grade_level,
            section=submission.section,
            submitted_at=submission.submitted_at,
        )
        db.add(graded)

    graded.awarded_points = float(awarded_points)
    graded.feedback_description = (feedback_description or "").strip()
    graded.graded_by_teacher_id = user.id
    graded.graded_by_teacher_name = user.full_name or user.email
    graded.awarded_at = now
    submission.status = "GRADED"
    db.commit()

    log_audit(
        db,
        "ASSIGNMENT_GRADED",
        user=user,
        request=request,
        target_type="graded_assignment",
        target_id=str(graded.id),
        details={
            "assignment": assignment.title,
            "student": submission.student_name,
            "awarded_points": graded.awarded_points,
            "total_points": assignment.total_points,
        },
    )

    msg = urllib.parse.quote(
        f"Awarded {graded.awarded_points}/{assignment.total_points} to {submission.student_name}. Result sent to student result page."
    )
    return RedirectResponse(
        url=f"/teacher/assignments/grade?selected_submission_id={submission.id}&msg={msg}",
        status_code=status.HTTP_302_FOUND,
    )


@router.get("/teacher/assignments/previous", response_class=HTMLResponse)
def teacher_previous_assignments_page(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.TEACHER])),
):
    assignments = (
        db.query(Assignment)
        .filter(Assignment.teacher_id == user.id, Assignment.status == "PUBLISHED")
        .order_by(Assignment.given_at.desc())
        .all()
    )

    records = []
    for a in assignments:
        subs = db.query(AssignmentSubmission).filter(AssignmentSubmission.assignment_id == a.id).all()
        graded_list = db.query(GradedAssignment).filter(GradedAssignment.assignment_id == a.id).all()
        points = [float(g.awarded_points) for g in graded_list]
        avg_pt = round(sum(points) / len(points), 2) if points else 0.0
        high_pt = max(points) if points else 0.0
        low_pt = min(points) if points else 0.0
        records.append({
            "assignment": a,
            "submitted_count": len(subs),
            "graded_count": len(graded_list),
            "avg_point": avg_pt,
            "highest_point": high_pt,
            "lowest_point": low_pt,
        })

    return templates.TemplateResponse(
        request=request,
        name="teacher/assignments_previous.html",
        context={
            "user": user,
            "records": records,
        },
    )


@router.get("/teacher/assignments/{assignment_id}/mark-list", response_class=HTMLResponse)
def teacher_assignment_mark_list_page(
    assignment_id: str,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.TEACHER])),
):
    assignment = db.query(Assignment).filter(Assignment.id == assignment_id, Assignment.teacher_id == user.id).first()
    if not assignment:
        raise HTTPException(status_code=404, detail="Assignment not found.")

    graded_rows = (
        db.query(GradedAssignment)
        .filter(GradedAssignment.assignment_id == assignment.id)
        .order_by(GradedAssignment.student_name.asc())
        .all()
    )
    graded_sub_ids = {g.submission_id for g in graded_rows}
    ungraded_subs = (
        db.query(AssignmentSubmission)
        .filter(
            AssignmentSubmission.assignment_id == assignment.id,
            ~AssignmentSubmission.id.in_(graded_sub_ids) if graded_sub_ids else True,
        )
        .order_by(AssignmentSubmission.student_name.asc())
        .all()
    )

    table_rows = []
    for g in graded_rows:
        table_rows.append({
            "student_name": g.student_name,
            "student_id": g.student_id_number or "-",
            "grade_level": g.grade_level,
            "section": g.section,
            "mark": g.awarded_points,
        })
    for s in ungraded_subs:
        table_rows.append({
            "student_name": s.student_name,
            "student_id": s.student_id_number or "-",
            "grade_level": s.grade_level,
            "section": s.section,
            "mark": None,
        })

    return templates.TemplateResponse(
        request=request,
        name="teacher/assignment_mark_list.html",
        context={
            "user": user,
            "assignment": assignment,
            "table_rows": table_rows,
        },
    )


@router.get("/teacher/assignments/{assignment_id}/mark-list/export")
def teacher_export_mark_list(
    assignment_id: str,
    fmt: str = "csv",
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.TEACHER])),
):
    assignment = db.query(Assignment).filter(Assignment.id == assignment_id, Assignment.teacher_id == user.id).first()
    if not assignment:
        raise HTTPException(status_code=404, detail="Assignment not found.")

    graded_rows = (
        db.query(GradedAssignment)
        .filter(GradedAssignment.assignment_id == assignment.id)
        .order_by(GradedAssignment.student_name.asc())
        .all()
    )

    headers = ["Student Name", "Student ID", "Grade Level", "Section", f"Mark (Out of {assignment.total_points})"]
    rows = [
        [
            g.student_name,
            g.student_id_number or "",
            g.grade_level,
            g.section,
            str(g.awarded_points),
        ]
        for g in graded_rows
    ]

    kind = (fmt or "csv").strip().lower()
    safe_slug = "".join(c if c.isalnum() else "_" for c in (assignment.title or "assignment")).strip("_") or "assignment"

    if kind in {"excel", "xlsx"}:
        try:
            import openpyxl

            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = "Mark List"
            ws.append(headers)
            for r in rows:
                ws.append([r[0], r[1], r[2], r[3], float(r[4]) if r[4] else 0.0])
            buf = io.BytesIO()
            wb.save(buf)
            return Response(
                content=buf.getvalue(),
                media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                headers={"Content-Disposition": f'attachment; filename="{safe_slug}_mark_list.xlsx"'},
            )
        except Exception:
            kind = "csv"

    if kind == "pdf":
        try:
            from reportlab.lib import colors
            from reportlab.lib.pagesizes import letter
            from reportlab.platypus import Paragraph, SimpleDocTemplate, Table, TableStyle
            from reportlab.lib.styles import getSampleStyleSheet

            buf = io.BytesIO()
            doc = SimpleDocTemplate(buf, pagesize=letter)
            styles = getSampleStyleSheet()
            elems = [Paragraph(f"{assignment.title} - Mark List", styles["Heading1"])]
            tbl = Table([headers] + rows, repeatRows=1)
            tbl.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#22543A")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
            ]))
            elems.append(tbl)
            doc.build(elems)
            return Response(
                content=buf.getvalue(),
                media_type="application/pdf",
                headers={"Content-Disposition": f'attachment; filename="{safe_slug}_mark_list.pdf"'},
            )
        except Exception:
            kind = "csv"

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(headers)
    for r in rows:
        writer.writerow(r)
    return Response(
        content=buf.getvalue().encode("utf-8-sig"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{safe_slug}_mark_list.csv"'},
    )


@router.get("/assignments/documents/{doc_id}/view", response_class=HTMLResponse)
def view_assignment_document_portal(
    doc_id: str,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.TEACHER, RoleEnum.STUDENT, RoleEnum.STANDARD_ADMIN, RoleEnum.SUPER_ADMIN])),
):
    doc = db.query(AssignmentDocument).filter(AssignmentDocument.id == doc_id).first()
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found.")
    assignment = db.query(Assignment).filter(Assignment.id == doc.assignment_id).first()
    back_url = "/student/assignments" if user.role == RoleEnum.STUDENT else f"/teacher/assignments/{doc.assignment_id}/questions"
    return templates.TemplateResponse(
        request=request,
        name="portal_file_viewer.html",
        context={
            "user": user,
            "title": doc.original_filename,
            "subtitle": f"Assignment: {assignment.title if assignment else ''}",
            "mime_type": doc.mime_type,
            "raw_url": f"/assignments/documents/{doc.id}/raw",
            "download_url": f"/assignments/documents/{doc.id}/raw?download=1",
            "back_url": back_url,
        },
    )


@router.get("/assignments/documents/{doc_id}/raw")
def raw_assignment_document(
    doc_id: str,
    download: int = 0,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.TEACHER, RoleEnum.STUDENT, RoleEnum.STANDARD_ADMIN, RoleEnum.SUPER_ADMIN])),
):
    doc = db.query(AssignmentDocument).filter(AssignmentDocument.id == doc_id).first()
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found.")
    disp = "attachment" if download else "inline"
    return Response(
        content=doc.file_data,
        media_type=doc.mime_type or "application/octet-stream",
        headers={"Content-Disposition": f'{disp}; filename="{doc.original_filename}"'},
    )


@router.get("/assignments/submissions/{submission_id}/view", response_class=HTMLResponse)
def view_submitted_assignment_portal(
    submission_id: str,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.TEACHER, RoleEnum.STUDENT, RoleEnum.STANDARD_ADMIN, RoleEnum.SUPER_ADMIN])),
):
    sub = db.query(AssignmentSubmission).filter(AssignmentSubmission.id == submission_id).first()
    if not sub:
        raise HTTPException(status_code=404, detail="Submitted file not found.")
    assignment = db.query(Assignment).filter(Assignment.id == sub.assignment_id).first()
    back_url = "/student/assignments/results" if user.role == RoleEnum.STUDENT else f"/teacher/assignments/grade?selected_submission_id={sub.id}"
    return templates.TemplateResponse(
        request=request,
        name="portal_file_viewer.html",
        context={
            "user": user,
            "title": sub.original_filename,
            "subtitle": f"Student: {sub.student_name} ({sub.student_id_number or ''}) - {assignment.title if assignment else ''}",
            "mime_type": sub.mime_type,
            "raw_url": f"/assignments/submissions/{sub.id}/raw",
            "download_url": f"/assignments/submissions/{sub.id}/raw?download=1",
            "back_url": back_url,
        },
    )


@router.get("/assignments/submissions/{submission_id}/raw")
def raw_submitted_assignment(
    submission_id: str,
    download: int = 0,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.TEACHER, RoleEnum.STUDENT, RoleEnum.STANDARD_ADMIN, RoleEnum.SUPER_ADMIN])),
):
    sub = db.query(AssignmentSubmission).filter(AssignmentSubmission.id == submission_id).first()
    if not sub:
        raise HTTPException(status_code=404, detail="Submitted file not found.")
    disp = "attachment" if download else "inline"
    return Response(
        content=sub.file_data,
        media_type=sub.mime_type or "application/octet-stream",
        headers={"Content-Disposition": f'{disp}; filename="{sub.original_filename}"'},
    )


@router.get("/student/assignments", response_class=HTMLResponse)
def student_assignments_page(
    request: Request,
    open_id: Optional[str] = None,
    msg: Optional[str] = None,
    error: Optional[str] = None,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.STUDENT])),
):
    published = (
        db.query(Assignment)
        .filter(Assignment.status == "PUBLISHED")
        .order_by(Assignment.deadline.asc())
        .all()
    )
    my_sub_ids = {
        s.assignment_id
        for s in db.query(AssignmentSubmission).filter(AssignmentSubmission.student_id == user.id).all()
    }
    available = [
        a for a in published
        if (a.id not in my_sub_ids) and _student_matches_assignment(user, a, db)
    ]

    return templates.TemplateResponse(
        request=request,
        name="student/assignments_list.html",
        context={
            "user": user,
            "assignments": available,
            "open_id": open_id,
            "msg": msg,
            "error": error,
        },
    )


@router.post("/student/assignments/{assignment_id}/submit")
async def student_submit_assignment(
    assignment_id: str,
    request: Request,
    submission_file: UploadFile = File(...),
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.STUDENT])),
):
    assignment = db.query(Assignment).filter(Assignment.id == assignment_id, Assignment.status == "PUBLISHED").first()
    if not assignment:
        raise HTTPException(status_code=404, detail="Assignment not found.")

    if not _student_matches_assignment(user, assignment, db):
        raise HTTPException(status_code=403, detail="This assignment is restricted to another grade level or section.")

    if not submission_file or not submission_file.filename:
        err = urllib.parse.quote("Please upload your completed assignment file (PDF, Word, PPT, or image graph) first.")
        return RedirectResponse(
            url=f"/student/assignments?open_id={assignment.id}&error={err}",
            status_code=status.HTTP_302_FOUND,
        )

    if not _ext_allowed(submission_file.filename, ALLOWED_SUBMISSION_EXTS):
        err = urllib.parse.quote("Allowed formats: PDF, Word (.doc/.docx), PPT (.ppt/.pptx), or image graphs (.png/.jpg/.jpeg/.webp).")
        return RedirectResponse(
            url=f"/student/assignments?open_id={assignment.id}&error={err}",
            status_code=status.HTTP_302_FOUND,
        )

    existing = (
        db.query(AssignmentSubmission)
        .filter(AssignmentSubmission.assignment_id == assignment.id, AssignmentSubmission.student_id == user.id)
        .first()
    )
    if existing:
        err = urllib.parse.quote("You have already submitted this assignment.")
        return RedirectResponse(url=f"/student/assignments/results?msg={err}", status_code=status.HTTP_302_FOUND)

    raw_bytes = await submission_file.read()
    if not raw_bytes:
        err = urllib.parse.quote("Uploaded file is empty.")
        return RedirectResponse(
            url=f"/student/assignments?open_id={assignment.id}&error={err}",
            status_code=status.HTTP_302_FOUND,
        )

    sub = AssignmentSubmission(
        assignment_id=assignment.id,
        student_id=user.id,
        student_name=user.full_name or user.email,
        student_id_number=getattr(user, "student_id_number", None),
        grade_level=_canonical_grade_label(getattr(user, "grade_level", None)) or assignment.grade_level,
        section=_normalize_section(getattr(user, "section", None)) or assignment.section,
        original_filename=submission_file.filename,
        mime_type=_guess_mime(submission_file.filename, submission_file.content_type),
        file_size_bytes=len(raw_bytes),
        file_data=raw_bytes,
        status="SUBMITTED",
    )
    db.add(sub)
    db.commit()

    log_audit(
        db,
        "ASSIGNMENT_SUBMITTED",
        user=user,
        request=request,
        target_type="assignment_submission",
        target_id=str(sub.id),
        details={"assignment": assignment.title, "teacher": assignment.teacher_name},
    )

    msg = urllib.parse.quote(f"Submitted '{assignment.title}' to {assignment.teacher_name}.")
    return RedirectResponse(url=f"/student/assignments/results?msg={msg}", status_code=status.HTTP_302_FOUND)


@router.get("/student/assignments/results", response_class=HTMLResponse)
def student_assignment_results_page(
    request: Request,
    msg: Optional[str] = None,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.STUDENT])),
):
    subs = (
        db.query(AssignmentSubmission)
        .filter(AssignmentSubmission.student_id == user.id)
        .order_by(AssignmentSubmission.submitted_at.desc())
        .all()
    )
    items = []
    for s in subs:
        assignment = db.query(Assignment).filter(Assignment.id == s.assignment_id).first()
        graded = db.query(GradedAssignment).filter(GradedAssignment.submission_id == s.id).first()
        items.append({
            "submission": s,
            "assignment": assignment,
            "graded": graded,
        })

    return templates.TemplateResponse(
        request=request,
        name="student/assignment_results.html",
        context={
            "user": user,
            "items": items,
            "msg": msg,
        },
    )


@router.get("/student/assignments/previous", response_class=HTMLResponse)
def student_previous_assignments_page(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.STUDENT])),
):
    graded_list = (
        db.query(GradedAssignment)
        .filter(GradedAssignment.student_id == user.id)
        .order_by(GradedAssignment.awarded_at.desc())
        .all()
    )
    records = []
    for g in graded_list:
        assignment = db.query(Assignment).filter(Assignment.id == g.assignment_id).first()
        records.append({
            "graded": g,
            "assignment": assignment,
        })

    return templates.TemplateResponse(
        request=request,
        name="student/assignments_previous.html",
        context={
            "user": user,
            "records": records,
        },
    )

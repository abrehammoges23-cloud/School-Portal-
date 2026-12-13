import io
import csv
import json
import os
import re
from datetime import datetime
from typing import Optional, List
from fastapi import APIRouter, Request, Depends, HTTPException, status
from fastapi.responses import HTMLResponse, RedirectResponse, StreamingResponse, JSONResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session
from sqlalchemy import or_, and_

from app.database import get_db
from app.models import (
    User, TeacherAccount, AdminAccount, Course, RoleEnum,
    LessonPlan, LessonPlanWindow
)
from app.auth import get_current_user, require_roles
from app.audit import log_audit

router = APIRouter(tags=["lesson_plans"])
templates = Jinja2Templates(directory=os.path.join(os.path.dirname(os.path.dirname(__file__)), "templates"))

# Optional PDF / Excel libraries with graceful fallback
try:
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
    _HAS_OPENPYXL = True
except Exception:
    _HAS_OPENPYXL = False

try:
    from reportlab.lib.pagesizes import letter
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib import colors
    _HAS_REPORTLAB = True
except Exception:
    _HAS_REPORTLAB = False


SEMESTER_OPTIONS = [
    "Semester One",
    "Semester Two",
    "Semester Three",
]

ALL_GRADES_DEFAULT = [
    "Grade 6",
    "Grade 7",
    "Grade 8",
    "Grade 9",
    "Grade 10",
    "Grade 11 - Natural Science",
    "Grade 11 - Social Science",
    "Grade 12 - Natural Science",
    "Grade 12 - Social Science",
]

ALL_SECTIONS_DEFAULT = [f"Section {i}" for i in range(1, 11)]


def _now_local() -> datetime:
    """Use local server time to match browser <input type='datetime-local'> values."""
    return datetime.now()


def _role_str(user) -> str:
    r = getattr(user, "role", "")
    return str(getattr(r, "value", r) or "").strip().upper()


def _split_csv_list(raw: Optional[str]) -> List[str]:
    if not raw:
        return []
    items = []
    for part in str(raw).split(","):
        clean = part.strip()
        if clean and clean not in items:
            items.append(clean)
    return items


def _normalize_grade_label(raw_grade: str) -> List[str]:
    """
    Normalize teacher-registered grade values (e.g., 'Grade 11', 'Grade 11 (Social Science)',
    'Grade 11 - Natural Science', '11') into canonical grade/stream choices.
    """
    g = (raw_grade or "").strip()
    if not g:
        return []
    gl = g.lower()

    # Check Grade 11 / 12 with or without stream
    for num in ("11", "12"):
        if re.search(rf"\b{num}\b", gl):
            has_nat = "natural" in gl
            has_soc = "social" in gl
            if has_nat and not has_soc:
                return [f"Grade {num} - Natural Science"]
            if has_soc and not has_nat:
                return [f"Grade {num} - Social Science"]
            # If teacher is registered to Grade 11/12 generally, offer both streams
            return [f"Grade {num} - Natural Science", f"Grade {num} - Social Science"]

    for num in ("6", "7", "8", "9", "10"):
        if re.search(rf"\b{num}\b", gl):
            return [f"Grade {num}"]

    return [g]


def _normalize_section_label(raw_sec: str) -> str:
    s = (raw_sec or "").strip()
    if not s:
        return ""
    if s.isdigit():
        return f"Section {s}"
    m = re.match(r"^sec(?:tion)?\s*(\d+)$", s, flags=re.IGNORECASE)
    if m:
        return f"Section {m.group(1)}"
    return s


def _get_teacher_scope(db: Session, user: User):
    """Return registered grades (6-12 with streams), sections (1-10), and subjects for the logged-in teacher."""
    t_acc = db.query(TeacherAccount).filter(TeacherAccount.id == user.id).first()
    if not t_acc and user.faculty_id:
        t_acc = db.query(TeacherAccount).filter(TeacherAccount.faculty_id == user.faculty_id).first()

    raw_grades = (t_acc.grade_level if t_acc and t_acc.grade_level else user.grade_level) or ""
    raw_sections = (t_acc.section if t_acc and t_acc.section else user.section) or ""
    raw_subjects = (
        (t_acc.subjects if t_acc and t_acc.subjects else None)
        or (t_acc.subject if t_acc and t_acc.subject else None)
        or user.subject
        or ""
    )

    grades: List[str] = []
    for item in _split_csv_list(raw_grades):
        for norm in _normalize_grade_label(item):
            if norm not in grades:
                grades.append(norm)

    sections: List[str] = []
    for item in _split_csv_list(raw_sections):
        norm_s = _normalize_section_label(item)
        if norm_s and norm_s not in sections:
            sections.append(norm_s)

    subjects = _split_csv_list(raw_subjects)

    # Also merge from taught_courses if assigned
    courses = db.query(Course).filter(Course.instructor_id == user.id).all()
    for c in courses:
        if c.grade_level:
            for norm in _normalize_grade_label(c.grade_level):
                if norm not in grades:
                    grades.append(norm)
        if c.title and c.title.strip() not in subjects:
            subjects.append(c.title.strip())

    # Sort grades cleanly according to canonical order
    order_map = {g: idx for idx, g in enumerate(ALL_GRADES_DEFAULT)}
    grades.sort(key=lambda x: order_map.get(x, 999))

    return {
        "grades": grades if grades else ALL_GRADES_DEFAULT,
        "sections": sections if sections else ALL_SECTIONS_DEFAULT,
        "subjects": subjects,
    }


def _check_teacher_window_access(db: Session, user: User) -> dict:
    """
    Evaluate whether the teacher currently has open access to submit new lesson plans.
    Uses local server datetime.now() to match datetime-local inputs from the admin form.
    Checks active PRIVILEGE window for this teacher first, then active ALL window.
    """
    now = _now_local()

    teacher_filters = [LessonPlanWindow.target_teacher_id == user.id]
    if getattr(user, "faculty_id", None):
        teacher_filters.append(LessonPlanWindow.target_teacher_code == user.faculty_id)

    # 1. Check active PRIVILEGE window specifically granted to this teacher
    priv_windows = (
        db.query(LessonPlanWindow)
        .filter(
            LessonPlanWindow.is_active == True,
            LessonPlanWindow.mode == "PRIVILEGE",
            or_(*teacher_filters),
        )
        .order_by(LessonPlanWindow.created_at.desc())
        .all()
    )
    for w in priv_windows:
        if w.start_date <= now <= w.end_date:
            return {
                "allowed": True,
                "mode": "PRIVILEGE",
                "active_window": w,
                "message": f"Privilege extension active until {w.end_date.strftime('%Y-%m-%d %H:%M')}",
            }

    # 2. Check active global ALL window
    all_windows = (
        db.query(LessonPlanWindow)
        .filter(
            LessonPlanWindow.is_active == True,
            LessonPlanWindow.mode == "ALL",
        )
        .order_by(LessonPlanWindow.created_at.desc())
        .all()
    )
    for w in all_windows:
        if w.start_date <= now <= w.end_date:
            return {
                "allowed": True,
                "mode": "ALL",
                "active_window": w,
                "message": f"Submission window open until {w.end_date.strftime('%Y-%m-%d %H:%M')}",
            }

    # Check if an upcoming window is scheduled in the future
    upcoming = (
        db.query(LessonPlanWindow)
        .filter(
            LessonPlanWindow.is_active == True,
            LessonPlanWindow.start_date > now,
            or_(
                LessonPlanWindow.mode == "ALL",
                and_(
                    LessonPlanWindow.mode == "PRIVILEGE",
                    or_(*teacher_filters),
                ),
            ),
        )
        .order_by(LessonPlanWindow.start_date.asc())
        .first()
    )
    if upcoming:
        return {
            "allowed": False,
            "mode": "NOT_STARTED",
            "active_window": upcoming,
            "message": f"Submission window opens on {upcoming.start_date.strftime('%Y-%m-%d %H:%M')}",
        }

    return {
        "allowed": False,
        "mode": "TIMED_OUT",
        "active_window": None,
        "message": "Time out contact you administrators",
    }


def _parse_dt_local(dt_str: str) -> datetime:
    clean = (dt_str or "").strip()
    for fmt in ("%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(clean, fmt)
        except ValueError:
            continue
    raise ValueError(f"Invalid date/time format: {dt_str}")


def _serialize_plan(plan: LessonPlan) -> dict:
    try:
        details = json.loads(plan.plan_data_json or "{}")
    except Exception:
        details = {}
    return {
        "id": plan.id,
        "teacher_id": plan.teacher_id,
        "teacher_name": plan.teacher_name,
        "grade_level": plan.grade_level,
        "sections": plan.sections,
        "subject": plan.subject,
        "plan_type": plan.plan_type,
        "academic_year": plan.academic_year,
        "semester": plan.semester,
        "start_date": plan.start_date,
        "end_date": plan.end_date,
        "school_name": plan.school_name or "",
        "sub_city": plan.sub_city or "",
        "status": plan.status,
        "submitted_at": plan.submitted_at.strftime("%Y-%m-%d %H:%M") if plan.submitted_at else "",
        "details": details,
    }


# ==============================================================================
# UNIFIED ENTRY REDIRECT (/lesson-plans)
# ==============================================================================
@router.get("/lesson-plans", response_class=HTMLResponse)
def lesson_plans_root(
    user: User = Depends(require_roles([RoleEnum.SUPER_ADMIN, RoleEnum.STANDARD_ADMIN, RoleEnum.TEACHER])),
):
    role = _role_str(user)
    if role == "TEACHER":
        return RedirectResponse(url="/teacher/lesson-plans", status_code=status.HTTP_302_FOUND)
    return RedirectResponse(url="/admin/lesson-plans", status_code=status.HTTP_302_FOUND)


# ==============================================================================
# TEACHER PAGES (3 PAGES: HOME, NEW PLAN, PREVIOUS PLANS)
# ==============================================================================

# Teacher Page 1: Home Page (2 buttons: New Plan, Previous Plans)
@router.get("/teacher/lesson-plans", response_class=HTMLResponse)
def teacher_lesson_plan_home(
    request: Request,
    submitted: Optional[str] = None,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.TEACHER])),
):
    window_status = _check_teacher_window_access(db, user)
    total_plans = db.query(LessonPlan).filter(LessonPlan.teacher_id == user.id).count()
    scope = _get_teacher_scope(db, user)

    return templates.TemplateResponse(
        request=request,
        name="teacher/lesson_plan_home.html",
        context={
            "user": user,
            "window_status": window_status,
            "total_plans": total_plans,
            "scope": scope,
            "submitted": submitted,
        },
    )


# Teacher Page 2: New Lesson Plan Page (with Blur & Timeout lock when window expires)
@router.get("/teacher/lesson-plans/new", response_class=HTMLResponse)
def teacher_lesson_plan_new(
    request: Request,
    error: Optional[str] = None,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.TEACHER])),
):
    window_status = _check_teacher_window_access(db, user)
    scope = _get_teacher_scope(db, user)

    return templates.TemplateResponse(
        request=request,
        name="teacher/lesson_plan_new.html",
        context={
            "user": user,
            "window_status": window_status,
            "scope": scope,
            "semesters": SEMESTER_OPTIONS,
            "error": error,
        },
    )


@router.post("/teacher/lesson-plans/new")
async def teacher_lesson_plan_submit(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.TEACHER])),
):
    window_status = _check_teacher_window_access(db, user)
    if not window_status["allowed"]:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Time out contact you administrators",
        )

    form = await request.form()
    grade_level = str(form.get("grade_level") or "").strip()
    selected_sections = [str(s).strip() for s in form.getlist("sections") if str(s).strip()]
    subject = str(form.get("subject") or "").strip()
    plan_type = str(form.get("plan_type") or "").strip().upper()
    semester = str(form.get("semester") or "Semester One").strip()
    academic_year = str(form.get("academic_year") or "2026/2027").strip()
    start_date = str(form.get("start_date") or "").strip()
    end_date = str(form.get("end_date") or "").strip()
    school_name = str(form.get("school_name") or "Addis Ababa Secondary School").strip()
    sub_city = str(form.get("sub_city") or "Addis Ababa").strip()

    scope = _get_teacher_scope(db, user)

    if not grade_level or not selected_sections or not subject or plan_type not in ("DAILY", "WEEKLY", "ANNUAL"):
        return RedirectResponse(
            url="/teacher/lesson-plans/new?error=Please+complete+all+required+fields+before+submitting.",
            status_code=status.HTTP_302_FOUND,
        )

    if scope["grades"] and grade_level not in scope["grades"]:
        return RedirectResponse(
            url="/teacher/lesson-plans/new?error=Selected+grade+level+is+not+registered+to+your+account.",
            status_code=status.HTTP_302_FOUND,
        )
    if scope["subjects"] and subject not in scope["subjects"]:
        return RedirectResponse(
            url="/teacher/lesson-plans/new?error=Selected+subject+is+not+registered+to+your+account.",
            status_code=status.HTTP_302_FOUND,
        )

    # Build plan-type-specific structured JSON payload
    plan_details = {}
    if plan_type == "DAILY":
        plan_details = {
            "unit": str(form.get("daily_unit") or "").strip(),
            "topic": str(form.get("daily_topic") or "").strip(),
            "sub_topic": str(form.get("daily_sub_topic") or "").strip(),
            "period": str(form.get("daily_period") or "").strip(),
            "duration_minutes": str(form.get("daily_duration") or "45").strip(),
            "rationale": str(form.get("daily_rationale") or "").strip(),
            "specific_objectives": str(form.get("daily_objectives") or "").strip(),
            "prerequisite_knowledge": str(form.get("daily_prerequisite") or "").strip(),
            "stages": {
                "starter": {
                    "time": str(form.get("starter_time") or "5 min").strip(),
                    "teacher_activity": str(form.get("starter_teacher") or "").strip(),
                    "student_activity": str(form.get("starter_student") or "").strip(),
                    "methodology": str(form.get("starter_method") or "").strip(),
                },
                "main": {
                    "time": str(form.get("main_time") or "25 min").strip(),
                    "teacher_activity": str(form.get("main_teacher") or "").strip(),
                    "student_activity": str(form.get("main_student") or "").strip(),
                    "methodology": str(form.get("main_method") or "").strip(),
                },
                "plenary": {
                    "time": str(form.get("plenary_time") or "10 min").strip(),
                    "teacher_activity": str(form.get("plenary_teacher") or "").strip(),
                    "student_activity": str(form.get("plenary_student") or "").strip(),
                    "methodology": str(form.get("plenary_method") or "").strip(),
                },
            },
            "teaching_aids": str(form.get("daily_aids") or "").strip(),
            "assessment_evaluation": str(form.get("daily_assessment") or "").strip(),
            "homework_assignment": str(form.get("daily_homework") or "").strip(),
            "learner_support": str(form.get("daily_support") or "").strip(),
            "teacher_reflection": str(form.get("daily_reflection") or "").strip(),
        }
    elif plan_type == "WEEKLY":
        days = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"]
        day_rows = []
        for idx, day_name in enumerate(days, start=1):
            day_rows.append({
                "day": day_name,
                "period": str(form.get(f"w_period_{idx}") or "").strip(),
                "unit_topic": str(form.get(f"w_topic_{idx}") or "").strip(),
                "objectives": str(form.get(f"w_obj_{idx}") or "").strip(),
                "methods_activities": str(form.get(f"w_method_{idx}") or "").strip(),
                "aids_assessment": str(form.get(f"w_aid_{idx}") or "").strip(),
            })
        plan_details = {
            "week_number": str(form.get("weekly_week_no") or "").strip(),
            "unit_title": str(form.get("weekly_unit") or "").strip(),
            "weekly_objectives": str(form.get("weekly_objectives") or "").strip(),
            "daily_breakdown": day_rows,
            "weekly_assessment": str(form.get("weekly_assessment") or "").strip(),
            "remarks": str(form.get("weekly_remarks") or "").strip(),
        }
    elif plan_type == "ANNUAL":
        row_count = int(form.get("annual_row_count") or 6)
        annual_rows = []
        for i in range(1, min(row_count + 1, 30)):
            sem_val = str(form.get(f"a_sem_{i}") or "").strip()
            month_val = str(form.get(f"a_month_{i}") or "").strip()
            unit_val = str(form.get(f"a_unit_{i}") or "").strip()
            if sem_val or month_val or unit_val:
                annual_rows.append({
                    "semester": sem_val,
                    "month_weeks": month_val,
                    "unit_main_topic": unit_val,
                    "periods": str(form.get(f"a_periods_{i}") or "").strip(),
                    "general_objectives": str(form.get(f"a_obj_{i}") or "").strip(),
                    "teaching_methods": str(form.get(f"a_methods_{i}") or "").strip(),
                    "teaching_aids": str(form.get(f"a_aids_{i}") or "").strip(),
                    "evaluation": str(form.get(f"a_eval_{i}") or "").strip(),
                })
        plan_details = {
            "total_annual_periods": str(form.get("annual_total_periods") or "").strip(),
            "course_general_objectives": str(form.get("annual_general_objectives") or "").strip(),
            "textbook_references": str(form.get("annual_references") or "").strip(),
            "units_schedule": annual_rows,
        }

    new_plan = LessonPlan(
        teacher_id=user.id,
        teacher_name=user.full_name,
        grade_level=grade_level,
        sections=", ".join(selected_sections),
        subject=subject,
        plan_type=plan_type,
        academic_year=academic_year,
        semester=semester,
        start_date=start_date,
        end_date=end_date,
        school_name=school_name,
        sub_city=sub_city,
        plan_data_json=json.dumps(plan_details),
        status="SUBMITTED",
    )
    db.add(new_plan)
    db.commit()
    db.refresh(new_plan)

    log_audit(
        db,
        action="LESSON_PLAN_SUBMITTED",
        user=user,
        request=request,
        target_type="lesson_plan",
        target_id=new_plan.id,
        details={"plan_type": plan_type, "grade": grade_level, "sections": new_plan.sections, "subject": subject},
    )

    return RedirectResponse(url="/teacher/lesson-plans?submitted=1", status_code=status.HTTP_302_FOUND)


# Teacher Page 3: Previous Plans Page
@router.get("/teacher/lesson-plans/previous", response_class=HTMLResponse)
def teacher_lesson_plan_previous(
    request: Request,
    grade_level: Optional[str] = None,
    section: Optional[str] = None,
    subject: Optional[str] = None,
    plan_type: Optional[str] = None,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.TEACHER])),
):
    query = db.query(LessonPlan).filter(LessonPlan.teacher_id == user.id)
    if grade_level:
        query = query.filter(LessonPlan.grade_level == grade_level)
    if section:
        query = query.filter(LessonPlan.sections.ilike(f"%{section}%"))
    if subject:
        query = query.filter(LessonPlan.subject == subject)
    if plan_type:
        query = query.filter(LessonPlan.plan_type == plan_type.upper())

    plans_raw = query.order_by(LessonPlan.submitted_at.desc()).all()
    plans = [_serialize_plan(p) for p in plans_raw]
    scope = _get_teacher_scope(db, user)

    return templates.TemplateResponse(
        request=request,
        name="teacher/lesson_plan_previous.html",
        context={
            "user": user,
            "plans": plans,
            "scope": scope,
            "filters": {
                "grade_level": grade_level or "",
                "section": section or "",
                "subject": subject or "",
                "plan_type": plan_type or "",
            },
        },
    )


# ==============================================================================
# ADMIN PAGES (3 PAGES: HOME, LESSON PLANS VIEWER, CONFIGURE & ANNOUNCE)
# ==============================================================================

# Admin Page 1: Home Page (2 buttons: Lesson Plans, Configure and Announce)
@router.get("/admin/lesson-plans", response_class=HTMLResponse)
def admin_lesson_plan_home(
    request: Request,
    announced: Optional[str] = None,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.SUPER_ADMIN, RoleEnum.STANDARD_ADMIN])),
):
    total_submitted = db.query(LessonPlan).count()
    active_windows = (
        db.query(LessonPlanWindow)
        .filter(LessonPlanWindow.is_active == True)
        .order_by(LessonPlanWindow.created_at.desc())
        .limit(10)
        .all()
    )

    return templates.TemplateResponse(
        request=request,
        name="admin/lesson_plan_home.html",
        context={
            "user": user,
            "total_submitted": total_submitted,
            "active_windows": active_windows,
            "announced": announced,
            "now": _now_local(),
        },
    )


# Admin Page 2: Filter Gate (Grade level, Sections, Semester + View button) -> Lists matching plans
@router.get("/admin/lesson-plans/list", response_class=HTMLResponse)
def admin_lesson_plan_list(
    request: Request,
    grade_level: Optional[str] = None,
    section: Optional[str] = None,
    semester: Optional[str] = None,
    view: Optional[str] = None,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.SUPER_ADMIN, RoleEnum.STANDARD_ADMIN])),
):
    plans = []
    searched = bool(view == "1" or (grade_level and section and semester))

    if searched:
        query = db.query(LessonPlan)
        if grade_level and grade_level != "ALL":
            query = query.filter(LessonPlan.grade_level == grade_level)
        if section and section != "ALL":
            query = query.filter(LessonPlan.sections.ilike(f"%{section}%"))
        if semester and semester != "ALL":
            query = query.filter(LessonPlan.semester.ilike(semester))

        plans_raw = query.order_by(LessonPlan.submitted_at.desc()).all()
        plans = [_serialize_plan(p) for p in plans_raw]

    return templates.TemplateResponse(
        request=request,
        name="admin/lesson_plan_list.html",
        context={
            "user": user,
            "grades": ALL_GRADES_DEFAULT,
            "sections": ALL_SECTIONS_DEFAULT,
            "semesters": SEMESTER_OPTIONS,
            "plans": plans,
            "searched": searched,
            "filters": {
                "grade_level": grade_level or "",
                "section": section or "",
                "semester": semester or "",
            },
        },
    )


# Admin Page 3: Configure and Announce Page
@router.get("/admin/lesson-plans/configure", response_class=HTMLResponse)
def admin_lesson_plan_configure(
    request: Request,
    error: Optional[str] = None,
    success: Optional[str] = None,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.SUPER_ADMIN, RoleEnum.STANDARD_ADMIN])),
):
    teachers = (
        db.query(User)
        .filter(User.role == RoleEnum.TEACHER, User.is_active == True)
        .order_by(User.full_name.asc())
        .all()
    )
    windows = (
        db.query(LessonPlanWindow)
        .order_by(LessonPlanWindow.created_at.desc())
        .limit(20)
        .all()
    )

    return templates.TemplateResponse(
        request=request,
        name="admin/lesson_plan_configure.html",
        context={
            "user": user,
            "teachers": teachers,
            "windows": windows,
            "error": error,
            "success": success,
            "now": _now_local(),
        },
    )


@router.get("/admin/lesson-plans/search-teachers")
def admin_search_teachers_api(
    q: str = "",
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.SUPER_ADMIN, RoleEnum.STANDARD_ADMIN])),
):
    term = (q or "").strip()
    query = db.query(User).filter(User.role == RoleEnum.TEACHER, User.is_active == True)
    if term:
        query = query.filter(
            or_(
                User.full_name.ilike(f"%{term}%"),
                User.faculty_id.ilike(f"%{term}%"),
                User.email.ilike(f"%{term}%"),
            )
        )
    matches = query.order_by(User.full_name.asc()).limit(25).all()
    return JSONResponse(
        content=[
            {
                "id": t.id,
                "full_name": t.full_name,
                "faculty_id": t.faculty_id or "N/A",
                "subject": t.subject or "General",
                "grade_level": t.grade_level or "",
            }
            for t in matches
        ]
    )


@router.post("/admin/lesson-plans/configure")
async def admin_lesson_plan_configure_save(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.SUPER_ADMIN, RoleEnum.STANDARD_ADMIN])),
):
    form = await request.form()
    mode = str(form.get("mode") or "ALL").strip().upper()
    start_str = str(form.get("start_date") or "").strip()
    end_str = str(form.get("end_date") or "").strip()
    teacher_id = str(form.get("target_teacher_id") or "").strip()
    teacher_search = str(form.get("teacher_search") or "").strip()

    if mode not in ("ALL", "PRIVILEGE"):
        return RedirectResponse(
            url="/admin/lesson-plans/configure?error=Invalid+mode+selected.",
            status_code=status.HTTP_302_FOUND,
        )

    try:
        start_dt = _parse_dt_local(start_str)
        end_dt = _parse_dt_local(end_str)
    except ValueError:
        return RedirectResponse(
            url="/admin/lesson-plans/configure?error=Please+provide+valid+Start+and+End+dates.",
            status_code=status.HTTP_302_FOUND,
        )

    if end_dt <= start_dt:
        return RedirectResponse(
            url="/admin/lesson-plans/configure?error=End+date+must+be+after+Start+date.",
            status_code=status.HTTP_302_FOUND,
        )

    target_teacher = None
    if mode == "PRIVILEGE":
        if teacher_id:
            target_teacher = db.query(User).filter(User.id == teacher_id, User.role == RoleEnum.TEACHER).first()
        if not target_teacher and teacher_search:
            target_teacher = (
                db.query(User)
                .filter(
                    User.role == RoleEnum.TEACHER,
                    or_(
                        User.faculty_id.ilike(teacher_search),
                        User.full_name.ilike(f"%{teacher_search}%"),
                    ),
                )
                .first()
            )
        if not target_teacher:
            return RedirectResponse(
                url="/admin/lesson-plans/configure?error=Please+select+a+valid+teacher+by+name+or+ID+for+Privilege+mode.",
                status_code=status.HTTP_302_FOUND,
            )

    # Deactivate superseded windows of same scope
    if mode == "ALL":
        db.query(LessonPlanWindow).filter(
            LessonPlanWindow.mode == "ALL",
            LessonPlanWindow.is_active == True,
        ).update({"is_active": False}, synchronize_session=False)
    else:
        db.query(LessonPlanWindow).filter(
            LessonPlanWindow.mode == "PRIVILEGE",
            LessonPlanWindow.target_teacher_id == target_teacher.id,
            LessonPlanWindow.is_active == True,
        ).update({"is_active": False}, synchronize_session=False)

    win = LessonPlanWindow(
        mode=mode,
        target_teacher_id=target_teacher.id if target_teacher else None,
        target_teacher_name=target_teacher.full_name if target_teacher else None,
        target_teacher_code=target_teacher.faculty_id if target_teacher else None,
        start_date=start_dt,
        end_date=end_dt,
        announced_by_id=user.id,
        announced_by_name=user.full_name,
        is_active=True,
    )
    db.add(win)
    db.commit()

    log_audit(
        db,
        action="LESSON_PLAN_WINDOW_ANNOUNCED",
        user=user,
        request=request,
        target_type="lesson_plan_window",
        target_id=win.id,
        details={
            "mode": mode,
            "target_teacher": target_teacher.full_name if target_teacher else "ALL",
            "start_date": start_dt.isoformat(),
            "end_date": end_dt.isoformat(),
        },
    )

    msg = (
        f"Published+window+for+all+teachers+until+{end_dt.strftime('%Y-%m-%d+%H:%M')}."
        if mode == "ALL"
        else f"Privilege+extension+published+for+{target_teacher.full_name}+until+{end_dt.strftime('%Y-%m-%d+%H:%M')}."
    )
    return RedirectResponse(url=f"/admin/lesson-plans/configure?success={msg}", status_code=status.HTTP_302_FOUND)


@router.post("/admin/lesson-plans/windows/{window_id}/deactivate")
def admin_deactivate_window(
    window_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.SUPER_ADMIN, RoleEnum.STANDARD_ADMIN])),
):
    win = db.query(LessonPlanWindow).filter(LessonPlanWindow.id == window_id).first()
    if win:
        win.is_active = False
        db.commit()
    return RedirectResponse(url="/admin/lesson-plans/configure?success=Window+closed.", status_code=status.HTTP_302_FOUND)


# ==============================================================================
# EXPORT ENDPOINT FOR OPENED LESSON PLAN (PDF, EXCEL, CSV) - TEACHER & ADMIN
# ==============================================================================
def _flatten_plan_for_export(plan: LessonPlan) -> list[tuple[str, str]]:
    """Turn a LessonPlan and its structured JSON into clean (Field, Value) pairs."""
    data = _serialize_plan(plan)
    d = data["details"]
    rows = [
        ("Plan Type", f"{data['plan_type']} LESSON PLAN"),
        ("School Name", data["school_name"]),
        ("Sub-City / Region", data["sub_city"]),
        ("Teacher Name", data["teacher_name"]),
        ("Subject", data["subject"]),
        ("Grade Level", data["grade_level"]),
        ("Section(s)", data["sections"]),
        ("Academic Year", data["academic_year"]),
        ("Semester", data["semester"]),
        ("Start Date", data["start_date"]),
        ("End Date", data["end_date"]),
        ("Submitted At", data["submitted_at"]),
    ]

    ptype = data["plan_type"]
    if ptype == "DAILY":
        rows.extend([
            ("Unit", d.get("unit", "")),
            ("Topic", d.get("topic", "")),
            ("Sub-Topic", d.get("sub_topic", "")),
            ("Period & Duration", f"Period {d.get('period', '')} ({d.get('duration_minutes', '45')} mins)"),
            ("Rationale", d.get("rationale", "")),
            ("Specific Objectives", d.get("specific_objectives", "")),
            ("Prerequisite Knowledge", d.get("prerequisite_knowledge", "")),
        ])
        stages = d.get("stages", {})
        for st_key, st_label in [("starter", "Starter / Introduction"), ("main", "Main Lesson Body"), ("plenary", "Plenary / Conclusion")]:
            st = stages.get(st_key, {})
            rows.append((
                f"{st_label} ({st.get('time', '')})",
                f"Teacher: {st.get('teacher_activity', '')} | Student: {st.get('student_activity', '')} | Method: {st.get('methodology', '')}"
            ))
        rows.extend([
            ("Teaching Aids & Materials", d.get("teaching_aids", "")),
            ("Assessment & Evaluation", d.get("assessment_evaluation", "")),
            ("Homework / Assignment", d.get("homework_assignment", "")),
            ("Learner Support", d.get("learner_support", "")),
            ("Teacher Self-Reflection", d.get("teacher_reflection", "")),
        ])
    elif ptype == "WEEKLY":
        rows.extend([
            ("Week Number", d.get("week_number", "")),
            ("Unit Title", d.get("unit_title", "")),
            ("Weekly Objectives", d.get("weekly_objectives", "")),
        ])
        for day_item in d.get("daily_breakdown", []):
            rows.append((
                f"{day_item.get('day', '')} (Period {day_item.get('period', '')})",
                f"Topic: {day_item.get('unit_topic', '')} | Objectives: {day_item.get('objectives', '')} | Methods: {day_item.get('methods_activities', '')} | Aids/Eval: {day_item.get('aids_assessment', '')}"
            ))
        rows.extend([
            ("Weekly Assessment", d.get("weekly_assessment", "")),
            ("Remarks", d.get("remarks", "")),
        ])
    elif ptype == "ANNUAL":
        rows.extend([
            ("Total Annual Periods", d.get("total_annual_periods", "")),
            ("Course General Objectives", d.get("course_general_objectives", "")),
            ("Textbook & References", d.get("textbook_references", "")),
        ])
        for idx, urow in enumerate(d.get("units_schedule", []), start=1):
            rows.append((
                f"Unit Entry #{idx} ({urow.get('semester', '')} - {urow.get('month_weeks', '')})",
                f"Unit/Topic: {urow.get('unit_main_topic', '')} | Periods: {urow.get('periods', '')} | Objectives: {urow.get('general_objectives', '')} | Methods: {urow.get('teaching_methods', '')} | Aids: {urow.get('teaching_aids', '')} | Eval: {urow.get('evaluation', '')}"
            ))

    return rows


@router.get("/lesson-plans/{plan_id}/export")
def export_single_lesson_plan(
    plan_id: str,
    format: str = "pdf",
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.SUPER_ADMIN, RoleEnum.STANDARD_ADMIN, RoleEnum.TEACHER])),
):
    plan = db.query(LessonPlan).filter(LessonPlan.id == plan_id).first()
    if not plan:
        raise HTTPException(status_code=404, detail="Lesson plan not found.")

    if _role_str(user) == "TEACHER" and plan.teacher_id != user.id:
        raise HTTPException(status_code=403, detail="Access denied.")

    fmt = (format or "pdf").strip().lower()
    if fmt in ("excel", "xlsx"):
        fmt = "xlsx"
    elif fmt == "csv":
        fmt = "csv"
    else:
        fmt = "pdf"

    rows = _flatten_plan_for_export(plan)
    safe_subj = "".join(c if c.isalnum() else "_" for c in (plan.subject or "LessonPlan"))
    filename = f"{plan.plan_type.lower()}_lesson_plan_{safe_subj}_{plan.grade_level.replace(' ', '_')}.{fmt}"

    if fmt == "csv":
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(["Section / Field", "Details"])
        for k, v in rows:
            writer.writerow([k, v])
        output.seek(0)
        return StreamingResponse(
            iter([output.getvalue()]),
            media_type="text/csv",
            headers={"Content-Disposition": f"attachment; filename={filename}"},
        )

    if fmt == "xlsx":
        if _HAS_OPENPYXL:
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = f"{plan.plan_type.title()} Plan"
            header_fill = PatternFill(start_color="1E3A8A", end_color="1E3A8A", fill_type="solid")
            header_font = Font(bold=True, color="FFFFFF", size=11)
            field_font = Font(bold=True, color="1E293B", size=10)
            thin_border = Border(
                left=Side(style="thin", color="CBD5E1"),
                right=Side(style="thin", color="CBD5E1"),
                top=Side(style="thin", color="CBD5E1"),
                bottom=Side(style="thin", color="CBD5E1"),
            )

            ws.cell(row=1, column=1, value="Lesson Plan Section / Field").font = header_font
            ws.cell(row=1, column=1).fill = header_fill
            ws.cell(row=1, column=2, value="Plan Content & Specifications").font = header_font
            ws.cell(row=1, column=2).fill = header_fill

            for idx, (k, v) in enumerate(rows, start=2):
                c1 = ws.cell(row=idx, column=1, value=k)
                c2 = ws.cell(row=idx, column=2, value=str(v or ""))
                c1.font = field_font
                c1.alignment = Alignment(vertical="top", wrap_text=True)
                c2.alignment = Alignment(vertical="top", wrap_text=True)
                c1.border = thin_border
                c2.border = thin_border

            ws.column_dimensions["A"].width = 34
            ws.column_dimensions["B"].width = 85
            buf = io.BytesIO()
            wb.save(buf)
            buf.seek(0)
            return StreamingResponse(
                iter([buf.getvalue()]),
                media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                headers={"Content-Disposition": f"attachment; filename={filename}"},
            )

        html = "<html><head><meta charset='utf-8'></head><body><table border='1'>"
        html += "<tr><th>Field</th><th>Details</th></tr>"
        for k, v in rows:
            html += f"<tr><td><b>{k}</b></td><td>{v}</td></tr>"
        html += "</table></body></html>"
        return StreamingResponse(
            iter([html.encode("utf-8")]),
            media_type="application/vnd.ms-excel",
            headers={"Content-Disposition": f"attachment; filename={filename}"},
        )

    # PDF Export
    if _HAS_REPORTLAB:
        buf = io.BytesIO()
        doc = SimpleDocTemplate(buf, pagesize=letter, leftMargin=36, rightMargin=36, topMargin=36, bottomMargin=36)
        styles = getSampleStyleSheet()
        elements = [
            Paragraph(f"<b>{plan.school_name or 'Secondary School'} — {plan.plan_type} LESSON PLAN</b>", styles["Title"]),
            Spacer(1, 10),
        ]
        table_data = [[Paragraph("<b>Field</b>", styles["Normal"]), Paragraph("<b>Details</b>", styles["Normal"])]]
        for k, v in rows:
            table_data.append([
                Paragraph(f"<b>{k}</b>", styles["Normal"]),
                Paragraph(str(v or "-").replace("\n", "<br/>"), styles["Normal"]),
            ])
        tbl = Table(table_data, colWidths=[175, 360], repeatRows=1)
        tbl.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1e3a8a")),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
            ("TOPPADDING", (0, 0), (-1, -1), 6),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ]))
        elements.append(tbl)
        doc.build(elements)
        buf.seek(0)
        return StreamingResponse(
            iter([buf.getvalue()]),
            media_type="application/pdf",
            headers={"Content-Disposition": f"attachment; filename={filename}"},
        )

    lines = [f"{plan.plan_type} LESSON PLAN", "=" * 50]
    for k, v in rows:
        lines.append(f"{k}: {v}")
    return StreamingResponse(
        iter(["\n".join(lines).encode("utf-8")]),
        media_type="application/pdf",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )

import os
import io
import re
import csv
import html as html_lib
import zipfile
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from typing import Optional, List

from fastapi import APIRouter, Request, Depends, Form, status, HTTPException, UploadFile, File
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session
from sqlalchemy import func, or_

from app.database import get_db
from app.models import (
    StudentAccount, TeacherAccount, AdminAccount,
    upsert_role_table_from_user, upsert_user_from_role_record, delete_role_table_records_for_user_id,
    User, Course, Enrollment, Exam, Question, QuestionOption, ExamSession, StudentAnswer,
    RoleEnum, PrivilegeEnum, ROLE_PRIVILEGE_DEFAULTS,
    ExamStatusEnum, SessionStatusEnum, Announcement, AuditLog
)
from app.audit import log_audit
from app.auth import (
    get_current_user, require_roles, require_privilege, has_privilege,
    generate_otp, hash_password, verify_password, validate_strong_password
)
from app.websocket_manager import ws_manager
from app.email_service import (
    send_faculty_invitation_email, send_password_reset_email,
    broadcast_announcement_email, is_smtp_configured
)

router = APIRouter(prefix="/admin", tags=["admin"])
templates = Jinja2Templates(directory=os.path.join(os.path.dirname(os.path.dirname(__file__)), "templates"))

GRADES_LIST = [
    "Grade 6",
    "Grade 7",
    "Grade 8",
    "Grade 9",
    "Grade 10",
    "Grade 11 Natural Science",
    "Grade 11 Social Science",
    "Grade 12 Natural Science",
    "Grade 12 Social Science"
]

SECTIONS_LIST = [f"Section {i}" for i in range(1, 11)]

SEMESTER_CHOICES = ["Semester one", "Semester two", "Semester three"]

ALL_CURRICULUM_SUBJECTS = [
    "Mathematics",
    "English",
    "Amharic",
    "Biology",
    "Chemistry",
    "Physics",
    "General Science",
    "Environmental Science",
    "Geography",
    "History",
    "Economics",
    "Citizenship Education",
    "Social Studies",
    "Information Technology (IT)",
    "Agriculture",
    "Career and Technical Education (CTE)",
    "Performing and Visual Arts (PVA)",
    "Health and Physical Education (HPE)",
    "Moral Education"
]

REQUIRED_PRIVILEGE_SPECS = [
    ("student_db_access", "Control and access student database"),
    ("facility_db_access", "Control and access facility database"),
    ("roster_management", "Manage and access student and faculty rosters"),
    ("exam_config_launch", "Configure, access, and control exam configuration and launch exams"),
    ("exam_supervision", "Control and access exam supervision"),
    ("announcements_manage", "Manage and control announcements"),
    (
        "questions_and_grading",
        "Control, prepare, and access exam questions and question bank, manual grading, and assignment grading",
    ),
]

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
STUDENT_EXCEL_PATH = os.path.join(PROJECT_ROOT, "student_roster.xlsx")
FACULTY_EXCEL_PATH = os.path.join(PROJECT_ROOT, "faculty_roster.xlsx")


# -------------------------------------------------------------
# Scoping & Scheduled Exam Helpers
# -------------------------------------------------------------
def _scoped_people(db: Session, user: User, search: Optional[str] = None):
    """Faculty (admins + teachers) and students queried from dedicated tables."""
    admins_q = db.query(AdminAccount)
    teachers_q = db.query(TeacherAccount)
    students_q = db.query(StudentAccount)

    if user.role == RoleEnum.STANDARD_ADMIN:
        admins_q = admins_q.filter(AdminAccount.department == user.department)
        teachers_q = teachers_q.filter(TeacherAccount.department == user.department)
        students_q = students_q.filter(StudentAccount.department == user.department)

    if search:
        s = f"%{search.strip()}%"
        admins_q = admins_q.filter(
            (AdminAccount.full_name.ilike(s)) |
            (AdminAccount.faculty_id.ilike(s)) |
            (AdminAccount.email.ilike(s))
        )
        teachers_q = teachers_q.filter(
            (TeacherAccount.full_name.ilike(s)) |
            (TeacherAccount.faculty_id.ilike(s)) |
            (TeacherAccount.email.ilike(s))
        )
        students_q = students_q.filter(
            (StudentAccount.full_name.ilike(s)) |
            (StudentAccount.student_id_number.ilike(s)) |
            (StudentAccount.email.ilike(s))
        )

    faculty_list = admins_q.order_by(AdminAccount.created_at.desc()).all() + teachers_q.order_by(TeacherAccount.created_at.desc()).all()
    students_list = students_q.order_by(StudentAccount.created_at.desc()).all()
    return faculty_list, students_list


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


# -------------------------------------------------------------
# Dashboard & Exam Management
# -------------------------------------------------------------
@router.get("/dashboard", response_class=HTMLResponse)
def admin_dashboard(
    request: Request,
    cleared_msg: Optional[str] = None,
    stopped_exam: Optional[str] = None,
    profile_updated: Optional[int] = None,
    profile_error: Optional[str] = None,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.SUPER_ADMIN, RoleEnum.STANDARD_ADMIN]))
):
    check_and_activate_scheduled_exams(db)

    courses_query = db.query(Course)
    active_exams_query = db.query(Exam).filter(Exam.status == ExamStatusEnum.ACTIVE)
    ready_exams_query = db.query(Exam).filter(Exam.status == ExamStatusEnum.READY_FOR_LAUNCH)
    scheduled_exams_query = db.query(Exam).filter(Exam.status == ExamStatusEnum.SCHEDULED)
    sessions_query = db.query(ExamSession)

    if user.role == RoleEnum.STANDARD_ADMIN:
        courses_query = courses_query.filter(Course.department == user.department)
        active_exams_query = active_exams_query.join(Course).filter(Course.department == user.department)
        ready_exams_query = ready_exams_query.join(Course).filter(Course.department == user.department)
        scheduled_exams_query = scheduled_exams_query.join(Course).filter(Course.department == user.department)
        sessions_query = sessions_query.join(Exam).join(Course).filter(Course.department == user.department)

    faculty_list, students_list = _scoped_people(db, user)

    active_exams_list = active_exams_query.all()
    ready_exams_list = ready_exams_query.all()
    scheduled_exams_list = scheduled_exams_query.all()
    all_courses = courses_query.order_by(Course.title).all()

    announcements = db.query(Announcement).filter(
        (Announcement.target_role == "ALL") |
        (Announcement.target_role == "STANDARD_ADMIN")
    ).order_by(Announcement.created_at.desc()).limit(5).all()

    stats = {
        "active_exams": len(active_exams_list),
        "ready_exams": len(ready_exams_list),
        "scheduled_exams": len(scheduled_exams_list),
        "total_courses": courses_query.count(),
        "total_faculty": len(faculty_list),
        "total_students": len(students_list),
        "total_sessions": sessions_query.count()
    }

    return templates.TemplateResponse(
        request=request,
        name="admin/dashboard.html",
        context={
            "user": user,
            "show_welcome_banner": (datetime.utcnow() - user.created_at).total_seconds() < 86400 if getattr(user, "created_at", None) else False,
            "stats": stats,
            "active_exams_list": active_exams_list,
            "ready_exams_list": ready_exams_list,
            "scheduled_exams_list": scheduled_exams_list,
            "all_courses": all_courses,
            "all_grades": GRADES_LIST,
            "announcements": announcements,
            "cleared_msg": cleared_msg,
            "stopped_exam": stopped_exam,
            "profile_updated": profile_updated,
            "profile_error": profile_error
        }
    )


@router.get("/exam-management", response_class=HTMLResponse)
def exam_management_page(
    request: Request,
    filter_status: Optional[str] = None,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.SUPER_ADMIN, RoleEnum.STANDARD_ADMIN]))
):
    check_and_activate_scheduled_exams(db)

    query = db.query(Exam).join(Course)
    if user.role == RoleEnum.STANDARD_ADMIN:
        query = query.filter(Course.department == user.department)

    # System must NOT show DRAFT exams on admin's exam management page to launch.
    query = query.filter(Exam.status != ExamStatusEnum.DRAFT)

    if filter_status and filter_status != "ALL":
        query = query.filter(Exam.status == filter_status)

    exams_list = query.order_by(Exam.created_at.desc()).all()
    all_courses = db.query(Course).order_by(Course.title).all()

    return templates.TemplateResponse(
        request=request,
        name="admin/exam_management.html",
        context={
            "user": user,
            "exams_list": exams_list,
            "all_courses": all_courses,
            "all_grades": GRADES_LIST,
            "filter_status": filter_status or "ALL"
        }
    )


@router.post("/exams/{exam_id}/launch")
def launch_or_schedule_exam(
    exam_id: str,
    request: Request,
    action_type: str = Form("launch_now"),
    exam_mode: str = Form("STANDARD"),
    target_grade_level: str = Form("ALL"),
    exam_scope: str = Form("departmental"),
    target_sections: List[str] = Form([]),
    course_id: Optional[str] = Form(None),
    duration_minutes: int = Form(60),
    passing_score: float = Form(50.0),
    shuffle_questions: Optional[bool] = Form(False),
    availability_hours: int = Form(3),
    availability_minutes: int = Form(0),
    schedule_datetime: Optional[str] = Form(None),
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.SUPER_ADMIN, RoleEnum.STANDARD_ADMIN]))
):
    exam = db.query(Exam).filter(Exam.id == exam_id).first()
    if not exam:
        raise HTTPException(status_code=404, detail="Exam not found.")

    if exam.status == ExamStatusEnum.DRAFT:
        raise HTTPException(
            status_code=400,
            detail="Cannot launch exam in Draft status. The teacher must submit it for Admin Launch first."
        )

    if user.role == RoleEnum.STANDARD_ADMIN and exam.course.department != user.department:
        raise HTTPException(status_code=403, detail="Unauthorized to configure this exam.")

    now = datetime.utcnow()
    exam.duration_minutes = duration_minutes
    exam.passing_score = passing_score
    exam.shuffle_questions = bool(shuffle_questions)
    exam.exam_mode = exam_mode
    exam.target_grade_level = target_grade_level.strip() if target_grade_level else "ALL"
    exam.is_departmental = (exam_scope == "departmental")
    exam.target_sections = "ALL" if exam.is_departmental else (", ".join(target_sections) if target_sections else "ALL")

    if course_id:
        c_exist = db.query(Course).filter(Course.id == course_id).first()
        if c_exist:
            exam.course_id = c_exist.id

    if action_type == "schedule_later" and schedule_datetime:
        try:
            scheduled_dt = datetime.fromisoformat(schedule_datetime)
        except Exception:
            scheduled_dt = now + timedelta(hours=1)

        exam.scheduled_at = scheduled_dt
        exam.status = ExamStatusEnum.SCHEDULED
        exam.start_window = scheduled_dt
        if exam_mode == "PRACTICE":
            exam.end_window = datetime(2099, 1, 1)
        else:
            exam.availability_hours = availability_hours
            exam.availability_minutes = availability_minutes
            exam.end_window = scheduled_dt + timedelta(hours=availability_hours, minutes=availability_minutes)
    else:
        exam.scheduled_at = None
        exam.start_window = now
        exam.status = ExamStatusEnum.ACTIVE
        if exam_mode == "PRACTICE":
            exam.end_window = datetime(2099, 1, 1)
            exam.availability_hours = None
            exam.availability_minutes = None
        else:
            exam.availability_hours = availability_hours
            exam.availability_minutes = availability_minutes
            exam.end_window = now + timedelta(hours=availability_hours, minutes=availability_minutes)

    db.commit()
    log_audit(
        db, "EXAM_LAUNCHED", user=user, request=request,
        target_type="exam", target_id=str(exam.id),
        details={"title": exam.title, "mode": exam.exam_mode, "grade_level": exam.target_grade_level}
    )

    return RedirectResponse(url="/admin/dashboard", status_code=status.HTTP_302_FOUND)


@router.post("/exams/{exam_id}/stop")
def stop_practice_exam(
    exam_id: str,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.SUPER_ADMIN, RoleEnum.STANDARD_ADMIN]))
):
    exam = db.query(Exam).filter(Exam.id == exam_id).first()
    if not exam:
        raise HTTPException(status_code=404, detail="Exam not found.")

    if user.role == RoleEnum.STANDARD_ADMIN and exam.course.department != user.department:
        raise HTTPException(status_code=403, detail="Unauthorized to modify this exam.")

    if exam.exam_mode != "PRACTICE":
        raise HTTPException(
            status_code=400,
            detail="Only Practice exams can be manually stopped here. Standard exams end automatically by their availability window."
        )

    now = datetime.utcnow()
    exam.status = ExamStatusEnum.COMPLETED
    exam.end_window = now
    db.commit()
    log_audit(
        db, "EXAM_STOPPED", user=user, request=request,
        target_type="exam", target_id=str(exam.id),
        details={"title": exam.title, "mode": exam.exam_mode}
    )

    return RedirectResponse(url=f"/admin/dashboard?stopped_exam={exam.title}", status_code=status.HTTP_302_FOUND)


@router.post("/clear-data")
def clear_student_results_and_reports(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.SUPER_ADMIN]))
):
    db.query(StudentAnswer).delete()
    db.query(ExamSession).delete()
    db.commit()
    log_audit(
        db, "DATA_CLEARED", user=user, request=request,
        target_type="system", target_id=None,
        details={"tables": ["StudentAnswer", "ExamSession"], "scope": "all"}
    )

    return RedirectResponse(
        url="/admin/dashboard?cleared_msg=Student+results+and+exam+session+reports+cleared+successfully.+Ready+for+new+exam+week.",
        status_code=status.HTTP_302_FOUND
    )


@router.post("/exams/{exam_id}/end-session")
def end_exam_session(
    exam_id: str,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.SUPER_ADMIN, RoleEnum.STANDARD_ADMIN]))
):
    exam = db.query(Exam).filter(Exam.id == exam_id).first()
    if not exam:
        return RedirectResponse(url="/admin/exam-management?error=Exam+not+found", status_code=status.HTTP_303_SEE_OTHER)

    now = datetime.utcnow()
    in_progress_sessions = db.query(ExamSession).filter(
        ExamSession.exam_id == exam_id,
        ExamSession.status == SessionStatusEnum.IN_PROGRESS
    ).all()

    for sess in in_progress_sessions:
        total_possible = sum(q.points for q in exam.questions) if exam.questions else 0
        earned = sum(a.points_awarded for a in sess.answers if a.points_awarded is not None)
        pct = round((earned / total_possible * 100), 2) if total_possible > 0 else 0.0
        sess.total_score = pct
        sess.is_passed = pct >= 50.0
        sess.status = SessionStatusEnum.SUBMITTED
        sess.submitted_at = now
        log_entry = f"[{now.strftime('%H:%M:%S')}] SESSION ENDED: Admin ({user.full_name}) force-ended the exam session."
        sess.violation_log = (sess.violation_log + "\n" if sess.violation_log else "") + log_entry

    exam.status = ExamStatusEnum.COMPLETED
    db.commit()
    log_audit(
        db, "EXAM_FORCE_ENDED", user=user, request=request,
        target_type="Exam", target_id=exam.id,
        details=f"Force-ended exam '{exam.title}' ({len(in_progress_sessions)} in-progress sessions submitted)"
    )

    return RedirectResponse(url="/admin/exam-management?ended=1", status_code=status.HTTP_303_SEE_OTHER)


# -------------------------------------------------------------
# Students & Grade-Level Courses Management
# -------------------------------------------------------------
@router.get("/students", response_class=HTMLResponse)
def student_database_page(
    request: Request,
    search: Optional[str] = None,
    synced: Optional[int] = None,
    reset_otp: Optional[str] = None,
    reset_name: Optional[str] = None,
    reset_id: Optional[str] = None,
    student_updated: Optional[str] = None,
    course_added: Optional[str] = None,
    course_updated: Optional[str] = None,
    course_deleted: Optional[int] = None,
    tab_grade: Optional[str] = None,
    error: Optional[str] = None,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.SUPER_ADMIN, RoleEnum.STANDARD_ADMIN]))
):
    _, students_list = _scoped_people(db, user, search=search)
    all_courses = db.query(Course).order_by(Course.grade_level, Course.title).all()

    return templates.TemplateResponse(
        request=request,
        name="admin/students.html",
        context={
            "user": user,
            "students_list": students_list,
            "all_courses": all_courses,
            "all_grades": GRADES_LIST,
            "synced_count": synced,
            "search_query": search or "",
            "reset_otp": reset_otp,
            "reset_name": reset_name,
            "reset_id": reset_id,
            "student_updated": student_updated,
            "course_added": course_added,
            "course_updated": course_updated,
            "course_deleted": course_deleted,
            "tab_grade": tab_grade or "Grade 6",
            "error": error
        }
    )


@router.post("/students/{student_id}/edit")
def edit_student_record(
    student_id: str,
    request: Request,
    full_name: str = Form(...),
    student_id_number: str = Form(...),
    grade_level: str = Form(...),
    department: str = Form("General Academics"),
    course_ids: List[str] = Form([]),
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.SUPER_ADMIN, RoleEnum.STANDARD_ADMIN]))
):
    student = db.query(User).filter(User.id == student_id, User.role == RoleEnum.STUDENT).first()
    if not student:
        raise HTTPException(status_code=404, detail="Student not found.")

    student.full_name = full_name.strip()
    student.student_id_number = student_id_number.strip()
    student.grade_level = grade_level.strip()
    student.department = department.strip()

    db.query(Enrollment).filter(Enrollment.student_id == student.id).delete()
    if course_ids:
        for cid in course_ids:
            if cid:
                db.add(Enrollment(student_id=student.id, course_id=cid))
    else:
        grade_courses = db.query(Course).filter(Course.grade_level == student.grade_level).all()
        for gc in grade_courses:
            db.add(Enrollment(student_id=student.id, course_id=gc.id))

    upsert_role_table_from_user(db, student, commit=True)
    log_audit(
        db, "USER_UPDATED", user=user, request=request,
        target_type="user", target_id=student.id,
        details={"fields": ["full_name", "student_id_number", "grade_level", "department"]}
    )
    return RedirectResponse(url=f"/admin/students?student_updated={student.full_name}", status_code=status.HTTP_302_FOUND)


@router.post("/courses/create")
def create_grade_course(
    request: Request,
    grade_level: str = Form(...),
    title: str = Form(...),
    code: str = Form(...),
    department: str = Form("General Academics"),
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.SUPER_ADMIN, RoleEnum.STANDARD_ADMIN]))
):
    code_clean = code.strip().upper()
    existing = db.query(Course).filter(Course.code == code_clean).first()
    if existing:
        raise HTTPException(status_code=400, detail="A subject with this course code already exists.")

    new_c = Course(
        code=code_clean,
        title=title.strip(),
        department=department.strip(),
        grade_level=grade_level.strip()
    )
    db.add(new_c)
    db.commit()
    log_audit(
        db, "COURSE_CREATED", user=user, request=request,
        target_type="course", target_id=str(new_c.id),
        details={"title": new_c.title, "grade_level": new_c.grade_level, "department": new_c.department}
    )

    matching_students = db.query(User).filter(User.role == RoleEnum.STUDENT, User.grade_level == new_c.grade_level).all()
    for s in matching_students:
        has_enr = db.query(Enrollment).filter(Enrollment.student_id == s.id, Enrollment.course_id == new_c.id).first()
        if not has_enr:
            db.add(Enrollment(student_id=s.id, course_id=new_c.id))
    db.commit()

    return RedirectResponse(url=f"/admin/students?course_added={new_c.title}&tab_grade={new_c.grade_level}", status_code=status.HTTP_302_FOUND)


@router.post("/courses/{course_id}/edit")
def edit_grade_course(
    course_id: str,
    request: Request,
    title: str = Form(...),
    code: str = Form(...),
    department: str = Form(...),
    grade_level: str = Form(...),
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.SUPER_ADMIN, RoleEnum.STANDARD_ADMIN]))
):
    c = db.query(Course).filter(Course.id == course_id).first()
    if not c:
        raise HTTPException(status_code=404, detail="Subject not found.")

    c.title = title.strip()
    c.code = code.strip().upper()
    c.department = department.strip()
    c.grade_level = grade_level.strip()
    db.commit()
    log_audit(
        db, "COURSE_UPDATED", user=user, request=request,
        target_type="course", target_id=course_id,
        details={"title": c.title, "code": c.code, "department": c.department, "grade_level": c.grade_level}
    )

    return RedirectResponse(url=f"/admin/students?course_updated={c.title}&tab_grade={c.grade_level}", status_code=status.HTTP_302_FOUND)


@router.post("/courses/{course_id}/delete")
def delete_grade_course(
    course_id: str,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.SUPER_ADMIN, RoleEnum.STANDARD_ADMIN]))
):
    c = db.query(Course).filter(Course.id == course_id).first()
    if not c:
        raise HTTPException(status_code=404, detail="Subject not found.")

    gr = c.grade_level or "Grade 6"
    deleted_title = c.title
    db.delete(c)
    db.commit()
    log_audit(
        db, "COURSE_DELETED", user=user, request=request,
        target_type="course", target_id=course_id,
        details={"title": deleted_title, "grade_level": gr}
    )

    return RedirectResponse(url=f"/admin/students?course_deleted=1&tab_grade={gr}", status_code=status.HTTP_302_FOUND)


@router.post("/students/{student_id}/reset-password")
def reset_student_password(
    student_id: str,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.SUPER_ADMIN, RoleEnum.STANDARD_ADMIN]))
):
    student = db.query(User).filter(User.id == student_id, User.role == RoleEnum.STUDENT).first()
    if not student:
        raise HTTPException(status_code=404, detail="Student not found.")

    otp = generate_otp()
    student.otp_code = otp
    student.otp_expires_at = datetime.utcnow() + timedelta(days=7)
    student.password_hash = None
    student.login_attempts = 0
    student.locked_until = None
    student.locked_ip = None
    upsert_role_table_from_user(db, student, commit=True)
    log_audit(
        db, "PASSWORD_RESET_REQUESTED", user=user, request=request,
        target_type="user", target_id=student.id,
        details={"role": "STUDENT", "identifier": student.student_id_number or student.email}
    )

    return RedirectResponse(
        url=f"/admin/students?reset_otp={otp}&reset_name={student.full_name}&reset_id={student.student_id_number or student.email}",
        status_code=status.HTTP_302_FOUND
    )


# -------------------------------------------------------------
# Faculty Directory & Account Creation
# -------------------------------------------------------------
@router.get("/faculty", response_class=HTMLResponse)
def faculty_directory_page(
    request: Request,
    search: Optional[str] = None,
    new_user_email: Optional[str] = None,
    new_user_otp: Optional[str] = None,
    new_user_role: Optional[str] = None,
    email_dispatched: Optional[str] = None,
    removed_user: Optional[str] = None,
    error: Optional[str] = None,
    reset_otp: Optional[str] = None,
    reset_name: Optional[str] = None,
    reset_email: Optional[str] = None,
    reset_role: Optional[str] = None,
    synced: Optional[int] = None,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.SUPER_ADMIN, RoleEnum.STANDARD_ADMIN]))
):
    faculty_list, _ = _scoped_people(db, user, search=search)

    invited_info = None
    if new_user_email and new_user_otp:
        invited_info = {
            "email": new_user_email,
            "otp": new_user_otp,
            "role": new_user_role or "Faculty"
        }

    return templates.TemplateResponse(
        request=request,
        name="admin/faculty.html",
        context={
            "user": user,
            "faculty_list": faculty_list,
            "search_query": search or "",
            "invited_info": invited_info,
            "email_dispatched": email_dispatched,
            "smtp_configured": is_smtp_configured(),
            "removed_user": removed_user,
            "error": error,
            "reset_otp": reset_otp,
            "reset_name": reset_name,
            "reset_email": reset_email,
            "reset_role": reset_role,
            "synced": synced,
            "curriculum_subjects": ALL_CURRICULUM_SUBJECTS,
            "grade_levels": GRADES_LIST
        }
    )


@router.post("/faculty/{user_id}/reset-password")
def reset_faculty_password(
    user_id: str,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.SUPER_ADMIN]))
):
    target = db.query(User).filter(User.id == user_id).first()
    if not target:
        raise HTTPException(status_code=404, detail="Faculty member not found.")

    otp = generate_otp()
    target.otp_code = otp
    target.otp_expires_at = datetime.utcnow() + timedelta(days=7)
    target.password_hash = None
    target.login_attempts = 0
    target.locked_until = None
    target.locked_ip = None
    upsert_role_table_from_user(db, target, commit=True)
    log_audit(
        db, "PASSWORD_RESET_REQUESTED", user=user, request=request,
        target_type="user", target_id=target.id,
        details={"role": target.role.value, "email": target.email}
    )

    base_url = str(request.base_url).rstrip("/")
    send_password_reset_email(target.email, target.full_name, target.role.value, otp, base_url=base_url)

    return RedirectResponse(
        url=f"/admin/faculty?reset_otp={otp}&reset_name={target.full_name}&reset_email={target.email}&reset_role={target.role.value}&email_dispatched=1",
        status_code=status.HTTP_302_FOUND
    )


@router.post("/faculty/{user_id}/remove")
@router.get("/faculty/{user_id}/remove")
def remove_faculty_account(
    user_id: str,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.SUPER_ADMIN]))
):
    if request.method == "GET":
        return RedirectResponse(url="/admin/faculty", status_code=status.HTTP_302_FOUND)

    try:
        target = db.query(User).filter(User.id == user_id).first()
        if not target:
            return RedirectResponse(url="/admin/faculty?error=Account+not+found", status_code=status.HTTP_302_FOUND)

        if target.id == user.id:
            return RedirectResponse(url="/admin/faculty?error=Cannot+delete+your+own+administrator+account", status_code=status.HTTP_302_FOUND)

        db.query(Course).filter(Course.instructor_id == target.id).update({Course.instructor_id: None}, synchronize_session=False)
        db.query(Exam).filter(Exam.created_by_teacher_id == target.id).update({Exam.created_by_teacher_id: None}, synchronize_session=False)
        db.query(Announcement).filter(Announcement.sender_id == target.id).update({Announcement.sender_id: user.id}, synchronize_session=False)
        db.flush()

        db.query(Enrollment).filter(Enrollment.student_id == target.id).delete(synchronize_session=False)
        sessions = db.query(ExamSession).filter(ExamSession.student_id == target.id).all()
        for s in sessions:
            db.query(StudentAnswer).filter(StudentAnswer.session_id == s.id).delete(synchronize_session=False)
        db.query(ExamSession).filter(ExamSession.student_id == target.id).delete(synchronize_session=False)

        name = target.full_name
        target_role = target.role.value
        target_id_val = str(target.id)
        delete_role_table_records_for_user_id(db, target_id_val, commit=False)
        db.delete(target)
        db.commit()
        log_audit(
            db, "USER_REMOVED", user=user, request=request,
            target_type="user", target_id=target_id_val,
            details={"removed_name": name, "role": target_role}
        )

        return RedirectResponse(url=f"/admin/faculty?removed_user={name}", status_code=status.HTTP_302_FOUND)
    except Exception as e:
        db.rollback()
        err_msg = urllib.parse.quote(f"Error removing account: {str(e)}")
        return RedirectResponse(url=f"/admin/faculty?error={err_msg}", status_code=status.HTTP_302_FOUND)


@router.post("/users/create")
def create_faculty_account_with_otp(
    request: Request,
    email: str = Form(...),
    role: str = Form(...),
    faculty_id: Optional[str] = Form(None),
    subjects: List[str] = Form([]),
    subject: Optional[str] = Form(None),
    grade_levels: List[str] = Form([]),
    department: Optional[str] = Form(None),
    grade_level: Optional[str] = Form(None),
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.SUPER_ADMIN]))
):
    email_clean = email.strip().lower()
    role_enum = RoleEnum(role)

    existing = db.query(User).filter(User.email == email_clean).first()
    if existing:
        raise HTTPException(status_code=400, detail="An account with this email already exists.")

    fid = faculty_id.strip() if faculty_id and faculty_id.strip() else None
    if not fid:
        total_faculty = db.query(User).filter(User.role.in_([RoleEnum.TEACHER, RoleEnum.STANDARD_ADMIN])).count()
        prefix = "TCH" if role_enum == RoleEnum.TEACHER else "ADM"
        fid = f"{prefix}-{total_faculty + 1:03d}"
    else:
        if db.query(User).filter(User.faculty_id == fid).first():
            raise HTTPException(status_code=400, detail=f"Faculty ID '{fid}' is already assigned to another staff member.")

    selected_subjects = [s.strip() for s in subjects if s and s.strip()]
    if not selected_subjects and subject:
        selected_subjects = [s.strip() for s in subject.split(",") if s.strip()]

    selected_grades = [g.strip() for g in grade_levels if g and g.strip()]
    if not selected_grades and grade_level:
        selected_grades = [g.strip() for g in grade_level.split(",") if g.strip()]

    if role_enum == RoleEnum.TEACHER and not selected_subjects:
        raise HTTPException(status_code=400, detail="Please check at least one teaching subject for this teacher.")
    if role_enum == RoleEnum.TEACHER and not selected_grades:
        raise HTTPException(status_code=400, detail="Please check at least one teaching grade level for this teacher.")

    joined_subjects = ", ".join(selected_subjects) if selected_subjects else None
    joined_grades = ", ".join(selected_grades) if selected_grades else None

    otp_code = generate_otp()
    otp_expires = datetime.utcnow() + timedelta(hours=48)

    dept_val = department.strip() if department else "General Faculty"
    if selected_subjects:
        stem_subjects = {
            "Biology", "Chemistry", "Physics", "Mathematics",
            "General Science", "Environmental Science", "Information Technology (IT)", "Agriculture"
        }
        if any(s in stem_subjects for s in selected_subjects):
            dept_val = "Natural Sciences"
        else:
            dept_val = "Social Sciences"

    default_name = (
        f"Teacher ({joined_subjects})"
        if role_enum == RoleEnum.TEACHER and joined_subjects
        else ("Standard Admin" if role_enum == RoleEnum.STANDARD_ADMIN else "Faculty Member")
    )

    default_privileges = ROLE_PRIVILEGE_DEFAULTS.get(role_enum, [])
    new_user = User(
        email=email_clean,
        password_hash=None,
        full_name=default_name,
        role=role_enum,
        faculty_id=fid,
        subject=joined_subjects,
        grade_level=joined_grades,
        department=dept_val,
        privileges=",".join(default_privileges) if default_privileges else None,
        otp_code=otp_code,
        otp_expires_at=otp_expires,
        activation_status="Pending",
        is_active=False
    )
    db.add(new_user)
    db.flush()
    upsert_role_table_from_user(db, new_user, commit=True)
    try:
        from app.email_service import send_welcome_email
        send_welcome_email(new_user.email, new_user.full_name, role_enum.value.replace("_", " ").title())
    except Exception:
        pass

    if role_enum == RoleEnum.TEACHER and selected_subjects:
        for subj in selected_subjects:
            query = db.query(Course).filter(
                (Course.title == subj) |
                (Course.title.ilike(f"%{subj}%")) |
                (Course.title.ilike(f"{subj}%"))
            )
            if selected_grades:
                query = query.filter(Course.grade_level.in_(selected_grades))
            matching_courses = query.all()
            for c in matching_courses:
                if not c.instructor_id:
                    c.instructor_id = new_user.id

            existing_grades_for_subj = {c.grade_level for c in matching_courses}
            for gr in (selected_grades or ["Grade 11 Natural Science"]):
                if gr not in existing_grades_for_subj:
                    gr_tag = "".join([w[0] for w in gr.split()]).upper()
                    code_prefix = "".join([w[0] for w in subj.split()[:3]]).upper() + gr_tag
                    if db.query(Course).filter(Course.code == code_prefix).first():
                        code_prefix = f"{code_prefix}_{new_user.id[:4].upper()}"
                    new_course = Course(
                        code=code_prefix,
                        title=subj,
                        department=dept_val,
                        grade_level=gr,
                        instructor_id=new_user.id
                    )
                    db.add(new_course)
        db.commit()

    base_url = str(request.base_url).rstrip("/")
    send_faculty_invitation_email(
        email_clean,
        default_name,
        role_enum.value,
        otp_code,
        base_url=base_url
    )
    log_audit(
        db, "USER_CREATED", user=user, request=request,
        target_type="user", target_id=str(new_user.id),
        details={"email": email_clean, "role": role_enum.value}
    )

    return RedirectResponse(
        url=f"/admin/faculty?new_user_email={email_clean}&new_user_otp={otp_code}&new_user_role={role_enum.value}&email_dispatched=1",
        status_code=status.HTTP_302_FOUND
    )


# -------------------------------------------------------------
# Spreadsheet Parsing & Bulk Roster Sync (Students & Faculty)
# -------------------------------------------------------------
def _parse_xlsx_rows(content: bytes) -> tuple[List[str], List[dict]]:
    """Parse an Excel .xlsx file using Python's built-in zipfile and xml.etree.ElementTree."""
    with zipfile.ZipFile(io.BytesIO(content)) as zf:
        shared_strings = []
        if "xl/sharedStrings.xml" in zf.namelist():
            root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in root:
                texts = [t.text or "" for t in si.iter() if t.tag.endswith("}t") or t.tag == "t"]
                shared_strings.append("".join(texts))

        sheet_name = "xl/worksheets/sheet1.xml"
        if sheet_name not in zf.namelist():
            sheets = sorted([n for n in zf.namelist() if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")])
            if not sheets:
                return [], []
            sheet_name = sheets[0]

        sheet_root = ET.fromstring(zf.read(sheet_name))
        all_rows = []
        for row_el in sheet_root.iter():
            if not (row_el.tag.endswith("}row") or row_el.tag == "row"):
                continue
            row_vals = {}
            for cell in row_el:
                if not (cell.tag.endswith("}c") or cell.tag == "c"):
                    continue
                ref = cell.attrib.get("r", "")
                col_letters = "".join(ch for ch in ref if ch.isalpha())
                col_idx = 0
                for ch in col_letters:
                    col_idx = col_idx * 26 + (ord(ch.upper()) - ord('A') + 1)
                col_idx = max(0, col_idx - 1) if col_letters else len(row_vals)

                ctype = cell.attrib.get("t", "")
                val = ""
                if ctype == "inlineStr":
                    val = "".join(t.text or "" for t in cell.iter() if t.tag.endswith("}t") or t.tag == "t")
                else:
                    v_el = next((ch for ch in cell if ch.tag.endswith("}v") or ch.tag == "v"), None)
                    if v_el is not None and v_el.text is not None:
                        if ctype == "s":
                            idx = int(v_el.text)
                            val = shared_strings[idx] if idx < len(shared_strings) else ""
                        else:
                            val = v_el.text
                row_vals[col_idx] = val.strip()
            if row_vals:
                max_c = max(row_vals.keys())
                all_rows.append([row_vals.get(i, "") for i in range(max_c + 1)])

        if not all_rows:
            return [], []

        headers = [h.strip().rstrip(",;:").strip().lower().lstrip("﻿") for h in all_rows[0] if h.strip()]
        raw_headers = [h.strip().rstrip(",;:").strip().lower().lstrip("﻿") for h in all_rows[0]]
        dict_rows = []
        for r in all_rows[1:]:
            if not any(c.strip() for c in r):
                continue
            d = {}
            for idx, h in enumerate(raw_headers):
                if h:
                    d[h] = r[idx].strip() if idx < len(r) else ""
            dict_rows.append(d)
        return headers, dict_rows


def _parse_csv_rows_with_headers(content: bytes) -> tuple[List[str], List[dict]]:
    """Decode CSV bytes using common encodings and return (headers, normalized lower-key dicts)."""
    decoded = None
    for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            decoded = content.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if decoded is None:
        decoded = content.decode("utf-8", errors="replace")

    lines = decoded.splitlines()
    if not lines:
        return [], []

    first_line = lines[0]
    delimiter = ";" if first_line.count(";") > first_line.count(",") else ","

    reader = csv.DictReader(io.StringIO(decoded), delimiter=delimiter)
    headers = [h.strip().rstrip(",;:").strip().lower().lstrip("﻿") for h in (reader.fieldnames or []) if h and h.strip()]
    normalized = []
    for row in reader:
        clean_row = {}
        for k, v in row.items():
            if k is not None:
                clean_key = k.strip().rstrip(",;:").strip().lower().lstrip("﻿")
                clean_row[clean_key] = (v or "").strip()
        if any(clean_row.values()):
            normalized.append(clean_row)
    return headers, normalized


def _parse_spreadsheet(filename: str, content: bytes) -> tuple[List[str], List[dict]]:
    if filename.lower().endswith(".xlsx"):
        return _parse_xlsx_rows(content)
    return _parse_csv_rows_with_headers(content)


@router.post("/students/sync-roster")
@router.post("/students/sync-csv")
async def sync_student_roster(
    request: Request,
    file: Optional[UploadFile] = File(None),
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.SUPER_ADMIN, RoleEnum.STANDARD_ADMIN]))
):
    filename = None
    content = None

    if file and file.filename:
        filename = file.filename
        content = await file.read()
    elif os.path.exists(STUDENT_EXCEL_PATH):
        filename = STUDENT_EXCEL_PATH
        with open(STUDENT_EXCEL_PATH, "rb") as f:
            content = f.read()
    else:
        err = urllib.parse.quote("Please select a valid Excel (.xlsx) or CSV roster file to upload.")
        return RedirectResponse(url=f"/admin/students?error={err}", status_code=status.HTTP_302_FOUND)

    try:
        headers, rows = _parse_spreadsheet(filename, content)
        if not headers:
            err = urllib.parse.quote("The spreadsheet is empty or missing headers.")
            return RedirectResponse(url=f"/admin/students?error={err}", status_code=status.HTTP_302_FOUND)

        if not rows:
            return RedirectResponse(url="/admin/students?synced=0", status_code=status.HTTP_302_FOUND)

        count = 0
        for row in rows:
            s_id = (
                row.get("student roll id") or row.get("student id") or row.get("roll id") or row.get("id") or row.get("student_id") or ""
            ).strip()
            name = (
                row.get("student full name") or row.get("full name") or row.get("name") or row.get("student name") or ""
            ).strip()
            grade = (row.get("grade level") or row.get("grade") or "Grade 11").strip()
            email = (row.get("email address") or row.get("email") or "").strip().lower()
            if not email and s_id:
                email = f"{s_id.lower().replace('/', '_').replace(' ', '')}@student.university.edu"
            dept = (row.get("department") or "General Academics").strip()
            course_code = (row.get("course code") or "").strip()
            sec_raw = (row.get("section") or "").strip()

            normalized_section = None
            if sec_raw:
                sec_clean = sec_raw.lower().replace("section", "").strip()
                if sec_clean.isdigit() and 1 <= int(sec_clean) <= 10:
                    normalized_section = f"Section {int(sec_clean)}"

            if not s_id or not name:
                continue

            try:
                existing_student = db.query(User).filter(
                    (func.lower(User.student_id_number) == s_id.lower()) |
                    (func.lower(User.email) == email.lower())
                ).first()

                if existing_student:
                    if normalized_section and not existing_student.section:
                        existing_student.section = normalized_section
                        upsert_role_table_from_user(db, existing_student, commit=True)
                    continue

                new_student = User(
                    email=email,
                    password_hash=None,
                    full_name=name,
                    role=RoleEnum.STUDENT,
                    department=dept,
                    student_id_number=s_id,
                    grade_level=grade,
                    section=normalized_section,
                    activation_status="Pending",
                    is_active=True
                )
                db.add(new_student)
                db.flush()
                upsert_role_table_from_user(db, new_student, commit=True)
                target_student = new_student
                try:
                    from app.email_service import send_welcome_email
                    send_welcome_email(new_student.email, new_student.full_name, "Student")
                except Exception:
                    pass

                grade_courses = db.query(Course).filter(Course.grade_level == target_student.grade_level).all()
                for gc in grade_courses:
                    has_enr = db.query(Enrollment).filter(
                        Enrollment.student_id == target_student.id,
                        Enrollment.course_id == gc.id
                    ).first()
                    if not has_enr:
                        db.add(Enrollment(student_id=target_student.id, course_id=gc.id))

                if course_code:
                    c = db.query(Course).filter(Course.code == course_code.upper()).first()
                    if c:
                        has_enr = db.query(Enrollment).filter(
                            Enrollment.student_id == target_student.id,
                            Enrollment.course_id == c.id
                        ).first()
                        if not has_enr:
                            db.add(Enrollment(student_id=target_student.id, course_id=c.id))
                db.commit()
                count += 1
            except Exception:
                db.rollback()
                continue

        log_audit(
            db, "ROSTER_SYNCED", user=user, request=request,
            target_type="system", target_id=None,
            details={"entity": "students", "count": count}
        )

        return RedirectResponse(url=f"/admin/students?synced={count}", status_code=status.HTTP_302_FOUND)
    except Exception as e:
        db.rollback()
        err = urllib.parse.quote(f"Upload Error: {str(e)[:160]}")
        return RedirectResponse(url=f"/admin/students?error={err}", status_code=status.HTTP_302_FOUND)


@router.post("/faculty/sync-csv")
async def sync_faculty_csv(
    request: Request,
    file: Optional[UploadFile] = File(None),
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.SUPER_ADMIN, RoleEnum.STANDARD_ADMIN]))
):
    filename = None
    content = None

    if file and file.filename:
        filename = file.filename
        ext = filename.lower()
        if not (ext.endswith(".xlsx") or ext.endswith(".csv")):
            err = urllib.parse.quote("Unsupported file format. Please upload an Excel (.xlsx) or CSV (.csv) file.")
            return RedirectResponse(url=f"/admin/faculty?error={err}", status_code=status.HTTP_302_FOUND)
        content = await file.read()
    elif os.path.exists(FACULTY_EXCEL_PATH):
        filename = FACULTY_EXCEL_PATH
        with open(FACULTY_EXCEL_PATH, "rb") as f:
            content = f.read()
    else:
        err = urllib.parse.quote("Please select a valid Excel (.xlsx) or CSV file to upload.")
        return RedirectResponse(url=f"/admin/faculty?error={err}", status_code=status.HTTP_302_FOUND)

    try:
        headers, rows = _parse_spreadsheet(filename, content)
        if not headers:
            err = urllib.parse.quote("The spreadsheet is empty or missing headers.")
            return RedirectResponse(url=f"/admin/faculty?error={err}", status_code=status.HTTP_302_FOUND)

        allowed_cols = {"faculty name", "faculty id", "email address", "role privilege"}
        required_cols = {"faculty name", "faculty id", "role privilege"}
        actual_cols = set(headers)

        if not required_cols.issubset(actual_cols) or not actual_cols.issubset(allowed_cols):
            err = urllib.parse.quote(
                "Invalid columns! The file must contain ONLY: Faculty Name, Faculty ID, Email Address (optional), and Role Privilege."
            )
            return RedirectResponse(url=f"/admin/faculty?error={err}", status_code=status.HTTP_302_FOUND)

        if not rows:
            return RedirectResponse(url="/admin/faculty?synced=0", status_code=status.HTTP_302_FOUND)

        count = 0
        default_dept = user.department if (user.role == RoleEnum.STANDARD_ADMIN and user.department) else "General Faculty"

        for row in rows:
            name = row.get("faculty name", "").strip()
            f_id = row.get("faculty id", "").strip()
            email = row.get("email address", "").strip().lower()
            role_raw = row.get("role privilege", "").strip().upper()
            dept_raw = (row.get("department") or "").strip()
            sec_raw = (row.get("section") or row.get("sections") or "").strip()
            grade_raw = (row.get("grade level") or row.get("grade") or "").strip()
            subj_raw = (row.get("subject") or row.get("subjects") or "").strip()

            if not name or not f_id or not role_raw:
                continue

            if "ADMIN" in role_raw:
                role_enum = RoleEnum.STANDARD_ADMIN
            elif "TEACH" in role_raw:
                role_enum = RoleEnum.TEACHER
            else:
                continue

            normalized_section = None
            if role_enum == RoleEnum.TEACHER and sec_raw:
                sec_parts = []
                for p in sec_raw.split(","):
                    p = p.strip()
                    if not p:
                        continue
                    if p.isdigit():
                        sec_parts.append(f"Section {p}")
                    elif not p.lower().startswith("section"):
                        sec_parts.append(f"Section {p}")
                    else:
                        sec_parts.append(p.title())
                normalized_section = ", ".join(sec_parts) if sec_parts else None

            if not email:
                safe_slug = re.sub(r'[^a-z0-9]', '_', f_id.lower())
                email = f"{safe_slug}@pending.local"

            try:
                conditions = [func.lower(User.faculty_id) == f_id.lower()]
                if email and not email.endswith("@pending.local"):
                    conditions.append(func.lower(User.email) == email.lower())
                existing = db.query(User).filter(or_(*conditions)).first()

                if existing:
                    if role_enum == RoleEnum.TEACHER:
                        if dept_raw:
                            existing.department = dept_raw
                        if normalized_section:
                            existing.section = normalized_section
                        if grade_raw:
                            existing.grade_level = grade_raw
                        if subj_raw:
                            existing.subject = subj_raw
                        upsert_role_table_from_user(db, existing, commit=True)
                    continue

                new_f = User(
                    email=email,
                    full_name=name,
                    role=role_enum,
                    faculty_id=f_id,
                    department=dept_raw if (role_enum == RoleEnum.TEACHER and dept_raw) else default_dept,
                    section=normalized_section if role_enum == RoleEnum.TEACHER else None,
                    grade_level=grade_raw if (role_enum == RoleEnum.TEACHER and grade_raw) else None,
                    subject=subj_raw if (role_enum == RoleEnum.TEACHER and subj_raw) else None,
                    activation_status="Pending",
                    is_active=True
                )
                db.add(new_f)
                db.flush()
                upsert_role_table_from_user(db, new_f, commit=True)
                count += 1
                try:
                    from app.email_service import send_welcome_email
                    send_welcome_email(new_f.email, new_f.full_name, role_enum.value.replace("_", " ").title())
                except Exception:
                    pass
            except Exception:
                db.rollback()
                continue

        log_audit(
            db, "ROSTER_SYNCED", user=user, request=request,
            target_type="system", target_id=None,
            details={"entity": "faculty", "count": count}
        )

        return RedirectResponse(url=f"/admin/faculty?synced={count}", status_code=status.HTTP_302_FOUND)
    except Exception as e:
        db.rollback()
        err = urllib.parse.quote(f"Upload Error: {str(e)[:160]}")
        return RedirectResponse(url=f"/admin/faculty?error={err}", status_code=status.HTTP_302_FOUND)


# -------------------------------------------------------------
# Admin Profile & Announcements
# -------------------------------------------------------------
@router.post("/profile/update")
def update_admin_profile(
    request: Request,
    full_name: str = Form(...),
    email: str = Form(...),
    current_password: Optional[str] = Form(None),
    new_password: Optional[str] = Form(None),
    confirm_new_password: Optional[str] = Form(None),
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.SUPER_ADMIN, RoleEnum.STANDARD_ADMIN]))
):
    clean_name = full_name.strip()
    clean_email = email.strip().lower()

    if not clean_name:
        return RedirectResponse(url="/admin/dashboard?profile_error=Name+cannot+be+empty", status_code=status.HTTP_302_FOUND)

    if clean_email != user.email:
        conflict = db.query(User).filter(User.email == clean_email, User.id != user.id).first()
        if conflict:
            return RedirectResponse(url="/admin/dashboard?profile_error=Email+already+in+use+by+another+account", status_code=status.HTTP_302_FOUND)
        user.email = clean_email

    user.full_name = clean_name

    if new_password and new_password.strip():
        if user.password_hash and current_password:
            if not verify_password(current_password, user.password_hash):
                return RedirectResponse(url="/admin/dashboard?profile_error=Current+password+is+incorrect", status_code=status.HTTP_302_FOUND)

        if new_password != confirm_new_password:
            return RedirectResponse(url="/admin/dashboard?profile_error=New+passwords+do+not+match", status_code=status.HTTP_302_FOUND)

        is_strong, msg = validate_strong_password(new_password)
        if not is_strong:
            return RedirectResponse(url=f"/admin/dashboard?profile_error={msg}", status_code=status.HTTP_302_FOUND)

        user.password_hash = hash_password(new_password)
        user.activation_status = "Active & Set"

    upsert_role_table_from_user(db, user, commit=True)
    log_audit(
        db, "PROFILE_UPDATED", user=user, request=request,
        target_type="user", target_id=str(user.id),
        details={"fields_updated": ["full_name", "email"]}
    )

    try:
        from app.email_service import send_account_activity_email
        send_account_activity_email(
            user.email,
            user.full_name,
            "Admin Profile Updated",
            "Your administrator account profile (name, email, or password) was recently updated."
        )
    except Exception:
        pass
    return RedirectResponse(url="/admin/dashboard?profile_updated=1", status_code=status.HTTP_302_FOUND)


@router.get("/announcements", response_class=HTMLResponse)
def announcements_page(
    request: Request,
    created: Optional[int] = None,
    emailed: Optional[int] = None,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.SUPER_ADMIN, RoleEnum.STANDARD_ADMIN]))
):
    query = db.query(Announcement)
    if user.role == RoleEnum.STANDARD_ADMIN:
        query = query.filter(Announcement.sender_id == user.id)
    announcements_list = query.order_by(Announcement.created_at.desc()).all()

    return templates.TemplateResponse(
        request=request,
        name="admin/announcements.html",
        context={
            "user": user,
            "announcements": announcements_list,
            "created": created,
            "emailed": emailed
        }
    )


@router.post("/announcements/create")
def create_announcement(
    request: Request,
    title: str = Form(...),
    target_role: str = Form(...),
    message: Optional[str] = Form(""),
    sched_date: List[str] = Form([]),
    sched_time: List[str] = Form([]),
    sched_subject: List[str] = Form([]),
    sched_grade: List[str] = Form([]),
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.SUPER_ADMIN, RoleEnum.STANDARD_ADMIN]))
):
    parts = []
    if message and message.strip():
        escaped_msg = html_lib.escape(message.strip()).replace("\n", "<br>")
        parts.append(f"<div>{escaped_msg}</div>")

    sched_rows = []
    max_len = max(len(sched_date), len(sched_time), len(sched_subject), len(sched_grade), 0)
    for i in range(max_len):
        d = html_lib.escape((sched_date[i] if i < len(sched_date) else "").strip())
        t = html_lib.escape((sched_time[i] if i < len(sched_time) else "").strip())
        s = html_lib.escape((sched_subject[i] if i < len(sched_subject) else "").strip())
        g = html_lib.escape((sched_grade[i] if i < len(sched_grade) else "").strip())
        if d or t or s or g:
            sched_rows.append(
                f"<tr>"
                f"<td style='padding:6px 10px;border:1px solid #cbd5e1;'>{d}</td>"
                f"<td style='padding:6px 10px;border:1px solid #cbd5e1;'>{t}</td>"
                f"<td style='padding:6px 10px;border:1px solid #cbd5e1;font-weight:bold;'>{s}</td>"
                f"<td style='padding:6px 10px;border:1px solid #cbd5e1;'>{g}</td>"
                f"</tr>"
            )

    if sched_rows:
        table_html = (
            "<div style='margin-top:10px;overflow-x:auto;'>"
            "<div style='font-weight:bold;font-size:12px;text-transform:uppercase;margin-bottom:6px;color:#93c5fd;'>Examination Schedule</div>"
            "<table style='width:100%;border-collapse:collapse;font-size:12px;background:#fff;color:#1e293b;'>"
            "<thead><tr style='background:#1e1b4b;color:#fff;text-align:left;'>"
            "<th style='padding:6px 10px;border:1px solid #1e1b4b;'>Date</th>"
            "<th style='padding:6px 10px;border:1px solid #1e1b4b;'>Time</th>"
            "<th style='padding:6px 10px;border:1px solid #1e1b4b;'>Subject</th>"
            "<th style='padding:6px 10px;border:1px solid #1e1b4b;'>Grade Level</th>"
            "</tr></thead>"
            f"<tbody>{''.join(sched_rows)}</tbody>"
            "</table></div>"
        )
        parts.append(table_html)

    final_message = "".join(parts) if parts else "No details provided."

    ann = Announcement(
        sender_id=user.id,
        target_role=target_role,
        title=title.strip(),
        message=final_message
    )
    db.add(ann)
    db.commit()
    log_audit(
        db, "ANNOUNCEMENT_CREATED", user=user, request=request,
        target_type="announcement", target_id=str(ann.id),
        details={"title": ann.title, "target_role": ann.target_role}
    )

    recipients_query = db.query(User).filter(User.is_active == True)
    if target_role != "ALL":
        try:
            target_enum = RoleEnum[target_role]
            recipients_query = recipients_query.filter(User.role == target_enum)
        except KeyError:
            pass

    active_recipients = recipients_query.all()
    emails = list({
        u.email.strip() for u in active_recipients
        if u.email and "@" in u.email and not u.email.endswith("@pending.local")
    })
    if emails:
        broadcast_announcement_email(emails, html_lib.escape(title.strip()), final_message)

    return RedirectResponse(url=f"/admin/announcements?created=1&emailed={len(emails)}", status_code=status.HTTP_302_FOUND)


@router.post("/announcements/{ann_id}/delete")
def delete_announcement(
    ann_id: str,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.SUPER_ADMIN, RoleEnum.STANDARD_ADMIN]))
):
    ann = db.query(Announcement).filter(Announcement.id == ann_id).first()
    if ann:
        if user.role == RoleEnum.STANDARD_ADMIN and ann.sender_id != user.id:
            raise HTTPException(status_code=403, detail="Unauthorized to delete this announcement.")
        deleted_title = ann.title
        db.delete(ann)
        db.commit()
        log_audit(
            db, "ANNOUNCEMENT_DELETED", user=user, request=request,
            target_type="announcement", target_id=ann_id,
            details={"title": deleted_title}
        )

    return RedirectResponse(url="/admin/announcements", status_code=status.HTTP_302_FOUND)


# -------------------------------------------------------------
# Live Supervision, Broadcast & About
# -------------------------------------------------------------
@router.post("/sessions/{session_id}/terminate")
async def terminate_cheating_session(
    session_id: str,
    request: Request,
    reason: Optional[str] = Form("Disqualified for academic integrity violation"),
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.SUPER_ADMIN, RoleEnum.STANDARD_ADMIN]))
):
    session = db.query(ExamSession).filter(ExamSession.id == session_id).first()
    if not session:
        raise HTTPException(status_code=404, detail="Session not found.")

    if user.role == RoleEnum.STANDARD_ADMIN and session.exam.course.department != user.department:
        raise HTTPException(status_code=403, detail="Permission denied to access this session.")

    now = datetime.utcnow()
    now_str = now.strftime("%H:%M:%S")
    session.status = SessionStatusEnum.TIMED_OUT
    session.submitted_at = now
    session.is_flagged = True
    session.total_score = 0.0
    session.is_passed = False
    log_entry = f"[{now_str}] TERMINATED: Proctor ({user.full_name}) terminated exam session. Reason: {reason}"
    session.violation_log = (session.violation_log + "\n" if session.violation_log else "") + log_entry
    db.commit()
    log_audit(
        db, "SESSION_TERMINATED", user=user, request=request,
        target_type="exam_session", target_id=session_id,
        details={"reason": reason, "student": session.student.full_name if session.student else "unknown"}
    )

    await ws_manager.send_to_student(session_id, {
        "type": "session_terminated",
        "reason": reason,
        "message": f"Examination Disqualified: Supervisor {user.full_name} has terminated your session. Reason: {reason}"
    })
    await ws_manager.broadcast_to_proctors({
        "type": "student_terminated",
        "session_id": session_id,
        "student_name": session.student.full_name,
        "student_id": session.student.student_id_number or session.student.email,
        "reason": reason,
        "timestamp": now_str
    })

    return RedirectResponse(url="/supervise?exam_id=" + session.exam_id, status_code=status.HTTP_303_SEE_OTHER)


@router.post("/broadcast")
async def proctor_live_broadcast(
    request: Request,
    message: str = Form(...),
    exam_id: Optional[str] = Form(None),
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.SUPER_ADMIN, RoleEnum.STANDARD_ADMIN]))
):
    msg_text = message.strip()
    if not msg_text:
        raise HTTPException(status_code=400, detail="Announcement message cannot be empty.")

    now = datetime.utcnow()
    now_str = now.strftime("%H:%M:%S")
    log_audit(
        db, "BROADCAST_SENT", user=user, request=request,
        target_type="exam", target_id=exam_id,
        details={"message": msg_text}
    )

    sessions_query = db.query(ExamSession).filter(ExamSession.status == SessionStatusEnum.IN_PROGRESS)
    if exam_id:
        sessions_query = sessions_query.filter(ExamSession.exam_id == exam_id)
    active_sessions = sessions_query.all()

    for s in active_sessions:
        log_line = f"[{now_str}] PROCTOR ANNOUNCEMENT ({user.full_name}): {msg_text}"
        s.violation_log = (s.violation_log + "\n" if s.violation_log else "") + log_line
    db.commit()

    payload = {
        "type": "proctor_announcement",
        "message": msg_text,
        "sender": user.full_name,
        "timestamp": now_str,
        "exam_id": exam_id
    }
    await ws_manager.broadcast_to_students(payload, exam_id=exam_id)
    await ws_manager.broadcast_to_proctors(payload)

    return RedirectResponse(
        url="/supervise" + (f"?exam_id={exam_id}&broadcast_sent=1" if exam_id else "?broadcast_sent=1"),
        status_code=status.HTTP_303_SEE_OTHER
    )


@router.get("/about", response_class=HTMLResponse)
def about_us_page(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user)
):
    if not user:
        return RedirectResponse(url="/auth/login", status_code=status.HTTP_302_FOUND)

    return templates.TemplateResponse(
        request=request,
        name="admin/about.html",
        context={"user": user}
    )


# -------------------------------------------------------------
# Main Roster & Privilege Management (SUPER_ADMIN)
# -------------------------------------------------------------
def _default_academic_year(dt: Optional[datetime] = None) -> str:
    now = dt or datetime.utcnow()
    return f"{now.year}/{now.year + 1}" if now.month >= 9 else f"{now.year - 1}/{now.year}"


def _build_default_analytics(sessions: List[ExamSession], cutoff: float = 50.0) -> dict:
    scores = [float(s.total_score) for s in sessions if s.total_score is not None]
    pass_count = sum(1 for sc in scores if sc >= cutoff)
    fail_count = sum(1 for sc in scores if sc < cutoff)
    class_avg = round(sum(scores) / len(scores), 2) if scores else 0.0
    highest = round(max(scores), 2) if scores else 0.0
    lowest = round(min(scores), 2) if scores else 0.0

    brackets = [
        ("90 – 100", 90.0, 100.0),
        ("80 – 89.99", 80.0, 89.99),
        ("70 – 79.99", 70.0, 79.99),
        ("60 – 69.99", 60.0, 69.99),
        ("50 – 59.99", 50.0, 59.99),
        ("Below 50", -1e9, 49.99),
    ]
    grade_distribution = []
    for label, lo, hi in brackets:
        cnt = sum(1 for sc in scores if lo <= sc <= hi)
        grade_distribution.append({"label": label, "count": cnt})

    return {
        "pass_count": pass_count,
        "fail_count": fail_count,
        "class_average": class_avg,
        "highest_score": highest,
        "lowest_score": lowest,
        "subject_stats": [],
        "grade_distribution": grade_distribution,
    }


@router.get("/roster", response_class=HTMLResponse)
def main_roster_page(
    request: Request,
    search: Optional[str] = None,
    tab: Optional[str] = None,
    view: Optional[str] = None,
    searched: Optional[int] = None,
    roster_date: Optional[str] = None,
    academic_year: Optional[str] = None,
    semester: Optional[str] = None,
    grade_level: Optional[str] = None,
    section: Optional[str] = None,
    cut_off_point: Optional[float] = None,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.SUPER_ADMIN, RoleEnum.STANDARD_ADMIN]))
):
    faculty_list, students_list = _scoped_people(db, user, search=search)
    teachers_only = [f for f in faculty_list if getattr(f, "role", None) == RoleEnum.TEACHER or isinstance(f, TeacherAccount)]
    admins_only = [f for f in faculty_list if getattr(f, "role", None) != RoleEnum.TEACHER and not isinstance(f, TeacherAccount)]

    exam_sessions = db.query(ExamSession).order_by(ExamSession.started_at.desc()).limit(100).all()

    now_utc = datetime.utcnow()
    selected_date = roster_date or now_utc.strftime("%Y-%m-%d")
    selected_ay = (academic_year or "").strip() or _default_academic_year(now_utc)
    selected_sem = (semester or "").strip() or SEMESTER_CHOICES[0]
    selected_grade = (grade_level or "").strip() or GRADES_LIST[0]
    selected_section = (section or "").strip() or SECTIONS_LIST[0]
    selected_cutoff = float(cut_off_point) if cut_off_point is not None else 50.0

    # Build available teacher subject rosters from teacher accounts & courses if searched
    available_teacher_rosters = []
    if searched:
        courses_q = db.query(Course)
        if selected_grade:
            courses_q = courses_q.filter(Course.grade_level == selected_grade)
        matching_courses = courses_q.order_by(Course.title.asc()).all()
        seen_subjects = set()
        for c in matching_courses:
            subj_name = (c.title or "").strip()
            if not subj_name or subj_name in seen_subjects:
                continue
            seen_subjects.add(subj_name)
            instructor = db.query(User).filter(User.id == c.instructor_id).first() if c.instructor_id else None
            student_cnt = db.query(Enrollment).filter(Enrollment.course_id == c.id).count()
            available_teacher_rosters.append({
                "subject": subj_name,
                "teacher_name": instructor.full_name if instructor else "Unassigned",
                "student_count": student_cnt,
            })

    analytics = _build_default_analytics(exam_sessions, cutoff=selected_cutoff)

    return templates.TemplateResponse(
        request=request,
        name="admin/roster.html",
        context={
            "user": user,
            "students_list": students_list,
            "teachers_list": teachers_only,
            "admins_list": admins_only,
            "exam_sessions": exam_sessions,
            "search_query": search or "",
            "active_tab": tab or "students",
            "initial_view": view or "home",
            "searched_flag": bool(searched),
            "roster_date": selected_date,
            "academic_year": selected_ay,
            "semester": selected_sem,
            "semester_choices": SEMESTER_CHOICES,
            "grade_choices": GRADES_LIST,
            "grade_level": selected_grade,
            "section_choices": SECTIONS_LIST,
            "section": selected_section,
            "cut_off_point": selected_cutoff,
            "available_teacher_rosters": available_teacher_rosters,
            "included_subjects": [],
            "all_admin_rosters": [],
            "active_admin_roster": None,
            "rows": [],
            "analytics": analytics,
        }
    )


@router.get("/roster/export")
def export_main_roster(
    kind: str = "students",
    fmt: str = "csv",
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.SUPER_ADMIN, RoleEnum.STANDARD_ADMIN]))
):
    faculty_list, students_list = _scoped_people(db, user)
    kind_norm = (kind or "students").lower()
    fmt_norm = (fmt or "csv").lower()

    if kind_norm == "faculty":
        headers = ["Faculty ID", "Full Name", "Email", "Role", "Department", "Subject", "Grade Level", "Status"]
        rows = [
            [
                f.faculty_id or "",
                f.full_name or "",
                f.email or "",
                f.role.value if hasattr(f.role, "value") else str(f.role),
                f.department or "",
                f.subject or "",
                f.grade_level or "",
                "Active" if f.is_active else "Inactive",
            ]
            for f in faculty_list
        ]
        base_name = "faculty_roster"
    elif kind_norm == "exam_results":
        headers = ["Student Name", "Student ID", "Exam", "Status", "Score (%)", "Passed", "Submitted At"]
        sessions = db.query(ExamSession).order_by(ExamSession.started_at.desc()).limit(500).all()
        rows = [
            [
                s.student.full_name if s.student else "",
                (s.student.student_id_number or s.student.email) if s.student else "",
                s.exam.title if s.exam else "",
                s.status.value if hasattr(s.status, "value") else str(s.status),
                s.total_score if s.total_score is not None else "",
                "Yes" if s.is_passed else "No",
                s.submitted_at.strftime("%Y-%m-%d %H:%M") if s.submitted_at else "",
            ]
            for s in sessions
        ]
        base_name = "exam_results_roster"
    else:
        headers = ["Student ID", "Full Name", "Email", "Grade Level", "Department", "Status"]
        rows = [
            [
                s.student_id_number or "",
                s.full_name or "",
                s.email or "",
                s.grade_level or "",
                s.department or "",
                "Active" if s.is_active else "Inactive",
            ]
            for s in students_list
        ]
        base_name = "student_roster"

    if fmt_norm == "csv":
        out = io.StringIO()
        writer = csv.writer(out)
        writer.writerow(headers)
        writer.writerows(rows)
        return Response(
            content=out.getvalue(),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{base_name}.csv"'}
        )

    if fmt_norm == "xlsx":
        try:
            import openpyxl
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = base_name[:31]
            ws.append(headers)
            for r in rows:
                ws.append(r)
            buf = io.BytesIO()
            wb.save(buf)
            return Response(
                content=buf.getvalue(),
                media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                headers={"Content-Disposition": f'attachment; filename="{base_name}.xlsx"'}
            )
        except Exception:
            out = io.StringIO()
            writer = csv.writer(out)
            writer.writerow(headers)
            writer.writerows(rows)
            return Response(
                content=out.getvalue(),
                media_type="text/csv; charset=utf-8",
                headers={"Content-Disposition": f'attachment; filename="{base_name}.csv"'}
            )

    def _pdf_esc(val: str) -> str:
        return str(val).replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")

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

        headers = [h.strip().rstrip(",;:").strip().lower().lstrip("\ufeff") for h in all_rows[0] if h.strip()]
        raw_headers = [h.strip().rstrip(",;:").strip().lower().lstrip("\ufeff") for h in all_rows[0]]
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
    headers = [h.strip().rstrip(",;:").strip().lower().lstrip("\ufeff") for h in (reader.fieldnames or []) if h and h.strip()]
    normalized = []
    for row in reader:
        clean_row = {}
        for k, v in row.items():
            if k is not None:
                clean_key = k.strip().rstrip(",;:").strip().lower().lstrip("\ufeff")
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

    broadcast_payload = {
        "type": "proctor_announcement",
        "sender": user.full_name,
        "sender_role": user.role.value,
        "message": msg_text,
        "exam_id": exam_id or "all",
        "timestamp": datetime.utcnow().strftime("%H:%M:%S")
    }
    await ws_manager.broadcast_to_students(broadcast_payload, exam_id=exam_id if exam_id else None)
    await ws_manager.broadcast_to_proctors({
        "type": "announcement_sent",
        "message": msg_text,
        "sender": user.full_name,
        "timestamp": datetime.utcnow().strftime("%H:%M:%S")
    })

    referer = request.headers.get("referer", "/supervise")
    return RedirectResponse(url=referer, status_code=status.HTTP_303_SEE_OTHER)


@router.post("/sessions/{session_id}/reset")
def reset_student_exam_session(
    session_id: str,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.SUPER_ADMIN, RoleEnum.STANDARD_ADMIN]))
):
    session = db.query(ExamSession).filter(ExamSession.id == session_id).first()
    if not session:
        raise HTTPException(status_code=404, detail="Session not found.")

    if user.role == RoleEnum.STANDARD_ADMIN and session.exam.course.department != user.department:
        raise HTTPException(status_code=403, detail="Permission denied to access this session.")

    exam_id = session.exam_id
    student_id_val = session.student_id
    db.delete(session)
    db.commit()
    log_audit(
        db, "SESSION_RESET", user=user, request=request,
        target_type="exam_session", target_id=session_id,
        details={"exam_id": exam_id, "student_id": student_id_val}
    )

    return RedirectResponse(url="/supervise?exam_id=" + exam_id, status_code=status.HTTP_303_SEE_OTHER)


@router.get("/about", response_class=HTMLResponse)
def about_us_page(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.SUPER_ADMIN, RoleEnum.STANDARD_ADMIN, RoleEnum.TEACHER]))
):
    return templates.TemplateResponse(
        request=request,
        name="admin/about.html",
        context={"user": user}
    )


# -------------------------------------------------------------
# System Admin (SUPER_ADMIN) Only: Audit Trail & Exports
# -------------------------------------------------------------
def _resolve_admin_format(fmt: Optional[str]) -> str:
    val = (fmt or "csv").strip().lower()
    if val in {"excel", "xls", "xlsx"}:
        return "xlsx"
    if val in {"word", "doc", "docx"}:
        return "docx"
    if val in {"pdf"}:
        return "pdf"
    return "csv"


def _clean_role_str(raw_role) -> str:
    if raw_role is None:
        return "ANON"
    val = getattr(raw_role, "value", raw_role)
    return str(val).replace("RoleEnum.", "").strip().upper() or "ANON"


def _safe_cell(val) -> str:
    if val is None:
        return ""
    text_val = str(val)
    if text_val.startswith(("=", "+", "-", "@", "\t", "\r")):
        return "'" + text_val
    return text_val


def _filter_audit_query(
    db: Session,
    role: Optional[str],
    action: Optional[str],
    q: Optional[str],
    date_from: Optional[str],
    date_to: Optional[str],
):
    query = db.query(AuditLog)
    if role and role.strip():
        target_role = _clean_role_str(role)
        query = query.filter(
            (AuditLog.actor_role == target_role) |
            (AuditLog.actor_role == f"RoleEnum.{target_role}")
        )
    if action and action.strip():
        query = query.filter(AuditLog.action.ilike(f"%{action.strip()}%"))
    if q and q.strip():
        term = f"%{q.strip()}%"
        query = query.filter(
            (AuditLog.actor_label.ilike(term)) |
            (AuditLog.actor_role.ilike(term)) |
            (AuditLog.action.ilike(term)) |
            (AuditLog.target_type.ilike(term)) |
            (AuditLog.target_id.ilike(term)) |
            (AuditLog.details.ilike(term)) |
            (AuditLog.ip_address.ilike(term))
        )
    if date_from and date_from.strip():
        try:
            dt_from = datetime.strptime(date_from.strip(), "%Y-%m-%d")
            query = query.filter(AuditLog.created_at >= dt_from)
        except ValueError:
            pass
    if date_to and date_to.strip():
        try:
            dt_to = datetime.strptime(date_to.strip(), "%Y-%m-%d")
            query = query.filter(AuditLog.created_at <= dt_to.replace(hour=23, minute=59, second=59))
        except ValueError:
            pass
    return query


def _admin_csv_response(headers: List[str], rows: List[List[str]], filename: str) -> Response:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(headers)
    for row in rows:
        writer.writerow(row)
    return Response(
        content=buf.getvalue().encode("utf-8-sig"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


def _admin_xlsx_response(headers: List[str], rows: List[List[str]], filename: str) -> Response:
    try:
        import openpyxl
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "System Audit Trail"
        ws.append(headers)
        for r in rows:
            ws.append(r)
        buf = io.BytesIO()
        wb.save(buf)
        return Response(
            content=buf.getvalue(),
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )
    except Exception:
        csv_name = filename.rsplit(".", 1)[0] + ".csv"
        return _admin_csv_response(headers, rows, csv_name)


def _admin_docx_response(headers: List[str], rows: List[List[str]], filename: str) -> Response:
    try:
        import docx
        doc = docx.Document()
        doc.add_heading("System Audit Trail", level=1)
        table = doc.add_table(rows=1, cols=len(headers))
        for idx, h in enumerate(headers):
            table.rows[0].cells[idx].text = str(h)
        for r in rows:
            cells = table.add_row().cells
            for idx, val in enumerate(r):
                cells[idx].text = str(val)
        buf = io.BytesIO()
        doc.save(buf)
        return Response(
            content=buf.getvalue(),
            media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )
    except Exception:
        csv_name = filename.rsplit(".", 1)[0] + ".csv"
        return _admin_csv_response(headers, rows, csv_name)


def _admin_pdf_response(headers: List[str], rows: List[List[str]], filename: str) -> Response:
    try:
        from reportlab.lib.pagesizes import letter, landscape
        from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph
        from reportlab.lib import colors
        from reportlab.lib.styles import getSampleStyleSheet

        buf = io.BytesIO()
        doc = SimpleDocTemplate(buf, pagesize=landscape(letter))
        styles = getSampleStyleSheet()
        elements = [Paragraph("System Audit Trail", styles["Heading1"])]
        data = [headers] + [[str(c) for c in r] for r in rows]
        tbl = Table(data, repeatRows=1)
        tbl.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1e1b4b")),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
            ("FONTSIZE", (0, 0), (-1, -1), 8),
        ]))
        elements.append(tbl)
        doc.build(elements)
        return Response(
            content=buf.getvalue(),
            media_type="application/pdf",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )
    except Exception:
        csv_name = filename.rsplit(".", 1)[0] + ".csv"
        return _admin_csv_response(headers, rows, csv_name)


def _render_audit_trail_response(
    request: Request,
    db: Session,
    user: User,
    page: int = 1,
    per_page: int = 50,
    role: Optional[str] = "",
    action: Optional[str] = "",
    q: Optional[str] = "",
    date_from: Optional[str] = "",
    date_to: Optional[str] = "",
):
    per_page = max(10, min(per_page, 200))
    page = max(1, page)
    query = _filter_audit_query(db, role, action, q, date_from, date_to)
    total_count = query.count()
    total_pages = max(1, (total_count + per_page - 1) // per_page)
    logs = query.order_by(AuditLog.created_at.desc()).offset((page - 1) * per_page).limit(per_page).all()

    available_actions = [
        str(r[0])
        for r in db.query(AuditLog.action).distinct().order_by(AuditLog.action.asc()).all()
        if r[0]
    ]

    log_audit(
        db, "AUDIT_LOG_VIEWED", user=user, request=request,
        details=f"Viewed audit logs page {page} (filters: role={role or 'ALL'}, action={action or 'ALL'})"
    )

    return templates.TemplateResponse(
        request=request,
        name="admin/audit_logs.html",
        context={
            "user": user,
            "logs": logs,
            "audit_logs": logs,
            "available_actions": available_actions,
            "page": page,
            "per_page": per_page,
            "total_pages": total_pages,
            "total_count": total_count,
            "selected_role": _clean_role_str(role) if role and role.strip() else "",
            "selected_action": action or "",
            "search_query": q or "",
            "date_from": date_from or "",
            "date_to": date_to or "",
        }
    )


@router.get("/audit-trail", response_class=HTMLResponse)
def audit_trail_page(
    request: Request,
    page: int = 1,
    per_page: int = 50,
    role: Optional[str] = "",
    action: Optional[str] = "",
    q: Optional[str] = "",
    date_from: Optional[str] = "",
    date_to: Optional[str] = "",
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.SUPER_ADMIN])),
):
    return _render_audit_trail_response(
        request=request, db=db, user=user,
        page=page, per_page=per_page, role=role, action=action, q=q, date_from=date_from, date_to=date_to
    )


@router.get("/audit-logs", response_class=HTMLResponse)
def view_audit_logs(
    request: Request,
    page: int = 1,
    per_page: int = 50,
    role: Optional[str] = "",
    action: Optional[str] = "",
    q: Optional[str] = "",
    date_from: Optional[str] = "",
    date_to: Optional[str] = "",
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.SUPER_ADMIN])),
):
    return _render_audit_trail_response(
        request=request, db=db, user=user,
        page=page, per_page=per_page, role=role, action=action, q=q, date_from=date_from, date_to=date_to
    )


@router.get("/audit-logs/export")
def export_audit_logs(
    request: Request,
    format: Optional[str] = "csv",
    role: Optional[str] = "",
    action: Optional[str] = "",
    q: Optional[str] = "",
    date_from: Optional[str] = "",
    date_to: Optional[str] = "",
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.SUPER_ADMIN])),
):
    query = _filter_audit_query(db, role, action, q, date_from, date_to)
    logs = query.order_by(AuditLog.created_at.desc()).all()

    fmt = _resolve_admin_format(format)
    headers = ["Timestamp (UTC)", "Actor", "Role", "Action", "Target Type", "Target ID", "Details", "IP Address"]
    rows = [
        [
            l.created_at.strftime("%Y-%m-%d %H:%M:%S") if getattr(l, "created_at", None) else "",
            _safe_cell(getattr(l, "actor_label", "")),
            _safe_cell(_clean_role_str(getattr(l, "actor_role", ""))),
            _safe_cell(getattr(l, "action", "")),
            _safe_cell(getattr(l, "target_type", "")),
            _safe_cell(getattr(l, "target_id", "")),
            _safe_cell(getattr(l, "details", "")),
            _safe_cell(getattr(l, "ip_address", "")),
        ]
        for l in logs
    ]

    filename = f"system_audit_trail.{fmt}"

    log_audit(
        db, "AUDIT_LOG_EXPORTED", user=user, request=request,
        target_type="audit_export", target_id=None,
        details={"format": fmt, "rows": len(rows), "role": role or "ALL", "action": action or "ALL"}
    )

    if fmt == "csv":
        return _admin_csv_response(headers, rows, filename)
    if fmt == "xlsx":
        return _admin_xlsx_response(headers, rows, filename)
    if fmt == "docx":
        return _admin_docx_response(headers, rows, filename)
    return _admin_pdf_response(headers, rows, filename)


# -------------------------------------------------------------
# System Admin (SUPER_ADMIN) Only: User Privilege Management
# -------------------------------------------------------------
def _is_super_admin_role(user: User) -> bool:
    raw_role = getattr(user, "role", "")
    role_val = raw_role.value if hasattr(raw_role, "value") else str(raw_role)
    return role_val.strip().upper() in {"SUPER_ADMIN", "SYSTEM_SUPER_ADMIN"}


def _extract_user_privilege_set(target: User) -> set[str]:
    if _is_super_admin_role(target):
        return {k for k, _ in REQUIRED_PRIVILEGE_SPECS}

    raw_privs = getattr(target, "privileges", None)
    if raw_privs:
        if isinstance(raw_privs, (list, tuple, set)):
            items = [
                (item.value if hasattr(item, "value") else str(item)).strip()
                for item in raw_privs
            ]
        else:
            items = [part.strip() for part in str(raw_privs).split(",") if part.strip()]
        valid_keys = {k for k, _ in REQUIRED_PRIVILEGE_SPECS}
        return {item for item in items if item in valid_keys}

    role_defaults = ROLE_PRIVILEGE_DEFAULTS.get(getattr(target, "role", None), [])
    default_keys = {
        (item.value if hasattr(item, "value") else str(item)).strip()
        for item in role_defaults
    }
    valid_keys = {k for k, _ in REQUIRED_PRIVILEGE_SPECS}
    return {k for k in default_keys if k in valid_keys}


def _persist_user_privileges(target: User, priv_set: set[str]) -> None:
    ordered = [k for k, _ in REQUIRED_PRIVILEGE_SPECS if k in priv_set]
    if hasattr(target, "privileges"):
        target.privileges = ",".join(ordered) if ordered else None


def _get_standard_admin_accounts(db: Session) -> list[AdminAccount]:
    return (
        db.query(AdminAccount)
        .filter(AdminAccount.role == RoleEnum.STANDARD_ADMIN)
        .order_by(AdminAccount.full_name, AdminAccount.email)
        .all()
    )


@router.get("/privileges", response_class=HTMLResponse)
def privilege_management_page(
    request: Request,
    selected_user_id: Optional[str] = None,
    updated: Optional[str] = None,
    error: Optional[str] = None,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.SUPER_ADMIN])),
):
    if not _is_super_admin_role(user):
        raise HTTPException(
            status_code=403,
            detail="You're not allowed to this page, please contact your administrator.",
        )

    standard_admins = _get_standard_admin_accounts(db)
    if not standard_admins:
        target_user = None
    elif selected_user_id:
        target_user = next(
            (a for a in standard_admins if str(a.id) == str(selected_user_id)),
            standard_admins[0],
        )
    else:
        target_user = standard_admins[0]

    active_privs = _extract_user_privilege_set(target_user) if target_user else set()
    privilege_cards = [
        {
            "key": key,
            "label": key.replace("_", " ").title(),
            "description": desc,
            "enabled": key in active_privs,
        }
        for key, desc in REQUIRED_PRIVILEGE_SPECS
    ]

    return templates.TemplateResponse(
        request=request,
        name="admin/privileges.html",
        context={
            "user": user,
            "account_type": "standard_admin",
            "users_list": standard_admins,
            "selected_user": target_user,
            "privilege_cards": privilege_cards,
            "target_is_super_admin": False,
            "updated": updated,
            "error": error,
        },
    )


@router.post("/privileges/update")
def update_user_privileges_route(
    request: Request,
    target_user_id: str = Form(...),
    privileges: List[str] = Form([]),
    action: str = Form("save"),
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.SUPER_ADMIN])),
):
    if not _is_super_admin_role(user):
        raise HTTPException(
            status_code=403,
            detail="You're not allowed to this page, please contact your administrator.",
        )

    standard_admins = _get_standard_admin_accounts(db)
    target_admin = next((a for a in standard_admins if str(a.id) == str(target_user_id)), None)
    if not target_admin:
        err = urllib.parse.quote(
            "Target Standard Admin account not found. Privileges can only be assigned to Standard Admins."
        )
        return RedirectResponse(url=f"/admin/privileges?error={err}", status_code=status.HTTP_302_FOUND)

    if str(target_admin.id) == str(user.id) or getattr(target_admin, "role", None) == RoleEnum.SUPER_ADMIN:
        err = urllib.parse.quote("System (Super) Admin privileges cannot be modified or stripped.")
        return RedirectResponse(
            url=f"/admin/privileges?selected_user_id={target_admin.id}&error={err}",
            status_code=status.HTTP_302_FOUND,
        )

    previous_privs = sorted(_extract_user_privilege_set(target_admin))
    valid_keys = {k for k, _ in REQUIRED_PRIVILEGE_SPECS}

    if action == "reset_default":
        role_defaults = ROLE_PRIVILEGE_DEFAULTS.get(RoleEnum.STANDARD_ADMIN, [])
        new_set = {
            (item.value if hasattr(item, "value") else str(item)).strip()
            for item in role_defaults
        } & valid_keys
    else:
        new_set = {p.strip() for p in privileges if p and p.strip() in valid_keys}

    ordered = [k for k, _ in REQUIRED_PRIVILEGE_SPECS if k in new_set]
    priv_str = ",".join(ordered) if ordered else None
    target_admin.privileges = priv_str

    target_user = upsert_user_from_role_record(db, target_admin, commit=False)
    target_user.privileges = priv_str
    upsert_role_table_from_user(db, target_user, commit=True)

    new_privs = sorted(new_set)
    log_audit(
        db,
        "USER_PRIVILEGES_UPDATED",
        user=user,
        request=request,
        target_type="user",
        target_id=str(target_admin.id),
        details={
            "action": action,
            "target_email": target_admin.email,
            "target_role": "STANDARD_ADMIN",
            "previous_privileges": previous_privs,
            "new_privileges": new_privs,
        },
    )

    msg = urllib.parse.quote(f"Updated privileges for {target_admin.full_name or target_admin.email}.")
    return RedirectResponse(
        url=f"/admin/privileges?selected_user_id={target_admin.id}&updated={msg}",
        status_code=status.HTTP_302_FOUND,
    )
    return RedirectResponse(
        url=f"/admin/privileges?selected_user_id={target.id}&updated={msg}",
        status_code=status.HTTP_302_FOUND,
    )
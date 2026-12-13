import os
import uuid
from datetime import datetime, timedelta
from typing import List, Optional
from fastapi import APIRouter, Request, Depends, Form, status, HTTPException, UploadFile, File
from fastapi.responses import HTMLResponse, RedirectResponse, FileResponse, Response, StreamingResponse
import io
import mimetypes
import re
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session
from sqlalchemy import or_, and_
from app.database import get_db
from app.models import (
    User, Course, Exam, Question, QuestionOption, ExamSession, StudentAnswer,
    RoleEnum, ExamStatusEnum, QuestionTypeEnum, SessionStatusEnum, Announcement,
    LibraryBook
)
from app.auth import get_current_user, require_roles
from app.audit import log_audit
from app.grading import WRITTEN_TYPES, grade_session
from app.routers.library import _ensure_library_columns, parse_youtube_url

router = APIRouter(prefix="/teacher", tags=["teacher"])
templates = Jinja2Templates(directory=os.path.join(os.path.dirname(os.path.dirname(__file__)), "templates"))

# --- Helper functions for multi-subject teacher permissions ---


def get_teacher_subjects(user: User) -> List[str]:
    """Return a list of stripped subject names assigned to the teacher."""
    if not user.subject:
        return []
    return [s.strip() for s in user.subject.split(",") if s.strip()]


def get_teacher_grade_levels(user: User) -> List[str]:
    """Return list of grade levels assigned to this teacher."""
    if not user.grade_level:
        return []
    return [g.strip() for g in user.grade_level.split(",") if g.strip()]


def get_teacher_course_filter(user: User):
    """Return SQLAlchemy filter expressions matching courses the teacher is authorized for.
    Scopes by both subject AND grade_level when available."""
    subjects = get_teacher_subjects(user)
    grades = get_teacher_grade_levels(user)
    conditions = [Course.instructor_id == user.id]
    for subj in subjects:
        subj_cond = Course.title.ilike(f"%{subj}%")
        if grades:
            conditions.append(and_(subj_cond, Course.grade_level.in_(grades)))
        else:
            conditions.append(subj_cond)
    return or_(*conditions)


def get_teacher_courses(db: Session, user: User) -> List[Course]:
    """Return all courses assigned to this teacher scoped by subject AND grade level."""
    subjects = get_teacher_subjects(user)
    grades = get_teacher_grade_levels(user)
    if not subjects:
        return db.query(Course).filter(Course.instructor_id == user.id).all()

    conditions = [Course.instructor_id == user.id]
    for subj in subjects:
        subj_cond = Course.title.ilike(f"%{subj}%")
        if grades:
            conditions.append(and_(subj_cond, Course.grade_level.in_(grades)))
        else:
            conditions.append(subj_cond)
    return db.query(Course).filter(or_(*conditions)).order_by(Course.grade_level, Course.title).all()


def is_teacher_authorized_for_course(db: Session, user: User, course_id: str) -> bool:
    """Check if the teacher has privilege to access this course (subject + grade match)."""
    course = db.query(Course).filter(Course.id == course_id).first()
    if not course:
        return False
    if course.instructor_id == user.id:
        return True
    subjects = get_teacher_subjects(user)
    grades = get_teacher_grade_levels(user)
    for subj in subjects:
        if subj.lower() in course.title.lower():
            if not grades or course.grade_level in grades:
                return True
    return False


def is_teacher_authorized_for_exam(db: Session, user: User, exam_id: str) -> bool:
    """Check if the teacher has privilege to access this exam."""
    exam = db.query(Exam).filter(Exam.id == exam_id).first()
    if not exam:
        return False
    if exam.is_departmental and (exam.main_teacher_id or exam.created_by_teacher_id) != user.id:
        raise HTTPException(status_code=403, detail="Only the creator of this collaborative exam can manage/relaunch it.")
    if exam.created_by_teacher_id == user.id:
        return True
    return is_teacher_authorized_for_course(db, user, exam.course_id)


# --- Routes ---


@router.get("/dashboard", response_class=HTMLResponse)
def teacher_dashboard(
    request: Request,
    deleted_msg: Optional[str] = None,
    cleared_msg: Optional[str] = None,
    relaunched_msg: Optional[str] = None,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.TEACHER]))
):
    courses = get_teacher_courses(db, user)

    announcements = db.query(Announcement).filter(
        (Announcement.target_role == "ALL") |
        (Announcement.target_role == "TEACHER")
    ).order_by(Announcement.created_at.desc()).limit(5).all()

    return templates.TemplateResponse(
        request=request,
        name="teacher/dashboard.html",
        context={
            "user": user,
            "show_welcome_banner": (datetime.utcnow() - user.created_at).total_seconds() < 86400 if getattr(user, "created_at", None) else False,
            "courses": courses,
            "department_teachers": db.query(User).filter(User.role == RoleEnum.TEACHER, User.is_active == True).order_by(User.full_name.asc()).all(),
            "announcements": announcements,
            "deleted_msg": deleted_msg,
            "cleared_msg": cleared_msg,
            "relaunched_msg": relaunched_msg
        }
    )


@router.post("/exams/create")
def create_exam(
    request: Request,
    course_id: str = Form(...),
    title: str = Form(...),
    description: Optional[str] = Form(None),
    duration_minutes: int = Form(60),
    passing_score: float = Form(50.0),
    shuffle_questions: Optional[bool] = Form(False),
    exam_scope: str = Form("separate"),
    main_teacher_id: Optional[str] = Form(None),
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.TEACHER]))
):
    if not is_teacher_authorized_for_course(db, user, course_id):
        raise HTTPException(status_code=403, detail="You are not authorized to create exams for this subject.")

    course = db.query(Course).filter(Course.id == course_id).first()
    is_dept = (exam_scope == "departmental")

    if is_dept:
        existing_shared = db.query(Exam).filter(
            Exam.course_id == course.id,
            Exam.is_departmental == True,
            Exam.status.in_([ExamStatusEnum.DRAFT, ExamStatusEnum.READY_FOR_LAUNCH])
        ).first()
        if existing_shared:
            return RedirectResponse(url=f"/teacher/questions?exam_id={existing_shared.id}", status_code=status.HTTP_302_FOUND)

    now = datetime.utcnow()
    new_exam = Exam(
        course_id=course.id,
        title=title.strip(),
        description=description.strip() if description else None,
        duration_minutes=duration_minutes,
        start_window=now,
        end_window=now + timedelta(days=7),
        status=ExamStatusEnum.DRAFT,
        passing_score=passing_score,
        shuffle_questions=bool(shuffle_questions),
        target_grade_level=course.grade_level or "ALL",
        is_departmental=is_dept,
        target_sections="ALL" if is_dept else (user.section or "ALL"),
        main_teacher_id=main_teacher_id.strip() if (is_dept and main_teacher_id and main_teacher_id.strip()) else user.id,
        created_by_teacher_id=user.id
    )
    db.add(new_exam)
    db.commit()
    log_audit(
        db, "EXAM_CREATED", user=user, request=request,
        target_type="exam", target_id=str(new_exam.id),
        details={"title": new_exam.title, "course_id": str(course.id), "grade_level": new_exam.target_grade_level, "scope": exam_scope}
    )

    return RedirectResponse(url=f"/teacher/questions?exam_id={new_exam.id}", status_code=status.HTTP_302_FOUND)


@router.post("/exams/{exam_id}/edit")
def edit_exam_metadata(
    request: Request,
    exam_id: str,
    course_id: str = Form(...),
    title: str = Form(...),
    description: Optional[str] = Form(None),
    duration_minutes: int = Form(60),
    passing_score: float = Form(50.0),
    shuffle_questions: Optional[bool] = Form(False),
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.TEACHER]))
):
    if not is_teacher_authorized_for_exam(db, user, exam_id):
        raise HTTPException(status_code=403, detail="Unauthorized access to this exam.")

    if not is_teacher_authorized_for_course(db, user, course_id):
        raise HTTPException(status_code=403, detail="Invalid course selection for your assigned subjects.")

    exam = db.query(Exam).filter(Exam.id == exam_id).first()
    course = db.query(Course).filter(Course.id == course_id).first()

    exam.course_id = course.id
    exam.title = title.strip()
    exam.description = description.strip() if description else None
    exam.duration_minutes = duration_minutes
    exam.passing_score = passing_score
    exam.shuffle_questions = bool(shuffle_questions)
    db.commit()
    log_audit(
        db, "EXAM_UPDATED", user=user, request=request,
        target_type="exam", target_id=exam.id,
        details={"title": exam.title, "course_id": str(course.id), "duration_minutes": duration_minutes, "passing_score": passing_score}
    )

    return RedirectResponse(url=f"/teacher/questions?exam_id={exam.id}", status_code=status.HTTP_302_FOUND)


@router.post("/exams/{exam_id}/delete")
def delete_exam(
    request: Request,
    exam_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.TEACHER]))
):
    if not is_teacher_authorized_for_exam(db, user, exam_id):
        raise HTTPException(status_code=403, detail="Unauthorized access to this exam.")

    exam = db.query(Exam).filter(Exam.id == exam_id).first()
    title = exam.title
    exam_id_val = str(exam.id)
    db.delete(exam)
    db.commit()
    log_audit(
        db, "EXAM_DELETED", user=user, request=request,
        target_type="exam", target_id=exam_id_val,
        details={"title": title}
    )

    return RedirectResponse(url=f"/teacher/dashboard?deleted_msg={title}", status_code=status.HTTP_302_FOUND)


@router.post("/exams/{exam_id}/relaunch")
def relaunch_exam(
    request: Request,
    exam_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.TEACHER]))
):
    if not is_teacher_authorized_for_exam(db, user, exam_id):
        raise HTTPException(status_code=403, detail="Unauthorized access to this exam.")

    exam = db.query(Exam).filter(Exam.id == exam_id).first()
    if exam.is_departmental and (exam.main_teacher_id or exam.created_by_teacher_id) != user.id:
        raise HTTPException(status_code=403, detail="Only the creator of this collaborative exam can submit/finalize it.")
    if len(exam.questions) == 0:
        raise HTTPException(status_code=400, detail="Cannot relaunch an exam with no questions.")

    exam.status = ExamStatusEnum.READY_FOR_LAUNCH
    db.commit()
    log_audit(
        db, "EXAM_SUBMITTED_FOR_LAUNCH", user=user, request=request,
        target_type="exam", target_id=exam.id,
        details={"title": exam.title, "action": "relaunch", "question_count": len(exam.questions)}
    )

    return RedirectResponse(url=f"/teacher/dashboard?relaunched_msg={exam.title}", status_code=status.HTTP_302_FOUND)


@router.post("/exams/{exam_id}/clear-results")
def clear_exam_results(
    request: Request,
    exam_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.TEACHER]))
):
    if not is_teacher_authorized_for_exam(db, user, exam_id):
        raise HTTPException(status_code=403, detail="Unauthorized access to this exam.")

    exam = db.query(Exam).filter(Exam.id == exam_id).first()
    sessions = db.query(ExamSession).filter(ExamSession.exam_id == exam.id).all()
    session_ids = [s.id for s in sessions]
    if session_ids:
        db.query(StudentAnswer).filter(StudentAnswer.session_id.in_(session_ids)).delete(synchronize_session=False)
        db.query(ExamSession).filter(ExamSession.exam_id == exam.id).delete(synchronize_session=False)
        db.commit()
    log_audit(
        db, "EXAM_RESULTS_CLEARED", user=user, request=request,
        target_type="exam", target_id=exam_id,
        details={"title": exam.title, "cleared_sessions": len(session_ids)}
    )

    return RedirectResponse(url=f"/teacher/dashboard?cleared_msg={exam.title}", status_code=status.HTTP_302_FOUND)


@router.post("/exams/{exam_id}/mark-ready")
def mark_exam_ready_for_launch(
    request: Request,
    exam_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.TEACHER]))
):
    if not is_teacher_authorized_for_exam(db, user, exam_id):
        raise HTTPException(status_code=403, detail="Unauthorized access to this exam.")

    exam = db.query(Exam).filter(Exam.id == exam_id).first()
    if exam.is_departmental and (exam.main_teacher_id or exam.created_by_teacher_id) != user.id:
        raise HTTPException(status_code=403, detail="Only the creator of this collaborative exam can submit/finalize it.")
    if len(exam.questions) == 0:
        raise HTTPException(status_code=400, detail="Cannot mark exam as ready without any questions. Please add questions first.")

    exam.status = ExamStatusEnum.READY_FOR_LAUNCH
    db.commit()
    log_audit(
        db, "EXAM_SUBMITTED_FOR_LAUNCH", user=user, request=request,
        target_type="exam", target_id=exam.id,
        details={"title": exam.title, "action": "mark_ready", "question_count": len(exam.questions)}
    )

    return RedirectResponse(url="/teacher/dashboard", status_code=status.HTTP_302_FOUND)


@router.get("/questions", response_class=HTMLResponse)
def question_bank_page(
    request: Request,
    exam_id: Optional[str] = None,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.TEACHER]))
):
    teacher_courses = get_teacher_courses(db, user)
    course_ids = [c.id for c in teacher_courses]

    teacher_exams = []
    if course_ids:
        teacher_exams = (
            db.query(Exam)
            .filter(Exam.course_id.in_(course_ids))
            .order_by(Exam.created_at.desc())
            .all()
        )

    selected_exam = None
    if exam_id:
        if not is_teacher_authorized_for_exam(db, user, exam_id):
            raise HTTPException(status_code=404, detail="Exam not found in your assigned subjects.")
        selected_exam = db.query(Exam).filter(Exam.id == exam_id).first()
    elif teacher_exams:
        selected_exam = teacher_exams[0]

    return templates.TemplateResponse(
        request=request,
        name="teacher/questions.html",
        context={
            "user": user,
            "courses": teacher_courses,
            "exams": teacher_exams,
            "selected_exam": selected_exam
        }
    )


@router.post("/questions/create")
async def add_question(
    request: Request,
    exam_id: str = Form(...),
    type: str = Form(...),
    prompt: str = Form(...),
    points: float = Form(10.0),
    correct_index: Optional[int] = Form(0),
    option_text: List[str] = Form([]),
    image: Optional[UploadFile] = File(None),
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.TEACHER]))
):
    if not is_teacher_authorized_for_exam(db, user, exam_id):
        raise HTTPException(status_code=403, detail="Unauthorized access to this exam's question bank.")

    exam = db.query(Exam).filter(Exam.id == exam_id).first()
    if exam.is_departmental and (exam.main_teacher_id or exam.created_by_teacher_id) != user.id:
        raise HTTPException(status_code=403, detail="Only the creator of this collaborative exam can edit its metadata.")
    if exam.status != ExamStatusEnum.DRAFT:
        raise HTTPException(
            status_code=400,
            detail="Cannot add questions to an exam that has already been submitted as Ready for Launch or Launched."
        )

    q_type = QuestionTypeEnum(type)
    order_idx = len(exam.questions) + 1

    image_rel_url = None
    if image and image.filename:
        ext = os.path.splitext(image.filename)[1].lower()
        if ext in [".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg"]:
            unique_fn = f"{uuid.uuid4().hex[:12]}_{os.path.basename(image.filename)}"
            dest_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), "static", "uploads", "questions")
            os.makedirs(dest_dir, exist_ok=True)
            dest_path = os.path.join(dest_dir, unique_fn)
            content = await image.read()
            with open(dest_path, "wb") as f:
                f.write(content)
            image_rel_url = f"/static/uploads/questions/{unique_fn}"

    question = Question(
        exam_id=exam.id,
        type=q_type,
        prompt=prompt.strip(),
        points=points,
        order_index=order_idx,
        image_url=image_rel_url,
        added_by_teacher_id=user.id,
        added_by_teacher_name=user.full_name
    )
    db.add(question)
    db.commit()
    log_audit(
        db, "QUESTION_CREATED", user=user, request=request,
        target_type="question", target_id=str(question.id),
        details={"exam_id": exam_id, "type": q_type.value, "points": points, "has_image": bool(image_rel_url)}
    )

    if q_type in [QuestionTypeEnum.MULTIPLE_CHOICE, QuestionTypeEnum.TRUE_FALSE]:
        for i, opt in enumerate(option_text):
            if opt and opt.strip():
                is_corr = (i == correct_index)
                choice = QuestionOption(
                    question_id=question.id,
                    text=opt.strip(),
                    is_correct=is_corr
                )
                db.add(choice)
        db.commit()

    return RedirectResponse(url=f"/teacher/questions?exam_id={exam.id}", status_code=status.HTTP_302_FOUND)


@router.post("/questions/{question_id}/edit")
async def edit_question(
    request: Request,
    question_id: str,
    prompt: str = Form(...),
    points: float = Form(10.0),
    type: str = Form(...),
    correct_index: Optional[int] = Form(0),
    option_text: List[str] = Form([]),
    image: Optional[UploadFile] = File(None),
    remove_image: Optional[bool] = Form(False),
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.TEACHER]))
):
    question = db.query(Question).filter(Question.id == question_id).first()
    if not question:
        raise HTTPException(status_code=404, detail="Question not found.")

    if not is_teacher_authorized_for_exam(db, user, question.exam_id):
        raise HTTPException(status_code=403, detail="Unauthorized to edit this question.")

    exam = db.query(Exam).filter(Exam.id == question.exam_id).first()
    if exam.is_departmental and question.added_by_teacher_id and question.added_by_teacher_id != user.id:
        raise HTTPException(status_code=403, detail="You can only edit questions that you added.")
    if exam.status != ExamStatusEnum.DRAFT:
        raise HTTPException(
            status_code=400,
            detail="Cannot edit questions on an exam that has been submitted as Ready for Launch or Launched."
        )

    q_type = QuestionTypeEnum(type)
    question.prompt = prompt.strip()
    question.points = points
    question.type = q_type

    if remove_image:
        question.image_url = None
    elif image and image.filename:
        ext = os.path.splitext(image.filename)[1].lower()
        if ext in [".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg"]:
            unique_fn = f"{uuid.uuid4().hex[:12]}_{os.path.basename(image.filename)}"
            dest_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), "static", "uploads", "questions")
            os.makedirs(dest_dir, exist_ok=True)
            dest_path = os.path.join(dest_dir, unique_fn)
            content = await image.read()
            with open(dest_path, "wb") as f:
                f.write(content)
            question.image_url = f"/static/uploads/questions/{unique_fn}"

    db.query(QuestionOption).filter(QuestionOption.question_id == question.id).delete()
    if q_type in [QuestionTypeEnum.MULTIPLE_CHOICE, QuestionTypeEnum.TRUE_FALSE]:
        for i, opt in enumerate(option_text):
            if opt and opt.strip():
                is_corr = (i == correct_index)
                choice = QuestionOption(
                    question_id=question.id,
                    text=opt.strip(),
                    is_correct=is_corr
                )
                db.add(choice)

    db.commit()
    log_audit(
        db, "QUESTION_UPDATED", user=user, request=request,
        target_type="question", target_id=question_id,
        details={"exam_id": str(question.exam_id), "type": q_type.value, "points": points}
    )

    return RedirectResponse(url=f"/teacher/questions?exam_id={exam.id}", status_code=status.HTTP_302_FOUND)


@router.post("/questions/{question_id}/delete")
def delete_question(
    request: Request,
    question_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.TEACHER]))
):
    question = db.query(Question).filter(Question.id == question_id).first()
    if not question:
        raise HTTPException(status_code=404, detail="Question not found.")

    if not is_teacher_authorized_for_exam(db, user, question.exam_id):
        raise HTTPException(status_code=403, detail="Unauthorized to delete this question.")

    exam = db.query(Exam).filter(Exam.id == question.exam_id).first()
    if exam.is_departmental and question.added_by_teacher_id and question.added_by_teacher_id != user.id:
        raise HTTPException(status_code=403, detail="You can only edit questions that you added.")
    if exam.status != ExamStatusEnum.DRAFT:
        raise HTTPException(
            status_code=400,
            detail="Cannot delete questions on an exam that has been submitted as Ready for Launch or Launched."
        )

    exam_id = exam.id
    question_prompt = question.prompt
    db.query(QuestionOption).filter(QuestionOption.question_id == question.id).delete()
    db.delete(question)
    db.commit()
    log_audit(
        db, "QUESTION_DELETED", user=user, request=request,
        target_type="question", target_id=question_id,
        details={"exam_id": exam_id, "prompt": question_prompt[:80]}
    )

    return RedirectResponse(url=f"/teacher/questions?exam_id={exam_id}", status_code=status.HTTP_302_FOUND)


@router.get("/grading", response_class=HTMLResponse)
def grading_page(
    request: Request,
    exam_id: Optional[str] = None,
    approved_student: Optional[str] = None,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.TEACHER]))
):
    teacher_courses = get_teacher_courses(db, user)
    course_ids = [c.id for c in teacher_courses]

    teacher_exams = []
    if course_ids:
        teacher_exams = (
            db.query(Exam)
            .filter(Exam.course_id.in_(course_ids))
            .order_by(Exam.created_at.desc())
            .all()
        )

    selected_exam = None
    if exam_id:
        if not is_teacher_authorized_for_exam(db, user, exam_id):
            raise HTTPException(status_code=404, detail="Exam not found in your assigned subjects.")
        selected_exam = db.query(Exam).filter(Exam.id == exam_id).first()
    elif teacher_exams:
        selected_exam = teacher_exams[0]

    rows = []
    if selected_exam:
        written_questions = [q for q in selected_exam.questions if q.type in WRITTEN_TYPES]
        finished = (
            db.query(ExamSession)
            .filter(
                ExamSession.exam_id == selected_exam.id,
                ExamSession.status.in_([SessionStatusEnum.SUBMITTED, SessionStatusEnum.TIMED_OUT])
            )
            .order_by(ExamSession.submitted_at.desc())
            .all()
        )
        for sess in finished:
            if "TERMINATED" in (sess.violation_log or ""):
                continue
            answers = {a.question_id: a for a in sess.answers}
            items = []
            for q in written_questions:
                ans = answers.get(q.id)
                if not ans:
                    ans = StudentAnswer(
                        session_id=sess.id,
                        question_id=q.id,
                        text_response="",
                        points_awarded=0.0
                    )
                    db.add(ans)
                    db.flush()
                    answers[q.id] = ans
                items.append((q, ans))

            is_approved = (sess.graded_at is not None)
            pending = not is_approved
            rows.append({
                "session": sess,
                "entries": items,
                "pending": pending,
                "is_approved": is_approved
            })
        rows.sort(key=lambda r: not r["pending"])

    return templates.TemplateResponse(
        request=request,
        name="teacher/grading.html",
        context={
            "user": user,
            "exams": teacher_exams,
            "selected_exam": selected_exam,
            "rows": rows,
            "pending_count": sum(1 for r in rows if r["pending"]),
            "approved_count": sum(1 for r in rows if r["is_approved"]),
            "approved_student": approved_student
        }
    )


@router.post("/grading/{session_id}")
async def save_grades(
    session_id: str,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.TEACHER]))
):
    session = db.query(ExamSession).filter(ExamSession.id == session_id).first()
    if not session:
        raise HTTPException(status_code=404, detail="Exam session not found.")

    if not is_teacher_authorized_for_exam(db, user, session.exam_id):
        raise HTTPException(status_code=403, detail="Unauthorized to grade this exam session.")

    if session.status == SessionStatusEnum.IN_PROGRESS:
        raise HTTPException(status_code=400, detail="This student has not finished the exam yet.")

    if session.graded_at is not None:
        raise HTTPException(
            status_code=400,
            detail="Scores for this student have already been awarded and approved. Scores can only be awarded once."
        )

    form = await request.form()
    answers = {a.question_id: a for a in session.answers}
    for q in session.exam.questions:
        if q.type not in WRITTEN_TYPES:
            continue
        answer = answers.get(q.id)
        if not answer:
            answer = StudentAnswer(session_id=session.id, question_id=q.id, text_response="", points_awarded=0.0)
            db.add(answer)
            db.flush()
            answers[q.id] = answer

        raw = str(form.get(f"points_{answer.id}", "")).strip()
        if raw == "":
            answer.points_awarded = 0.0
        else:
            try:
                points = float(raw)
            except ValueError:
                points = 0.0
            answer.points_awarded = max(0.0, min(float(q.points), points))

    grade_session(db, session, datetime.utcnow())
    db.commit()
    log_audit(
        db, "GRADES_SUBMITTED", user=user, request=request,
        target_type="exam_session", target_id=session_id,
        details={
            "exam_id": str(session.exam_id),
            "student": session.student.full_name if session.student else "unknown",
            "total_score": session.total_score,
        }
    )

    return RedirectResponse(
        url=f"/teacher/grading?exam_id={session.exam_id}&approved_student={session.student.full_name}",
        status_code=status.HTTP_302_FOUND
    )


# --- Teacher Library Routes ---

LIBRARY_UPLOAD_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "static", "library_books")
os.makedirs(LIBRARY_UPLOAD_DIR, exist_ok=True)
UNIT_CHOICES = [f"Unit {i}" for i in range(1, 15)]
SECTION_CHOICES = [f"Section {i}" for i in range(1, 11)]


def _normalize_teacher_section(raw_section: Optional[str]) -> str:
    cleaned = " ".join(str(raw_section or "").strip().split())
    low = cleaned.lower().removeprefix("section").strip()
    if low.isdigit() and 1 <= int(low) <= 10:
        return f"Section {int(low)}"
    return "Section 1"



def _normalize_teacher_unit(raw_unit: Optional[str]) -> str:
    cleaned = " ".join(str(raw_unit or "").strip().split())
    if cleaned.lower().startswith("unit "):
        suffix = cleaned[5:].strip()
        if suffix.isdigit() and 1 <= int(suffix) <= 14:
            return f"Unit {int(suffix)}"
    return "Unit 1"


def _group_books_by_subject_and_unit(books: List[LibraryBook], registered_subjects: List[str]):
    subject_map = {}
    for subj in registered_subjects:
        s_clean = subj.strip()
        if s_clean and s_clean not in subject_map:
            subject_map[s_clean] = {}

    for book in books:
        subj = (book.subject or "General").strip() or "General"
        unit_label = _normalize_teacher_unit(getattr(book, "unit", "Unit 1"))
        subject_map.setdefault(subj, {})
        subject_map[subj].setdefault(unit_label, [])
        subject_map[subj][unit_label].append(book)

    def _u_key(u_str: str):
        parts = u_str.split()
        if len(parts) == 2 and parts[1].isdigit():
            return (int(parts[1]), u_str)
        return (999, u_str)

    groups = []
    for subj, u_dict in subject_map.items():
        units_list = []
        for u_name in sorted(u_dict.keys(), key=_u_key):
            units_list.append({
                "unit": u_name,
                "books": u_dict[u_name],
            })
        groups.append({
            "subject": subj,
            "units": units_list,
            "total_books": sum(len(u["books"]) for u in units_list),
        })
    return groups


@router.get("/library", response_class=HTMLResponse)
def teacher_library_page(
    request: Request,
    uploaded: Optional[int] = None,
    deleted: Optional[int] = None,
    error: Optional[str] = None,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.TEACHER]))
):
    _ensure_library_columns(db)
    teacher_grades = get_teacher_grade_levels(user)
    teacher_subjects = get_teacher_subjects(user)

    books = db.query(LibraryBook).filter(LibraryBook.teacher_id == user.id).order_by(LibraryBook.created_at.desc()).all()
    grouped_books = _group_books_by_subject_and_unit(books, teacher_subjects)

    return templates.TemplateResponse(
        request=request,
        name="teacher/library.html",
        context={
            "user": user,
            "books": books,
            "grouped_books": grouped_books,
            "units": UNIT_CHOICES,
            "sections": SECTION_CHOICES,
            "teacher_grades": teacher_grades,
            "teacher_subjects": teacher_subjects,
            "uploaded": uploaded,
            "deleted": deleted,
            "error": error
        }
    )


@router.post("/library/upload")
async def teacher_library_upload(
    request: Request,
    title: str = Form(...),
    grade_level: str = Form(...),
    subject: str = Form(...),
    unit: str = Form("Unit 1"),
    section: Optional[str] = Form("ALL"),
    media_category: Optional[str] = Form("book"),
    description: Optional[str] = Form(""),
    use_youtube: Optional[bool] = Form(False),
    youtube_url: Optional[str] = Form(None),
    file: Optional[UploadFile] = File(None),
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.TEACHER]))
):
    _ensure_library_columns(db)
    teacher_grades = get_teacher_grade_levels(user)
    teacher_subjects = get_teacher_subjects(user)

    if teacher_grades and grade_level not in teacher_grades:
        return RedirectResponse(url="/teacher/library?error=Selected+grade+level+is+not+in+your+registered+grades", status_code=status.HTTP_303_SEE_OTHER)
    if teacher_subjects and subject not in teacher_subjects:
        return RedirectResponse(url="/teacher/library?error=Selected+subject+is+not+in+your+registered+subjects", status_code=status.HTTP_303_SEE_OTHER)

    clean_unit = _normalize_teacher_unit(unit)
    clean_section = _normalize_teacher_section(section)
    req_cat = (media_category or "book").strip().lower()

    if use_youtube:
        if req_cat not in {"audio", "video"}:
            return RedirectResponse(url="/teacher/library?error=YouTube+link+is+only+supported+for+Audio+and+Video", status_code=status.HTTP_303_SEE_OTHER)
        canonical_yt, yt_vid = parse_youtube_url(youtube_url)
        if not canonical_yt or not yt_vid:
            return RedirectResponse(url="/teacher/library?error=Please+enter+a+valid+YouTube+URL", status_code=status.HTTP_303_SEE_OTHER)

        new_book = LibraryBook(
            teacher_id=user.id,
            title=title.strip(),
            grade_level=grade_level.strip(),
            section=clean_section,
            unit=clean_unit,
            subject=subject.strip(),
            media_category=req_cat,
            description=description.strip() if description else None,
            youtube_url=canonical_yt,
            youtube_video_id=yt_vid,
            file_path=None,
            original_filename=f"YouTube ({yt_vid})",
            mime_type="text/x-youtube",
            file_size_bytes=0,
            file_data=None,
        )
        db.add(new_book)
        db.commit()
        log_audit(
            db, "LIBRARY_BOOK_UPLOADED", user=user, request=request,
            target_type="library_book", target_id=str(new_book.id),
            details={"title": new_book.title, "grade_level": new_book.grade_level, "subject": new_book.subject, "unit": clean_unit, "category": req_cat, "youtube_video_id": yt_vid}
        )
        return RedirectResponse(url="/teacher/library?uploaded=1", status_code=status.HTTP_303_SEE_OTHER)

    if not file or not file.filename:
        return RedirectResponse(url="/teacher/library?error=Please+choose+a+valid+file", status_code=status.HTTP_303_SEE_OTHER)

    ext = os.path.splitext(file.filename)[1].lower()
    category_map = {
        ".pdf": "book", ".epub": "book", ".docx": "book", ".doc": "book",
        ".pptx": "book", ".ppt": "book", ".xlsx": "book", ".csv": "book", ".txt": "book",
        ".mp4": "video", ".webm": "video", ".ogg": "video", ".mov": "video",
        ".mp3": "audio", ".wav": "audio", ".m4a": "audio", ".aac": "audio",
        ".png": "diagram", ".jpg": "diagram", ".jpeg": "diagram", ".webp": "diagram", ".gif": "diagram", ".svg": "diagram",
    }
    if ext not in category_map:
        return RedirectResponse(url="/teacher/library?error=Unsupported+file+format.+Allowed:+books/docs,+videos,+audio,+and+educational+images", status_code=status.HTTP_303_SEE_OTHER)

    detected_category = category_map[ext]
    max_bytes = 500 * 1024 * 1024 if detected_category == "video" else 100 * 1024 * 1024
    content = await file.read()
    if not content:
        return RedirectResponse(url="/teacher/library?error=Uploaded+file+is+empty", status_code=status.HTTP_303_SEE_OTHER)
    if len(content) > max_bytes:
        return RedirectResponse(url="/teacher/library?error=File+exceeds+the+upload+size+limit", status_code=status.HTTP_303_SEE_OTHER)

    unique_filename = f"{uuid.uuid4()}{ext}"
    saved_path = os.path.join(LIBRARY_UPLOAD_DIR, unique_filename)
    with open(saved_path, "wb") as f:
        f.write(content)

    new_book = LibraryBook(
        teacher_id=user.id,
        title=title.strip(),
        grade_level=grade_level.strip(),
        section=clean_section,
        unit=clean_unit,
        subject=subject.strip(),
        media_category=detected_category,
        description=description.strip() if description else None,
        youtube_url=None,
        youtube_video_id=None,
        file_path=unique_filename,
        original_filename=file.filename,
        mime_type=file.content_type or "application/octet-stream",
        file_size_bytes=len(content),
        file_data=content if len(content) <= 50 * 1024 * 1024 else None,
    )
    db.add(new_book)
    db.commit()
    log_audit(
        db, "LIBRARY_BOOK_UPLOADED", user=user, request=request,
        target_type="library_book", target_id=str(new_book.id),
        details={"title": new_book.title, "grade_level": new_book.grade_level, "subject": new_book.subject, "unit": clean_unit, "category": detected_category}
    )

    return RedirectResponse(url="/teacher/library?uploaded=1", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/library/{book_id}/delete")
def teacher_library_delete(
    request: Request,
    book_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.TEACHER]))
):
    book = db.query(LibraryBook).filter(LibraryBook.id == book_id, LibraryBook.teacher_id == user.id).first()
    if book:
        book_title = book.title
        if book.file_path:
            disk_path = os.path.join(LIBRARY_UPLOAD_DIR, book.file_path)
            if os.path.exists(disk_path):
                try:
                    os.remove(disk_path)
                except Exception:
                    pass
        db.delete(book)
        db.commit()
        log_audit(
            db, "LIBRARY_BOOK_DELETED", user=user, request=request,
            target_type="library_book", target_id=book_id,
            details={"title": book_title}
        )

    return RedirectResponse(url="/teacher/library?deleted=1", status_code=status.HTTP_303_SEE_OTHER)


@router.get("/library/{book_id}/download")
def teacher_library_download(
    request: Request,
    book_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user)
):
    book = db.query(LibraryBook).filter(LibraryBook.id == book_id).first()
    if not book:
        raise HTTPException(status_code=404, detail="Book not found")

    if getattr(book, "youtube_video_id", None) or getattr(book, "youtube_url", None):
        canonical_yt, _ = parse_youtube_url(book.youtube_video_id or book.youtube_url)
        if canonical_yt:
            return RedirectResponse(url=canonical_yt)

    if user.role == RoleEnum.TEACHER:
        if book.teacher_id != user.id:
            raise HTTPException(status_code=403, detail="Unauthorized")
    elif user.role == RoleEnum.STUDENT:
        user_grades = {
            g.strip().lower().removeprefix("grade ").strip()
            for g in (user.grade_level or "").replace(";", ",").split(",")
            if g.strip()
        }
        book_grade = (book.grade_level or "").strip().lower().removeprefix("grade ").strip()
        if user_grades and book_grade and book_grade != "all" and book_grade not in user_grades:
            raise HTTPException(status_code=403, detail="This book is not assigned to your grade level")
    elif user.role not in [RoleEnum.SUPER_ADMIN, RoleEnum.STANDARD_ADMIN]:
        raise HTTPException(status_code=403, detail="Unauthorized")

    if not book.file_path:
        raise HTTPException(status_code=404, detail="File on disk not found")

    disk_path = os.path.join(LIBRARY_UPLOAD_DIR, book.file_path)
    if not os.path.exists(disk_path):
        raise HTTPException(status_code=404, detail="File on disk not found")

    log_audit(
        db, "LIBRARY_BOOK_DOWNLOADED", user=user, request=request,
        target_type="library_book", target_id=str(book.id),
        details={"title": book.title, "filename": book.original_filename, "subject": book.subject}
    )

    return FileResponse(
        path=disk_path,
        filename=book.original_filename,
        media_type="application/octet-stream"
    )


def _parse_teacher_range(range_header: Optional[str], total_size: int):
    if not range_header or total_size <= 0:
        return None
    m = re.fullmatch(r"bytes=(\d*)-(\d*)", range_header.strip(), flags=re.IGNORECASE)
    if not m:
        return None
    start_s, end_s = m.group(1), m.group(2)
    if not start_s and not end_s:
        return None
    if not start_s:
        length = int(end_s)
        if length <= 0:
            return None
        start = max(0, total_size - length)
        end = total_size - 1
    else:
        start = int(start_s)
        end = int(end_s) if end_s else total_size - 1
        if start >= total_size:
            return None
        end = min(end, total_size - 1)
    if start > end:
        return None
    return start, end


@router.get("/library/{book_id}/stream")
def teacher_library_stream(
    request: Request,
    book_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user)
):
    book = db.query(LibraryBook).filter(LibraryBook.id == book_id).first()
    if not book:
        raise HTTPException(status_code=404, detail="Book not found")

    if getattr(book, "youtube_video_id", None) or getattr(book, "youtube_url", None):
        canonical_yt, yt_vid = parse_youtube_url(book.youtube_video_id or book.youtube_url)
        if yt_vid:
            return RedirectResponse(url=f"https://www.youtube-nocookie.com/embed/{yt_vid}?rel=0&modestbranding=1&iv_load_policy=3")
        if canonical_yt:
            return RedirectResponse(url=canonical_yt)

    if user.role == RoleEnum.TEACHER:
        if book.teacher_id != user.id:
            raise HTTPException(status_code=403, detail="Unauthorized")
    elif user.role == RoleEnum.STUDENT:
        user_grades = {
            g.strip().lower().removeprefix("grade ").strip()
            for g in (user.grade_level or "").replace(";", ",").split(",")
            if g.strip()
        }
        book_grade = (book.grade_level or "").strip().lower().removeprefix("grade ").strip()
        if user_grades and book_grade and book_grade != "all" and book_grade not in user_grades:
            raise HTTPException(status_code=403, detail="This book is not assigned to your grade level")
    elif user.role not in [RoleEnum.SUPER_ADMIN, RoleEnum.STANDARD_ADMIN]:
        raise HTTPException(status_code=403, detail="Unauthorized")

    file_bytes = getattr(book, "file_data", None)
    disk_path = os.path.join(LIBRARY_UPLOAD_DIR, book.file_path) if book.file_path else None
    if not file_bytes and disk_path and os.path.exists(disk_path):
        with open(disk_path, "rb") as f:
            file_bytes = f.read()

    if not file_bytes:
        raise HTTPException(status_code=404, detail="File not found")

    ext = os.path.splitext(book.original_filename or book.file_path or "")[1].lower()
    ext_mime_map = {
        ".pdf": "application/pdf",
        ".mp3": "audio/mpeg",
        ".wav": "audio/wav",
        ".m4a": "audio/mp4",
        ".aac": "audio/aac",
        ".ogg": "audio/ogg",
        ".mp4": "video/mp4",
        ".webm": "video/webm",
        ".mov": "video/quicktime",
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".webp": "image/webp",
        ".gif": "image/gif",
        ".svg": "image/svg+xml",
        ".txt": "text/plain; charset=utf-8",
        ".csv": "text/csv; charset=utf-8",
        ".md": "text/markdown; charset=utf-8",
    }
    guessed_mime, _ = mimetypes.guess_type(book.original_filename or "")
    media_type = ext_mime_map.get(ext) or (
        book.mime_type if (book.mime_type and book.mime_type != "application/octet-stream") else (guessed_mime or "application/octet-stream")
    )
    safe_name = re.sub(r"[^A-Za-z0-9._ -]+", "_", book.original_filename or f"material{ext or '.bin'}")
    total_len = len(file_bytes)
    range_tuple = _parse_teacher_range(request.headers.get("range"), total_len)

    if range_tuple:
        start, end = range_tuple
        chunk = file_bytes[start : end + 1]
        return Response(
            content=chunk,
            status_code=206,
            media_type=media_type,
            headers={
                "Content-Range": f"bytes {start}-{end}/{total_len}",
                "Accept-Ranges": "bytes",
                "Content-Length": str(len(chunk)),
                "Content-Disposition": f'inline; filename="{safe_name}"',
                "X-Content-Type-Options": "nosniff",
            },
        )

    return StreamingResponse(
        io.BytesIO(file_bytes),
        media_type=media_type,
        headers={
            "Accept-Ranges": "bytes",
            "Content-Length": str(total_len),
            "Content-Disposition": f'inline; filename="{safe_name}"',
            "X-Content-Type-Options": "nosniff",
        },
    )

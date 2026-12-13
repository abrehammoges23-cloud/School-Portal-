"""Automated checks for the exam-fairness and privacy fixes.

Run with:   python -m pytest test_fixes.py -v

These tests use a temporary database file, so your real exam_system.db is
never touched.
"""
import os
import tempfile
from datetime import datetime, timedelta

# Must be set BEFORE the app is imported, so the app uses a throwaway database.
_TMP_DIR = tempfile.mkdtemp()
os.environ["EXAM_DB_PATH"] = os.path.join(_TMP_DIR, "test_exam.db")

import pytest
from fastapi.testclient import TestClient

from main import app
from app.database import SessionLocal
from app.models import (
    User, Course, Exam, Question, QuestionOption, ExamSession, StudentAnswer,
    ExamStatusEnum, QuestionTypeEnum, SessionStatusEnum,
)


@pytest.fixture(scope="module", autouse=True)
def running_app():
    # Entering the TestClient context runs the app's startup (creates + seeds the DB).
    with TestClient(app):
        yield


def login(email, password):
    client = TestClient(app)
    r = client.post("/auth/login", data={"email": email, "password": password}, follow_redirects=False)
    assert r.status_code == 302, f"login failed for {email}"
    return client


def make_exam(title, *, status=ExamStatusEnum.ACTIVE, duration=10,
              start_offset=timedelta(minutes=-5), end_offset=timedelta(hours=2),
              course_code="BIO101"):
    """Create an exam with one 50-pt multiple-choice and one 50-pt essay question."""
    db = SessionLocal()
    try:
        course = db.query(Course).filter(Course.code == course_code).first()
        now = datetime.utcnow()
        exam = Exam(
            course_id=course.id, title=title, duration_minutes=duration,
            start_window=now + start_offset, end_window=now + end_offset,
            status=status, passing_score=50.0,
        )
        db.add(exam)
        db.commit()
        mcq = Question(exam_id=exam.id, type=QuestionTypeEnum.MULTIPLE_CHOICE,
                       prompt="2 + 2 = ?", points=50.0, order_index=1)
        essay = Question(exam_id=exam.id, type=QuestionTypeEnum.ESSAY,
                         prompt="Explain gravity.", points=50.0, order_index=2)
        db.add_all([mcq, essay])
        db.commit()
        right = QuestionOption(question_id=mcq.id, text="4", is_correct=True)
        wrong = QuestionOption(question_id=mcq.id, text="5", is_correct=False)
        db.add_all([right, wrong])
        db.commit()
        return {
            "exam": exam.id, "mcq": mcq.id, "essay": essay.id,
            "right": right.id, "wrong": wrong.id,
        }
    finally:
        db.close()


def make_session(exam_id, email="student1@university.edu", started_ago=timedelta(minutes=1)):
    db = SessionLocal()
    try:
        student = db.query(User).filter(User.email == email).first()
        sess = ExamSession(
            exam_id=exam_id, student_id=student.id,
            started_at=datetime.utcnow() - started_ago,
            status=SessionStatusEnum.IN_PROGRESS,
        )
        db.add(sess)
        db.commit()
        return sess.id
    finally:
        db.close()


def get_session(session_id):
    db = SessionLocal()
    try:
        s = db.get(ExamSession, session_id)
        db.expunge(s)
        return s
    finally:
        db.close()


def autosave(client, session_id, question_id, option_id=None, text=None):
    return client.post("/student/exam/autosave", json={
        "session_id": session_id, "question_id": question_id,
        "selected_option_id": option_id, "text_response": text,
    })


# ---------------------------------------------------------------- Fix 1: time limit

def test_autosave_works_while_time_remains():
    ids = make_exam("T-autosave-ok")
    sid = make_session(ids["exam"], started_ago=timedelta(minutes=1))
    student = login("student1@university.edu", "Student123!")
    r = autosave(student, sid, ids["mcq"], option_id=ids["right"])
    assert r.status_code == 200 and r.json()["status"] == "success"


def test_autosave_rejected_after_time_is_up():
    ids = make_exam("T-autosave-late", duration=10)
    sid = make_session(ids["exam"], started_ago=timedelta(minutes=11))  # 1 min over
    student = login("student1@university.edu", "Student123!")
    r = autosave(student, sid, ids["mcq"], option_id=ids["right"])
    assert r.status_code == 403
    assert get_session(sid).status == SessionStatusEnum.TIMED_OUT


def test_late_submit_is_timed_out_and_only_saved_answers_count():
    ids = make_exam("T-submit-late", duration=10)
    sid = make_session(ids["exam"], started_ago=timedelta(minutes=5))
    student = login("student1@university.edu", "Student123!")
    assert autosave(student, sid, ids["mcq"], option_id=ids["right"]).status_code == 200

    # Pretend the student kept the page open and submits 20 minutes after starting.
    db = SessionLocal()
    s = db.get(ExamSession, sid)
    s.started_at = datetime.utcnow() - timedelta(minutes=20)
    db.commit()
    db.close()

    student.post(f"/student/exam/{ids['exam']}/submit", data={"session_id": sid}, follow_redirects=False)
    s = get_session(sid)
    assert s.status == SessionStatusEnum.TIMED_OUT


def test_submit_within_grace_period_counts_as_on_time():
    ids = make_exam("T-submit-grace", duration=10)
    # 5 seconds over: the browser's auto-submit at 00:00 arrives slightly late.
    sid = make_session(ids["exam"], started_ago=timedelta(minutes=10, seconds=5))
    student = login("student1@university.edu", "Student123!")
    student.post(f"/student/exam/{ids['exam']}/submit", data={"session_id": sid}, follow_redirects=False)
    assert get_session(sid).status == SessionStatusEnum.SUBMITTED


# ---------------------------------------------------------------- Fix 2: exam windows

def test_cannot_start_exam_before_window_opens():
    ids = make_exam("T-not-started", start_offset=timedelta(hours=1), end_offset=timedelta(hours=3))
    student = login("student1@university.edu", "Student123!")
    assert student.get(f"/student/exam/{ids['exam']}", follow_redirects=False).status_code == 403


def test_cannot_start_exam_after_window_closes():
    ids = make_exam("T-closed", start_offset=timedelta(hours=-3), end_offset=timedelta(hours=-1))
    student = login("student1@university.edu", "Student123!")
    assert student.get(f"/student/exam/{ids['exam']}", follow_redirects=False).status_code == 403


def test_cannot_open_draft_exam_by_guessing_its_id():
    ids = make_exam("T-draft", status=ExamStatusEnum.DRAFT)
    student = login("student1@university.edu", "Student123!")
    assert student.get(f"/student/exam/{ids['exam']}", follow_redirects=False).status_code == 403


def test_open_exam_can_be_entered_and_closed_exam_is_hidden_from_dashboard():
    open_ids = make_exam("T-visible-open")
    closed_ids = make_exam("T-hidden-closed", start_offset=timedelta(hours=-3), end_offset=timedelta(hours=-1))
    student = login("student1@university.edu", "Student123!")
    assert student.get(f"/student/exam/{open_ids['exam']}", follow_redirects=False).status_code == 200
    dashboard = student.get("/student/dashboard").text
    assert "T-hidden-closed" not in dashboard


# ---------------------------------------------------------------- Fix 3: written answers

def _submit_with_essay(text, mcq_option):
    ids = make_exam("T-written-" + (text or "blank")[:5])
    sid = make_session(ids["exam"])
    student = login("student1@university.edu", "Student123!")
    autosave(student, sid, ids["mcq"], option_id=mcq_option(ids))
    if text is not None:
        autosave(student, sid, ids["essay"], text=text)
    student.post(f"/student/exam/{ids['exam']}/submit", data={"session_id": sid}, follow_redirects=False)
    return ids, sid


def test_written_answer_gets_no_automatic_marks_and_result_stays_pending():
    ids, sid = _submit_with_essay("x", lambda i: i["right"])
    s = get_session(sid)
    assert s.status == SessionStatusEnum.SUBMITTED
    assert s.total_score is None and s.is_passed is None  # waiting for the teacher
    db = SessionLocal()
    essay_answer = db.query(StudentAnswer).filter_by(session_id=sid, question_id=ids["essay"]).first()
    assert essay_answer.points_awarded is None
    db.close()


def test_blank_written_answer_scores_zero_and_result_is_final():
    ids, sid = _submit_with_essay(None, lambda i: i["right"])
    s = get_session(sid)
    assert s.total_score == 50.0 and s.is_passed is True  # 50 of 100


def test_student_dashboard_shows_awaiting_grading_not_none():
    _submit_with_essay("some essay", lambda i: i["right"])
    student = login("student1@university.edu", "Student123!")
    html = student.get("/student/dashboard").text
    assert "AWAITING GRADING" in html
    assert "None / 100" not in html


def test_teacher_grades_written_answer_and_final_score_appears():
    ids, sid = _submit_with_essay("mass attracts mass", lambda i: i["right"])
    teacher = login("teacher_bio@university.edu", "Teacher123!")

    page = teacher.get(f"/teacher/grading?exam_id={ids['exam']}")
    assert page.status_code == 200 and "mass attracts mass" in page.text

    db = SessionLocal()
    essay_answer = db.query(StudentAnswer).filter_by(session_id=sid, question_id=ids["essay"]).first()
    answer_id = essay_answer.id
    db.close()

    r = teacher.post(f"/teacher/grading/{sid}", data={f"points_{answer_id}": "30", f"feedback_{answer_id}": "Good"},
                     follow_redirects=False)
    assert r.status_code == 303
    s = get_session(sid)
    assert s.total_score == 80.0  # (50 auto + 30 teacher) / 100
    assert s.is_passed is True


def test_teacher_cannot_give_more_points_than_the_question_is_worth():
    ids, sid = _submit_with_essay("an answer", lambda i: i["wrong"])
    teacher = login("teacher_bio@university.edu", "Teacher123!")
    db = SessionLocal()
    answer_id = db.query(StudentAnswer).filter_by(session_id=sid, question_id=ids["essay"]).first().id
    db.close()
    r = teacher.post(f"/teacher/grading/{sid}", data={f"points_{answer_id}": "51"}, follow_redirects=False)
    assert r.status_code == 400


# ---------------------------------------------------------------- Fix 7: teacher privacy

def test_teacher_cannot_open_another_teachers_exam():
    bio_exam = make_exam("T-bio-private", course_code="BIO101")
    chem_teacher = login("teacher_chem@university.edu", "Teacher123!")
    assert chem_teacher.get(f"/teacher/questions?exam_id={bio_exam['exam']}").status_code == 404
    assert chem_teacher.get(f"/teacher/grading?exam_id={bio_exam['exam']}").status_code == 404


def test_teacher_cannot_grade_another_teachers_students():
    ids, sid = _submit_with_essay("private answer", lambda i: i["right"])
    chem_teacher = login("teacher_chem@university.edu", "Teacher123!")
    r = chem_teacher.post(f"/teacher/grading/{sid}", data={}, follow_redirects=False)
    assert r.status_code == 404


def test_teacher_can_still_open_their_own_exam():
    ids = make_exam("T-bio-own", course_code="BIO101")
    bio_teacher = login("teacher_bio@university.edu", "Teacher123!")
    assert bio_teacher.get(f"/teacher/questions?exam_id={ids['exam']}").status_code == 200


# ---------------------------------------------------------------- Autosave validation

def test_autosave_rejects_option_from_a_different_question():
    ids = make_exam("T-bad-option")
    other = make_exam("T-other-exam")
    sid = make_session(ids["exam"])
    student = login("student1@university.edu", "Student123!")
    assert autosave(student, sid, ids["mcq"], option_id=other["right"]).status_code == 400
    assert autosave(student, sid, other["mcq"], option_id=other["right"]).status_code == 400

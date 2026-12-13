"""Shared timing and grading rules.

Both the student pages (submit / timeout) and the teacher pages (manual
grading) use these functions, so the rules live in exactly one place.
"""
from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from app.models import (
    ExamSession, QuestionOption, StudentAnswer, QuestionTypeEnum,
)

# The browser auto-submits when its countdown reaches 00:00. This is the extra
# time (in seconds) we allow for a slow network before we call it "late".
GRACE_SECONDS = 15

CHOICE_TYPES = (QuestionTypeEnum.MULTIPLE_CHOICE, QuestionTypeEnum.TRUE_FALSE)
WRITTEN_TYPES = (QuestionTypeEnum.SHORT_ANSWER, QuestionTypeEnum.ESSAY)


def session_deadline(session: ExamSession, exam) -> datetime:
    """The moment this student's time is up (start time + exam duration)."""
    return session.started_at + timedelta(minutes=exam.duration_minutes)


def seconds_remaining(session: ExamSession, exam, now: datetime) -> int:
    return max(0, int((session_deadline(session, exam) - now).total_seconds()))


def is_past_deadline(session: ExamSession, exam, now: datetime) -> bool:
    """True once the time limit AND the small grace period are both over."""
    return now > session_deadline(session, exam) + timedelta(seconds=GRACE_SECONDS)


def has_text(answer) -> bool:
    return bool(answer and answer.text_response and answer.text_response.strip())


def grade_session(db: Session, session: ExamSession, now: datetime) -> None:
    """Score a session.

    - Multiple-choice / true-false answers are marked automatically.
    - Written answers are NEVER given automatic marks. A written answer with
      text stays ungraded until a teacher marks it; a blank one scores 0.
    - While any written answer is still waiting for a teacher, the session has
      no final score and no pass/fail result (both stay empty).

    This function can safely be run again after a teacher saves marks.
    The caller is responsible for db.commit().
    """
    exam = session.exam
    answers = {
        a.question_id: a
        for a in db.query(StudentAnswer).filter(StudentAnswer.session_id == session.id).all()
    }

    earned = 0.0
    possible = 0.0
    waiting_for_teacher = False

    for q in exam.questions:
        possible += q.points
        answer = answers.get(q.id)
        if answer is None:
            continue

        if q.type in CHOICE_TYPES:
            is_correct = False
            if answer.selected_option_id:
                option = db.get(QuestionOption, answer.selected_option_id)
                # The option must belong to THIS question, not some other one.
                is_correct = bool(option and option.question_id == q.id and option.is_correct)
            answer.points_awarded = q.points if is_correct else 0.0
        else:
            if not has_text(answer):
                answer.points_awarded = 0.0
            elif answer.points_awarded is None:
                waiting_for_teacher = True

        if answer.points_awarded is not None:
            earned += answer.points_awarded

    if waiting_for_teacher:
        session.total_score = None
        session.is_passed = None
        session.graded_at = None
    else:
        percentage = round(earned / possible * 100, 1) if possible > 0 else 0.0
        session.total_score = percentage
        session.is_passed = percentage >= exam.passing_score
        session.graded_at = now


def finalize_session(db: Session, session: ExamSession, final_status, now: datetime) -> None:
    """Close a session (SUBMITTED or TIMED_OUT) and grade the saved answers."""
    session.status = final_status
    # Never record a hand-in time later than the deadline.
    session.submitted_at = min(now, session_deadline(session, session.exam))
    grade_session(db, session, now)

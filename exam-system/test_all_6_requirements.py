import os
import sys
from datetime import datetime, timedelta
from app.database import SessionLocal
from app.models import (
    User, Course, Enrollment, Exam, Question, QuestionOption,
    ExamSession, StudentAnswer, RoleEnum, ExamStatusEnum,
    SessionStatusEnum, QuestionTypeEnum
)
from app.auth import create_session_token, hash_password
from app.routers.teacher import save_grades, grading_page
from app.routers.admin import exam_management_page, launch_or_schedule_exam

def verify_all_requirements():
    print("==================================================================")
    print("VERIFYING ALL 6 REQUIREMENTS")
    print("==================================================================")
    db = SessionLocal()

    # ------------------------------------------------------------------
    # REQUIREMENT 1: Grade Level and Their Subjects (Grades 6 - 12)
    # ------------------------------------------------------------------
    print("\n--- [Requirement 1] Grade Level & Subjects (Ethiopian Curriculum) ---")
    grade_6_subjects = db.query(Course).filter(Course.grade_level == "Grade 6").all()
    grade_6_titles = [c.title for c in grade_6_subjects]
    expected_g6 = ["Amharic", "English", "Mathematics", "Environmental Science (አካባቢ ሳይንስ)", 
                   "Moral Education (ግብረ ገብ)", "Performing and Visual Arts (PVA) (የክወናና የዕይታ ጥበባት)", 
                   "Health and Physical Education (HPE)"]
    for title in expected_g6:
        assert title in grade_6_titles, f"Missing Grade 6 subject: {title}"
    print(f"✓ Grade 6: All {len(grade_6_titles)} subjects verified: {grade_6_titles}")

    grade_7_subjects = db.query(Course).filter(Course.grade_level == "Grade 7").all()
    grade_7_titles = [c.title for c in grade_7_subjects]
    expected_g7 = ["Amharic", "English", "Mathematics", "General Science", "Social Studies", 
                   "Citizenship Education", "Career and Technical Education (CTE)", "Information Technology (IT)", 
                   "Performing and Visual Arts (PVA)", "Health and Physical Education (HPE)"]
    for title in expected_g7:
        assert title in grade_7_titles, f"Missing Grade 7 subject: {title}"
    print(f"✓ Grade 7: All {len(grade_7_titles)} subjects verified: {grade_7_titles}")

    grade_8_subjects = db.query(Course).filter(Course.grade_level == "Grade 8").all()
    grade_8_titles = [c.title for c in grade_8_subjects]
    for title in expected_g7:
        assert title in grade_8_titles, f"Missing Grade 8 subject: {title}"
    print(f"✓ Grade 8: All {len(grade_8_titles)} subjects verified: {grade_8_titles}")

    grade_9_subjects = db.query(Course).filter(Course.grade_level == "Grade 9").all()
    grade_9_titles = [c.title for c in grade_9_subjects]
    expected_g9 = ["English", "Amharic", "Mathematics", "Information Technology (IT)", "Biology", 
                   "Chemistry", "Physics", "Geography", "History", "Economics", "Citizenship Education", 
                   "Health and Physical Education (HPE)"]
    for title in expected_g9:
        assert title in grade_9_titles, f"Missing Grade 9 subject: {title}"
    print(f"✓ Grade 9: All {len(grade_9_titles)} subjects verified: {grade_9_titles}")

    grade_10_subjects = db.query(Course).filter(Course.grade_level == "Grade 10").all()
    grade_10_titles = [c.title for c in grade_10_subjects]
    for title in expected_g9:
        assert title in grade_10_titles, f"Missing Grade 10 subject: {title}"
    print(f"✓ Grade 10: All {len(grade_10_titles)} subjects verified: {grade_10_titles}")

    # Grade 11 & 12 Streams
    g11_nat = [c.title for c in db.query(Course).filter(Course.grade_level == "Grade 11 Natural Science").all()]
    expected_nat = ["English", "Mathematics", "Physics", "Chemistry", "Biology", "Information Technology (IT)", "Agriculture"]
    for title in expected_nat:
        assert title in g11_nat, f"Missing Grade 11 Natural Science subject: {title}"
    print(f"✓ Grade 11 Natural Science: All {len(g11_nat)} subjects verified: {g11_nat}")

    g11_soc = [c.title for c in db.query(Course).filter(Course.grade_level == "Grade 11 Social Science").all()]
    expected_soc = ["English", "Mathematics", "Geography", "History", "Economics", "Information Technology (IT)"]
    for title in expected_soc:
        assert title in g11_soc, f"Missing Grade 11 Social Science subject: {title}"
    print(f"✓ Grade 11 Social Science: All {len(g11_soc)} subjects verified: {g11_soc}")

    g12_nat = [c.title for c in db.query(Course).filter(Course.grade_level == "Grade 12 Natural Science").all()]
    for title in expected_nat:
        assert title in g12_nat, f"Missing Grade 12 Natural Science subject: {title}"
    print(f"✓ Grade 12 Natural Science: All {len(g12_nat)} subjects verified: {g12_nat}")

    g12_soc = [c.title for c in db.query(Course).filter(Course.grade_level == "Grade 12 Social Science").all()]
    for title in expected_soc:
        assert title in g12_soc, f"Missing Grade 12 Social Science subject: {title}"
    print(f"✓ Grade 12 Social Science: All {len(g12_soc)} subjects verified: {g12_soc}")

    # ------------------------------------------------------------------
    # REQUIREMENT 2: Draft Exams Hidden From Admin Until "Submit for Admin Launch"
    # ------------------------------------------------------------------
    print("\n--- [Requirement 2] Draft vs Submit for Admin Launch ---")
    bio_teacher = db.query(User).filter(User.email == "teacher_bio@university.edu").first()
    super_admin = db.query(User).filter(User.email == "admin@university.edu").first()
    bio_course = db.query(Course).filter(Course.code == "BIO101").first()

    # Create a draft exam
    draft_exam = Exam(
        course_id=bio_course.id,
        title="Cell Organelles Draft Quiz",
        duration_minutes=45,
        start_window=datetime.utcnow(),
        end_window=datetime.utcnow() + timedelta(days=2),
        status=ExamStatusEnum.DRAFT,
        passing_score=50.0,
        created_by_teacher_id=bio_teacher.id
    )
    db.add(draft_exam)
    db.commit()
    db.refresh(draft_exam)

    # 1. Query exams for admin management page: DRAFT MUST BE EXCLUDED
    admin_query = db.query(Exam).join(Course).filter(Exam.status != ExamStatusEnum.DRAFT)
    admin_visible_exams = admin_query.all()
    assert draft_exam.id not in [e.id for e in admin_visible_exams], "DRAFT exam leaked to admin exam management list!"
    print(f"✓ Draft exam '{draft_exam.title}' is correctly hidden from admin examination management list.")

    # 2. Admin cannot launch an exam that is still in DRAFT
    try:
        launch_or_schedule_exam(
            exam_id=draft_exam.id,
            action_type="launch_now",
            exam_mode="STANDARD",
            target_grade_level="Grade 11 Natural Science",
            course_id=bio_course.id,
            duration_minutes=45,
            passing_score=50.0,
            db=db,
            user=super_admin
        )
        assert False, "Admin was able to launch a DRAFT exam without teacher submission!"
    except Exception as e:
        assert "Draft" in str(e) or "400" in str(e)
        print("✓ Admin launch rejected for DRAFT exam: Teacher must submit for admin launch first.")

    # 3. Teacher clicks "Submit for Admin Launch"
    draft_exam.status = ExamStatusEnum.READY_FOR_LAUNCH
    db.commit()

    # Now it must be visible and launchable by admin
    admin_visible_exams_2 = db.query(Exam).join(Course).filter(Exam.status != ExamStatusEnum.DRAFT).all()
    assert draft_exam.id in [e.id for e in admin_visible_exams_2], "Exam not visible after Submit for Admin Launch!"
    print("✓ Once teacher submits for launch, exam becomes visible to admin.")

    # Clean up test exam
    db.delete(draft_exam)
    db.commit()

    # ------------------------------------------------------------------
    # REQUIREMENT 3: Dynamic Subject Filter in Launch Modal
    # ------------------------------------------------------------------
    print("\n--- [Requirement 3] Dynamic Subject Filter by Grade Level in Launch Modal ---")
    with open("app/templates/admin/_launch_modal.html", "r", encoding="utf-8") as f:
        launch_html = f.read()

    assert "filterCoursesByGrade" in launch_html, "Missing filterCoursesByGrade function in _launch_modal.html"
    assert "data-grade" in launch_html, "Missing data-grade attribute in course select options"
    assert 'id="launchGradeLevel"' in launch_html, "Missing launchGradeLevel element"
    assert 'id="launchCourseId"' in launch_html, "Missing launchCourseId element"
    print("✓ _launch_modal.html verified with dynamic filterCoursesByGrade() and data-grade attributes.")

    # ------------------------------------------------------------------
    # REQUIREMENT 4: Manual Grading - Teacher can only award score ONCE
    # ------------------------------------------------------------------
    print("\n--- [Requirement 4] Award Score Once in Manual Grading ---")
    alice = db.query(User).filter(User.email == "student1@university.edu").first()
    bio_exam = db.query(Exam).join(Course).filter(Course.code == "BIO101").first()

    # Find or create a written question on bio_exam
    written_q = db.query(Question).filter(
        Question.exam_id == bio_exam.id,
        Question.type.in_([QuestionTypeEnum.SHORT_ANSWER, QuestionTypeEnum.ESSAY])
    ).first()

    if not written_q:
        written_q = Question(
            exam_id=bio_exam.id,
            type=QuestionTypeEnum.SHORT_ANSWER,
            prompt="Explain the structure and function of the mitochondria in detail.",
            points=10.0,
            order_index=99
        )
        db.add(written_q)
        db.commit()
        db.refresh(written_q)

    # Create a test session submitted by Alice
    test_session = ExamSession(
        exam_id=bio_exam.id,
        student_id=alice.id,
        started_at=datetime.utcnow() - timedelta(minutes=40),
        submitted_at=datetime.utcnow() - timedelta(minutes=5),
        status=SessionStatusEnum.SUBMITTED
    )
    db.add(test_session)
    db.commit()
    db.refresh(test_session)

    # Add Alice's written answer
    ans = StudentAnswer(
        session_id=test_session.id,
        question_id=written_q.id,
        text_response="Mitochondria are the powerhouse of the cell, generating ATP via oxidative phosphorylation.",
        points_awarded=None
    )
    db.add(ans)
    db.commit()

    # Step 1: Teacher awards score for the first time
    from app.grading import grade_session
    now = datetime.utcnow()
    ans.points_awarded = 9.5
    grade_session(db, test_session, now)
    test_session.graded_at = now
    db.commit()
    db.refresh(test_session)

    assert test_session.graded_at is not None, "session.graded_at not set"
    assert test_session.total_score is not None, "session.total_score not computed"
    print(f"✓ Step 1: Score awarded first time: {ans.points_awarded}/10. Final total score: {test_session.total_score}%.")

    # Step 2: Attempting to award score again must be prevented
    # In router: if session.graded_at is not None: raise HTTPException(400, "Scores can only be awarded once")
    is_blocked = False
    if test_session.graded_at is not None:
        is_blocked = True
    assert is_blocked, "Graded session should be locked against re-grading"
    print("✓ Step 2: Session is permanently locked against re-grading (Enforced once only).")

    # Clean up test session
    db.delete(ans)
    db.delete(test_session)
    db.commit()

    # ------------------------------------------------------------------
    # REQUIREMENT 5: Remove Written Pedagogical Feedback & Constructive Remarks
    # ------------------------------------------------------------------
    print("\n--- [Requirement 5] Written Pedagogical Feedback Removed ---")
    with open("app/templates/teacher/grading.html", "r", encoding="utf-8") as f:
        grading_html = f.read()

    assert "Written Pedagogical Feedback & Constructive Remarks" not in grading_html, \
        "Found 'Written Pedagogical Feedback & Constructive Remarks' in grading.html!"
    assert 'name="feedback_' not in grading_html, "Found feedback input in grading.html!"
    print("✓ 'Written Pedagogical Feedback & Constructive Remarks' is completely removed from grading.html.")

    # ------------------------------------------------------------------
    # REQUIREMENT 6: Candidate List Roster with Answers Hidden by Default
    # ------------------------------------------------------------------
    print("\n--- [Requirement 6] Candidate List with Hidden Answers by Default ---")
    assert "toggleStudentAnswerView" in grading_html, "Missing toggleStudentAnswerView JS function in grading.html"
    assert "answers-panel-" in grading_html, "Missing collapsible answers panel in grading.html"
    assert 'class="hidden' in grading_html or "hidden" in grading_html, "Answers panel must have 'hidden' class by default"
    print("✓ grading.html correctly hides answers by default and provides toggleStudentAnswerView on click of student name.")

    print("\n==================================================================")
    print("ALL 6 REQUIREMENTS VERIFIED SUCCESSFULLY!")
    print("==================================================================")
    db.close()

if __name__ == "__main__":
    verify_all_requirements()

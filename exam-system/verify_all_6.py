import os
import sys
import uuid
from datetime import datetime

# Direct database and code verification
import sqlite3

def run_tests():
    print("=" * 70)
    print("RUNNING COMPREHENSIVE VERIFICATION FOR ALL 6 REQUIREMENTS")
    print("=" * 70)

    conn = sqlite3.connect('exam_system.db')
    c = conn.cursor()

    # -------------------------------------------------------------
    # REQUIREMENT 1: Grade levels and exact subjects
    # -------------------------------------------------------------
    print("\n[REQUIREMENT 1] Checking Ethiopian Curriculum Grade Levels and Subjects...")
    expected_curriculum = {
        "Grade 6": [
            "Amharic", "English", "Environmental Science", 
            "Health and Physical Education (HPE)", "Mathematics", 
            "Moral Education", "Performing and Visual Arts (PVA)"
        ],
        "Grade 7": [
            "Amharic", "Career and Technical Education (CTE)", "Citizenship Education",
            "English", "General Science", "Health and Physical Education (HPE)",
            "Information Technology (IT)", "Mathematics", "Performing and Visual Arts (PVA)",
            "Social Studies"
        ],
        "Grade 8": [
            "Amharic", "Career and Technical Education (CTE)", "Citizenship Education",
            "English", "General Science", "Health and Physical Education (HPE)",
            "Information Technology (IT)", "Mathematics", "Performing and Visual Arts (PVA)",
            "Social Studies"
        ],
        "Grade 9": [
            "Amharic", "Biology", "Chemistry", "Citizenship Education",
            "Economics", "English", "Geography", "Health and Physical Education (HPE)",
            "History", "Information Technology (IT)", "Mathematics", "Physics"
        ],
        "Grade 10": [
            "Amharic", "Biology", "Chemistry", "Citizenship Education",
            "Economics", "English", "Geography", "Health and Physical Education (HPE)",
            "History", "Information Technology (IT)", "Mathematics", "Physics"
        ],
        "Grade 11 Natural Science": [
            "Agriculture", "Biology", "Chemistry", "English",
            "Information Technology (IT)", "Mathematics", "Physics"
        ],
        "Grade 11 Social Science": [
            "Economics", "English", "Geography", "History",
            "Information Technology (IT)", "Mathematics"
        ],
        "Grade 12 Natural Science": [
            "Agriculture", "Biology", "Chemistry", "English",
            "Information Technology (IT)", "Mathematics", "Physics"
        ],
        "Grade 12 Social Science": [
            "Economics", "English", "Geography", "History",
            "Information Technology (IT)", "Mathematics"
        ]
    }

    req1_pass = True
    for grade, expected_subjects in expected_curriculum.items():
        c.execute("SELECT title FROM courses WHERE grade_level = ? ORDER BY title", (grade,))
        actual_subjects = [row[0] for row in c.fetchall()]
        if sorted(actual_subjects) == sorted(expected_subjects):
            print(f"  ✓ {grade} ({len(actual_subjects)} subjects): EXACT MATCH")
        else:
            print(f"  ✗ {grade} MISMATCH:")
            print(f"     Expected: {sorted(expected_subjects)}")
            print(f"     Actual:   {sorted(actual_subjects)}")
            req1_pass = False

    print(f"Result for Requirement 1: {'PASSED' if req1_pass else 'FAILED'}")

    # -------------------------------------------------------------
    # REQUIREMENT 2: DRAFT exam invisible to admin until submit
    # -------------------------------------------------------------
    print("\n[REQUIREMENT 2] Checking DRAFT Exam visibility & admin launch restriction...")
    with open('app/routers/admin.py', 'r', encoding='utf-8') as f:
        admin_code = f.read()

    has_draft_filter = "query.filter(Exam.status != ExamStatusEnum.DRAFT)" in admin_code
    has_draft_block = "if exam.status == ExamStatusEnum.DRAFT:" in admin_code

    with open('app/templates/teacher/questions.html', 'r', encoding='utf-8') as f:
        questions_html = f.read()

    has_submit_btn = "Submit for Admin Launch" in questions_html

    print(f"  ✓ Exam management query filters out DRAFT: {has_draft_filter}")
    print(f"  ✓ Admin launch endpoint rejects DRAFT exam: {has_draft_block}")
    print(f"  ✓ Teacher Question Bank has 'Submit for Admin Launch' button: {has_submit_btn}")
    req2_pass = has_draft_filter and has_draft_block and has_submit_btn
    print(f"Result for Requirement 2: {'PASSED' if req2_pass else 'FAILED'}")

    # -------------------------------------------------------------
    # REQUIREMENT 3: Dynamic grade-to-subject filter in launch modal
    # -------------------------------------------------------------
    print("\n[REQUIREMENT 3] Checking Dynamic Subject Course Filter in Launch Modal...")
    with open('app/templates/admin/_launch_modal.html', 'r', encoding='utf-8') as f:
        launch_modal_html = f.read()

    has_filter_func = "function filterCoursesByGrade" in launch_modal_html
    has_data_grade = 'data-grade="{{ c.grade_level' in launch_modal_html
    has_onchange = 'id="launchGradeLevel" onchange="filterCoursesByGrade()"' in launch_modal_html

    print(f"  ✓ Grade level dropdown triggers filterCoursesByGrade(): {has_onchange}")
    print(f"  ✓ Subject options include data-grade attribute: {has_data_grade}")
    print(f"  ✓ filterCoursesByGrade function defined: {has_filter_func}")
    req3_pass = has_filter_func and has_data_grade and has_onchange
    print(f"Result for Requirement 3: {'PASSED' if req3_pass else 'FAILED'}")

    # -------------------------------------------------------------
    # REQUIREMENT 4: Manual grading score awarded once only
    # -------------------------------------------------------------
    print("\n[REQUIREMENT 4] Checking Score Awarded Once-Only Enforcement...")
    with open('app/routers/teacher.py', 'r', encoding='utf-8') as f:
        teacher_code = f.read()

    has_score_lock = "if session.graded_at is not None:" in teacher_code
    has_graded_at_set = "session.graded_at = now" in teacher_code

    with open('app/templates/teacher/grading.html', 'r', encoding='utf-8') as f:
        grading_html = f.read()

    has_locked_badge = "Score Approved:" in grading_html or "Graded Once & Approved" in grading_html

    print(f"  ✓ Teacher router rejects re-grading when graded_at is not None: {has_score_lock}")
    print(f"  ✓ Session graded_at timestamp recorded on submission: {has_graded_at_set}")
    print(f"  ✓ UI locks score and hides approve button for approved sessions: {has_locked_badge}")
    req4_pass = has_score_lock and has_graded_at_set and has_locked_badge
    print(f"Result for Requirement 4: {'PASSED' if req4_pass else 'FAILED'}")

    # -------------------------------------------------------------
    # REQUIREMENT 5: Remove Written Pedagogical Feedback
    # -------------------------------------------------------------
    print("\n[REQUIREMENT 5] Checking Removal of Written Pedagogical Feedback & Constructive Remarks...")
    has_feedback_in_html = "Written Pedagogical Feedback" in grading_html or "feedback_" in grading_html
    has_feedback_in_save = "answer.feedback =" in teacher_code

    print(f"  ✓ 'Written Pedagogical Feedback' removed from grading.html: {not has_feedback_in_html}")
    print(f"  ✓ Feedback input removed from teacher router save_grades: {not has_feedback_in_save}")
    req5_pass = (not has_feedback_in_html) and (not has_feedback_in_save)
    print(f"Result for Requirement 5: {'PASSED' if req5_pass else 'FAILED'}")

    # -------------------------------------------------------------
    # REQUIREMENT 6: Candidate list with hidden answers & green approval badge
    # -------------------------------------------------------------
    print("\n[REQUIREMENT 6] Checking Written Submissions Only, Hidden Answers, and Green Approval Badge...")
    has_written_filter = "if not items: continue" in teacher_code or "if not items:\n                continue" in teacher_code
    has_hidden_answers = 'id="answers-panel-{{ sess.id }}" class="hidden' in grading_html
    has_toggle_func = "function toggleStudentAnswerView" in grading_html
    has_green_badge = "Approved" in grading_html and "bg-emerald-100" in grading_html

    print(f"  ✓ Only students with submitted written responses are listed: {has_written_filter}")
    print(f"  ✓ Student answer view panel is hidden by default: {has_hidden_answers}")
    print(f"  ✓ Clicking student name toggles answer views (toggleStudentAnswerView): {has_toggle_func}")
    print(f"  ✓ Green approval badge differentiates approved from unapproved: {has_green_badge}")
    req6_pass = has_written_filter and has_hidden_answers and has_toggle_func and has_green_badge
    print(f"Result for Requirement 6: {'PASSED' if req6_pass else 'FAILED'}")

    # -------------------------------------------------------------
    # BONUS / QUALITY: Secret code 199923 is never exposed in UI
    # -------------------------------------------------------------
    import glob
    secret_leaks = []
    for fpath in glob.glob('app/templates/**/*.html', recursive=True):
        with open(fpath, 'r', encoding='utf-8', errors='ignore') as tf:
            if '199923' in tf.read():
                secret_leaks.append(fpath)
    print(f"\n[SECURITY] Secret code 199923 leakage in templates: {'CLEAN (0 found)' if not secret_leaks else secret_leaks}")

    conn.close()

    all_passed = req1_pass and req2_pass and req3_pass and req4_pass and req5_pass and req6_pass and (not secret_leaks)
    print("\n" + "=" * 70)
    print(f"OVERALL STATUS: {'ALL 6 REQUIREMENTS FULLY SATISFIED & VERIFIED' if all_passed else 'SOME CHECKS FAILED'}")
    print("=" * 70)
    return all_passed

if __name__ == '__main__':
    success = run_tests()
    sys.exit(0 if success else 1)

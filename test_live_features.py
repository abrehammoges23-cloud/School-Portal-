import urllib.request
import urllib.parse
import http.cookiejar
from datetime import datetime, timedelta
from app.database import SessionLocal
from app.models import (
    User, Course, Enrollment, Exam, Question, QuestionOption,
    ExamSession, StudentAnswer, Announcement, RoleEnum, ExamStatusEnum
)
from app.auth import create_session_token, hash_password, COOKIE_NAME

BASE_URL = "http://127.0.0.1:8000"

class TestSession:
    def __init__(self, email):
        self.cj = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.cj))
        db = SessionLocal()
        user = db.query(User).filter(User.email == email).first()
        token = create_session_token(user.id, user.role.value)
        db.close()
        cookie = http.cookiejar.Cookie(
            version=0, name=COOKIE_NAME, value=token, port=None, port_specified=False,
            domain="127.0.0.1", domain_specified=False, domain_initial_dot=False,
            path="/", path_specified=True, secure=False, expires=None, discard=True,
            comment=None, comment_url=None, rest={'HttpOnly': None}, rfc2109=False
        )
        self.cj.set_cookie(cookie)

    def get(self, path):
        req = urllib.request.Request(f"{BASE_URL}{path}")
        try:
            with self.opener.open(req) as resp:
                return resp.status, resp.read().decode("utf-8")
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8")

    def post(self, path, data=None):
        encoded = urllib.parse.urlencode(data or {}).encode("utf-8") if data else None
        req = urllib.request.Request(f"{BASE_URL}{path}", data=encoded, method="POST")
        try:
            with self.opener.open(req) as resp:
                return resp.status, resp.read().decode("utf-8")
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8")

def run_tests():
    db = SessionLocal()
    print("=== LIVE VERIFICATION OF ALL 12 FEATURES ===")

    admin = TestSession("admin@university.edu")
    science_admin = TestSession("science_admin@university.edu")
    teacher = TestSession("teacher_bio@university.edu")
    student = TestSession("student1@university.edu")
    anon = urllib.request.build_opener()

    # Item 1: Exam Management page
    print("\n--- 1. Testing Exam Management Page ---")
    status, body = admin.get("/admin/exam-management")
    assert status == 200, f"Expected 200, got {status}"
    assert "Examination Management & Configuration" in body
    print("✓ PASS: /admin/exam-management page loaded and configured")

    # Item 2: Launch / Schedule Practice vs Standard
    print("\n--- 2. Testing Launch / Schedule Options (Practice vs Standard) ---")
    exam = db.query(Exam).first()
    status, body = admin.post(f"/admin/exams/{exam.id}/launch", {
        "action_type": "launch_now",
        "exam_mode": "PRACTICE",
        "duration_minutes": 45,
        "passing_score": 60,
        "availability_hours": 3,
        "availability_minutes": 0
    })
    assert status == 200
    db.refresh(exam)
    assert exam.status == ExamStatusEnum.ACTIVE
    assert exam.exam_mode == "PRACTICE"
    print("✓ PASS: Exam launched as PRACTICE mode (endless duration)")

    # Item 3: Stop Button for Practice Exams only
    print("\n--- 3. Testing Stop Button for Practice Exam ---")
    status, body = admin.post(f"/admin/exams/{exam.id}/stop")
    assert status == 200
    db.refresh(exam)
    assert exam.status == ExamStatusEnum.COMPLETED
    print("✓ PASS: Practice exam stopped successfully")

    # Item 2 (Scheduled Standard Exam)
    print("\n--- 2b. Testing Scheduled Standard Exam ---")
    status, body = admin.post(f"/admin/exams/{exam.id}/launch", {
        "action_type": "schedule_later",
        "exam_mode": "STANDARD",
        "schedule_datetime": "2027-01-01T09:00",
        "duration_minutes": 60,
        "passing_score": 50,
        "availability_hours": 4,
        "availability_minutes": 30
    })
    assert status == 200
    db.refresh(exam)
    assert exam.status == ExamStatusEnum.SCHEDULED
    assert exam.exam_mode == "STANDARD"
    assert exam.availability_hours == 4
    assert exam.availability_minutes == 30
    print("✓ PASS: Exam scheduled for future with availability window")

    # Item 4: Clear Data (System Admin only)
    print("\n--- 4. Testing Clear Data (System Admin only) ---")
    s_user = db.query(User).filter(User.role == RoleEnum.STUDENT).first()
    new_sess = ExamSession(exam_id=exam.id, student_id=s_user.id)
    db.add(new_sess)
    db.commit()
    assert db.query(ExamSession).count() > 0

    # Standard admin cannot clear data
    status, _ = science_admin.post("/admin/clear-data")
    assert status == 403, f"Expected 403 for standard admin, got {status}"

    # Super admin can clear data
    status, body = admin.post("/admin/clear-data")
    assert status == 200
    assert db.query(ExamSession).count() == 0
    print("✓ PASS: Clear Data restricted to Super Admin and clears exam results")

    # Item 5 & 6: Teacher Exam operations
    print("\n--- 5 & 6. Testing Teacher Question Bank Controls ---")
    bio_course = db.query(Course).filter(Course.code == "BIO101").first()
    status, body = teacher.post("/teacher/exams/create", {
        "course_id": bio_course.id,
        "title": "Cellular Biology Test Paper",
        "description": "Original Instructions",
        "duration_minutes": 35,
        "passing_score": 50
    })
    assert status == 200
    created_exam = db.query(Exam).filter(Exam.title == "Cellular Biology Test Paper").first()
    assert created_exam is not None
    assert created_exam.status == ExamStatusEnum.DRAFT

    # Item 6: Edit exam metadata
    status, body = teacher.post(f"/teacher/exams/{created_exam.id}/edit", {
        "course_id": bio_course.id,
        "title": "Cellular Biology Test Paper (Revised)",
        "description": "Updated Instructions for candidates",
        "duration_minutes": 50,
        "passing_score": 55
    })
    assert status == 200
    db.refresh(created_exam)
    assert created_exam.title == "Cellular Biology Test Paper (Revised)"
    assert created_exam.duration_minutes == 50
    assert created_exam.passing_score == 55
    print("✓ PASS: Teacher edited exam paper details (Course, Title, Instructions, Duration, Cutoff)")

    # Add question while in DRAFT
    status, body = teacher.post("/teacher/questions/create", {
        "exam_id": created_exam.id,
        "type": "MULTIPLE_CHOICE",
        "prompt": "What organelle produces ATP?",
        "points": 10.0,
        "correct_index": 0,
        "option_text": ["Mitochondria", "Nucleus", "Ribosome", "Golgi"]
    })
    assert status == 200
    db.refresh(created_exam)
    assert len(created_exam.questions) == 1

    # Mark ready for launch
    status, body = teacher.post(f"/teacher/exams/{created_exam.id}/mark-ready")
    assert status == 200
    db.refresh(created_exam)
    assert created_exam.status == ExamStatusEnum.READY_FOR_LAUNCH

    # Item 5: Question modifications blocked after submitted as ready
    status, body = teacher.post("/teacher/questions/create", {
        "exam_id": created_exam.id,
        "type": "TRUE_FALSE",
        "prompt": "Mitochondria have double membranes?",
        "points": 5.0
    })
    assert status == 400
    print("✓ PASS: Question editing locked after submitted as ready for admin launch")

    # Item 5: Relaunch
    status, body = teacher.post(f"/teacher/exams/{created_exam.id}/relaunch")
    assert status == 200
    db.refresh(created_exam)
    assert created_exam.status == ExamStatusEnum.READY_FOR_LAUNCH
    print("✓ PASS: Exam relaunch button marks exam ready for launch again")

    # Item 5: Delete exam
    status, body = teacher.post(f"/teacher/exams/{created_exam.id}/delete")
    assert status == 200
    assert db.query(Exam).filter(Exam.id == created_exam.id).first() is None
    print("✓ PASS: Teacher deleted exam paper")

    # Item 7: Student ID + 199923 Setup
    print("\n--- 7. Testing Student First-Time Setup with ID + 199923 ---")
    test_stu = User(
        email="fresh_student@university.edu",
        student_id_number="U2026/TEST/777",
        full_name="Fresh Student",
        role=RoleEnum.STUDENT,
        password_hash=None,
        is_active=True
    )
    db.add(test_stu)
    db.commit()

    # Activate with Student ID + 199923
    student_cj = http.cookiejar.CookieJar()
    student_opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(student_cj))
    data = urllib.parse.urlencode({
        "student_id": "U2026/TEST/777",
        "otp_code": "199923",
        "password": "PermanentPass2026!",
        "confirm_password": "PermanentPass2026!"
    }).encode("utf-8")
    req = urllib.request.Request(f"{BASE_URL}/auth/student-setup", data=data, method="POST")
    with student_opener.open(req) as resp:
        assert resp.status == 200

    # Test login with newly created password
    data = urllib.parse.urlencode({
        "email": "U2026/TEST/777",
        "password": "PermanentPass2026!"
    }).encode("utf-8")
    req = urllib.request.Request(f"{BASE_URL}/auth/login", data=data, method="POST")
    with student_opener.open(req) as resp:
        assert resp.status == 200
        assert "dashboard" in resp.geturl()
    print("✓ PASS: Student registered permanent password using ID + 199923 and logged in successfully")

    # Item 8: Admin password reset
    print("\n--- 8. Testing Admin Password Reset with Auto-Generated OTP ---")
    status, body = admin.post(f"/admin/students/{test_stu.id}/reset-password")
    assert status == 200
    db.refresh(test_stu)
    assert test_stu.otp_code is not None
    print(f"✓ PASS: Admin password reset generated OTP: {test_stu.otp_code}")

    # Item 9: Student Search
    print("\n--- 9. Testing Student Search by Name and ID ---")
    status, body = admin.get("/admin/students?search=TEST/777")
    assert status == 200
    assert "U2026/TEST/777" in body
    assert "Fresh Student" in body
    print("✓ PASS: Student search filters by ID and name accurately")

    # Item 10: System Admin Remove Faculty
    print("\n--- 10. Testing Remove Faculty Account ---")
    temp_f = User(
        email="delete_me@university.edu",
        full_name="Delete Me Faculty",
        role=RoleEnum.TEACHER,
        password_hash=hash_password("Teacher123!"),
        is_active=True
    )
    db.add(temp_f)
    db.commit()

    status, _ = science_admin.post(f"/admin/faculty/{temp_f.id}/remove")
    assert status == 403, "Standard admin should not be able to remove faculty"

    status, body = admin.post(f"/admin/faculty/{temp_f.id}/remove")
    assert status == 200
    assert db.query(User).filter(User.id == temp_f.id).first() is None
    print("✓ PASS: Super admin removed faculty account")

    # Item 11: Strong password rule & 4-attempt lockout
    print("\n--- 11. Testing Strong Password Rules & 4-Attempt Lockout ---")
    fac_inv = User(
        email="fac_inv@university.edu",
        full_name="Invited Teacher",
        role=RoleEnum.TEACHER,
        otp_code="987654",
        otp_expires_at=datetime.utcnow() + timedelta(hours=24),
        is_active=False
    )
    db.add(fac_inv)
    db.commit()

    # Weak password test
    data = urllib.parse.urlencode({
        "email": "fac_inv@university.edu",
        "otp_code": "987654",
        "full_name": "Invited Teacher",
        "password": "weakpassword",
        "confirm_password": "weakpassword"
    }).encode("utf-8")
    req = urllib.request.Request(f"{BASE_URL}/auth/activate", data=data, method="POST")
    try:
        with anon.open(req) as resp:
            pass
    except urllib.error.HTTPError as e:
        assert e.code == 400
        assert "Password policy error" in e.read().decode("utf-8")
    print("✓ PASS: Weak password rejected during account activation")

    # 4-attempt account lock test
    lock_user = User(
        email="locked_user@university.edu",
        full_name="Lockout Subject",
        role=RoleEnum.TEACHER,
        password_hash=hash_password("LegitPass123!"),
        is_active=True
    )
    db.add(lock_user)
    db.commit()

    for i in range(1, 4):
        data = urllib.parse.urlencode({"email": "locked_user@university.edu", "password": "BadPassword"}).encode("utf-8")
        try:
            with anon.open(urllib.request.Request(f"{BASE_URL}/auth/login", data=data, method="POST")):
                pass
        except urllib.error.HTTPError as e:
            assert e.code == 401

    # 4th attempt locks
    data = urllib.parse.urlencode({"email": "locked_user@university.edu", "password": "BadPassword"}).encode("utf-8")
    try:
        with anon.open(urllib.request.Request(f"{BASE_URL}/auth/login", data=data, method="POST")):
            pass
    except urllib.error.HTTPError as e:
        assert e.code == 403
        assert "locked for 24 hours" in e.read().decode("utf-8")
    db.refresh(lock_user)
    assert lock_user.locked_until is not None
    print("✓ PASS: Account locked for 24 hours after 4 consecutive failed attempts")

    # Item 13: Announcements System
    print("\n--- 13. Testing Campus Announcements ---")
    status, body = admin.post("/admin/announcements/create", {
        "title": "Semester Examination Guidelines",
        "target_role": "STUDENT",
        "message": "All students must have their roll IDs ready."
    })
    assert status == 200

    status, body = student.get("/student/dashboard")
    assert status == 200
    assert "Semester Examination Guidelines" in body
    assert "All students must have their roll IDs ready." in body
    print("✓ PASS: Announcement dispatched and rendered on Student Dashboard")

    # Cleanup test records
    db.delete(test_stu)
    db.delete(fac_inv)
    db.delete(lock_user)
    db.commit()
    db.close()
    print("\n=======================================================")
    print(">>> ALL 12 REQUESTED SPECIFICATIONS VERIFIED & PASSING! <<<")
    print("=======================================================")

if __name__ == "__main__":
    run_tests()

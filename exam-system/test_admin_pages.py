"""Checks for the separate Student Database and Faculty Directory admin pages.

Run with:   python -m pytest test_admin_pages.py -v
Uses a temporary database, so your real exam_system.db is never touched.
"""
import os
import tempfile

# Must be set BEFORE the app is imported, so the app uses a throwaway database.
os.environ.setdefault("EXAM_DB_PATH", os.path.join(tempfile.mkdtemp(), "test_admin.db"))

import pytest
from fastapi.testclient import TestClient

from main import app

STUDENT_HEADING = "Pre-Registered Student Master Database"
FACULTY_HEADING = "Faculty Directory (Teachers & Administrators)"


@pytest.fixture(scope="module", autouse=True)
def running_app():
    with TestClient(app):  # runs startup: creates + seeds the database
        yield


def login(email, password):
    client = TestClient(app)
    r = client.post("/auth/login", data={"email": email, "password": password}, follow_redirects=False)
    assert r.status_code == 302
    return client


def super_admin():
    return login("admin@university.edu", "Admin123!")


def science_admin():
    return login("science_admin@university.edu", "Admin123!")


def test_dashboard_has_buttons_but_no_longer_contains_the_two_big_sections():
    html = super_admin().get("/admin/dashboard").text
    assert 'href="/admin/students"' in html and "Student Database" in html
    assert 'href="/admin/faculty"' in html and "Faculty Directory" in html
    # Existing buttons are still there
    assert 'href="/supervise"' in html and 'href="/reports"' in html
    # The two big sections were moved out
    assert STUDENT_HEADING not in html
    assert FACULTY_HEADING not in html


def test_student_database_is_its_own_page():
    r = super_admin().get("/admin/students")
    assert r.status_code == 200
    assert STUDENT_HEADING in r.text
    assert "Alice Johnson" in r.text
    assert FACULTY_HEADING not in r.text
    assert 'href="/admin/dashboard"' in r.text  # way back


def test_faculty_directory_is_its_own_page():
    r = super_admin().get("/admin/faculty")
    assert r.status_code == 200
    assert FACULTY_HEADING in r.text
    assert "Dr. Gregor Mendel" in r.text
    assert STUDENT_HEADING not in r.text
    assert 'href="/admin/dashboard"' in r.text


def test_standard_admin_only_sees_their_own_department_on_both_pages():
    admin = science_admin()  # Natural Sciences
    students = admin.get("/admin/students")
    faculty = admin.get("/admin/faculty")
    assert students.status_code == 200 and faculty.status_code == 200
    assert "Alice Johnson" in students.text            # Natural Sciences student
    assert "Charlie Davis" not in students.text        # Social Sciences student
    assert "Dr. Gregor Mendel" in faculty.text         # Natural Sciences teacher
    assert "Prof. Alexander Humboldt" not in faculty.text  # Social Sciences teacher


@pytest.mark.parametrize("path", ["/admin/students", "/admin/faculty"])
def test_teachers_and_students_cannot_open_the_admin_pages(path):
    assert login("teacher_bio@university.edu", "Teacher123!").get(path).status_code == 403
    assert login("student1@university.edu", "Student123!").get(path).status_code == 403


def test_roster_sync_returns_to_the_student_page_with_the_success_banner():
    admin = super_admin()
    r = admin.post("/admin/students/sync-roster", data={}, follow_redirects=False)
    assert r.status_code == 302
    assert r.headers["location"].startswith("/admin/students?synced=")
    page = admin.get(r.headers["location"])
    assert page.status_code == 200 and "Student Roster Synchronized" in page.text


def test_inviting_faculty_returns_to_the_faculty_page_with_the_otp_banner():
    admin = super_admin()
    r = admin.post(
        "/admin/users/create",
        data={"email": "new.math.teacher@university.edu", "role": "TEACHER", "subject": "Mathematics"},
        follow_redirects=False,
    )
    assert r.status_code == 302
    assert r.headers["location"].startswith("/admin/faculty?new_user_email=")
    page = admin.get(r.headers["location"])
    assert page.status_code == 200
    assert "OTP Invitation Created" in page.text
    assert "new.math.teacher@university.edu" in page.text


def test_standard_admin_still_cannot_invite_faculty():
    r = science_admin().post(
        "/admin/users/create",
        data={"email": "x@university.edu", "role": "TEACHER", "subject": "Mathematics"},
        follow_redirects=False,
    )
    assert r.status_code == 403

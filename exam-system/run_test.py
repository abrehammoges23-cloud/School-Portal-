import urllib.request, urllib.parse, http.cookiejar, json

BASE = 'http://127.0.0.1:8000'
jar = http.cookiejar.CookieJar()
opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))

def post(url, data):
    d = urllib.parse.urlencode(data).encode()
    req = urllib.request.Request(BASE + url, data=d, method='POST')
    req.add_header('Content-Type', 'application/x-www-form-urlencoded')
    try:
        r = opener.open(req)
        return r.getcode(), r.read(2000).decode('utf-8','ignore')
    except urllib.error.HTTPError as e:
        return e.code, e.read(500).decode('utf-8','ignore')
    except Exception as e:
        return 0, str(e)

def get(url):
    try:
        r = opener.open(BASE + url)
        return r.getcode(), r.read(3000).decode('utf-8','ignore')
    except urllib.error.HTTPError as e:
        return e.code, e.read(500).decode('utf-8','ignore')
    except Exception as e:
        return 0, str(e)

print("=" * 60)
print("SmartExam Feature Verification Test")
print("=" * 60)

# Login as super admin
code, body = post('/auth/login', {'email': 'admin@school.edu', 'password': 'Admin@2026!'})
print(f"[1] Admin login: {code}")

# Test admin dashboard
code, body = get('/admin/dashboard')
has_supervise = 'Supervise Live Exams' in body
has_exam_mgmt = 'Exam Management' in body
has_clear = 'Clear Data' in body
print(f"[2] Admin dashboard: {code}, Supervise:{has_supervise}, ExamMgmt:{has_exam_mgmt}, ClearData:{has_clear}")

# Test exam management (should not show DRAFT)
code, body = get('/admin/exam-management')
print(f"[3] Exam management page: {code}")
# DRAFT text shouldn't be in launch context
has_draft_btn = 'Cannot launch exam in Draft' in body or 'All Submitted Exams' in body
print(f"    Has draft-block logic: {has_draft_btn}")

# Test faculty page
code, body = get('/admin/faculty')
has_reset = 'reset-password' in body or 'Password Reset' in body
print(f"[4] Faculty page: {code}, Has password reset: {has_reset}")

# Test students page
code, body = get('/admin/students')
has_subjects = 'Subjects' in body or 'subject' in body.lower()
print(f"[5] Students page: {code}, Has subjects: {has_subjects}")

# Check no 199923 anywhere in templates
import os, glob
found_secret = []
for f in glob.glob('app/templates/**/*.html', recursive=True):
    with open(f, encoding='utf-8', errors='ignore') as fh:
        content = fh.read()
        if '199923' in content:
            found_secret.append(f)
print(f"[6] Secret code 199923 in templates: {found_secret or 'NONE - GOOD'}")

# Login as teacher
jar2 = http.cookiejar.CookieJar()
opener2 = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar2))
def post2(url, data):
    d = urllib.parse.urlencode(data).encode()
    req = urllib.request.Request(BASE + url, data=d, method='POST')
    req.add_header('Content-Type', 'application/x-www-form-urlencoded')
    try:
        r = opener2.open(req)
        return r.getcode(), r.read(2000).decode('utf-8','ignore')
    except urllib.error.HTTPError as e:
        return e.code, e.read(500).decode('utf-8','ignore')
    except Exception as e:
        return 0, str(e)
def get2(url):
    try:
        r = opener2.open(BASE + url)
        return r.getcode(), r.read(3000).decode('utf-8','ignore')
    except urllib.error.HTTPError as e:
        return e.code, e.read(500).decode('utf-8','ignore')
    except Exception as e:
        return 0, str(e)

# Try to find a teacher account
from app.database import SessionLocal
from app.models import User, RoleEnum, Exam, ExamStatusEnum, Course
db = SessionLocal()
teacher = db.query(User).filter(User.role == RoleEnum.TEACHER).first()
if teacher:
    print(f"[7] Found teacher: {teacher.full_name} ({teacher.email})")
    # Check teacher's question bank for auto-save indicator
    code2, body2 = get2('/teacher/questions')
    print(f"[7b] Teacher questions page (unauthenticated): {code2}")

# Check curricula are seeded
from app.models import Course
courses_by_grade = {}
all_courses = db.query(Course).all()
for c in all_courses:
    g = c.grade_level or "None"
    if g not in courses_by_grade:
        courses_by_grade[g] = []
    courses_by_grade[g].append(c.title)

print(f"\n[8] Curriculum subjects seeded:")
for grade in sorted(courses_by_grade.keys()):
    subjects = courses_by_grade[grade]
    print(f"    {grade}: {len(subjects)} subjects - {', '.join(subjects[:3])}{'...' if len(subjects) > 3 else ''}")

# Check no DRAFT exams appear in exam management query
draft_exams = db.query(Exam).filter(Exam.status == ExamStatusEnum.DRAFT).count()
all_exams = db.query(Exam).count()
print(f"\n[9] DB: Total exams={all_exams}, DRAFT={draft_exams} (should be hidden from admin)")

db.close()
print("\n" + "=" * 60)
print("VERIFICATION COMPLETE")
print("=" * 60)

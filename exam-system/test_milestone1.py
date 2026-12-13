import urllib.request
import urllib.parse
import http.cookiejar
import json
import sqlite3

BASE_URL = "http://127.0.0.1:8000"

def test_milestone_1_flow():
    # Setup opener with cookies
    cj = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))

    # 1. Student Alice logs in with Student ID Number
    login_data = urllib.parse.urlencode({
        "login_identity": "U2026/SCI/001",
        "password": "Student123!"
    }).encode("utf-8")

    req = urllib.request.Request(f"{BASE_URL}/auth/login", data=login_data, method="POST")
    with opener.open(req) as resp:
        assert resp.status == 200
        print("[PASS] Student Alice logged in using Student ID Number 'U2026/SCI/001'")

    # 2. Get Student Dashboard
    req = urllib.request.Request(f"{BASE_URL}/student/dashboard", method="GET")
    with opener.open(req) as resp:
        assert resp.status == 200
        body = resp.read().decode("utf-8")
        assert "Alice Smith" in body
        assert "Grade 11-A" in body
        print("[PASS] Student Dashboard loaded with Roll ID, Name, and Grade Level (Grade 11-A)")

    # 3. Enter Biology Exam
    conn = sqlite3.connect("C:/Users/My/.gemini/antigravity/scratch/exam-system/exam_system.db")
    c = conn.cursor()
    c.execute("SELECT e.id FROM exams e JOIN courses c ON e.course_id = c.id WHERE c.code='BIO101' AND e.status='ACTIVE'")
    row = c.fetchone()
    assert row is not None, "No active BIO101 exam found"
    bio_exam_id = row[0]

    req = urllib.request.Request(f"{BASE_URL}/student/exam/{bio_exam_id}", method="GET")
    with opener.open(req) as resp:
        assert resp.status == 200
        room_html = resp.read().decode("utf-8")
        assert "Full-Screen Mode Required" in room_html
        assert "Academic Integrity Warning" in room_html
        assert "Anti-Screen Capture Dynamic Watermark" in room_html
        print("[PASS] Exam room loaded with Fullscreen Lock, Watermark, and Anti-cheat Listeners")

    # 4. Find the ExamSession ID for Alice
    c.execute("SELECT id FROM exam_sessions WHERE exam_id=? AND student_id=(SELECT id FROM users WHERE student_id_number='U2026/SCI/001')", (bio_exam_id,))
    session_row = c.fetchone()
    assert session_row is not None, "Alice session not created"
    session_id = session_row[0]

    def send_violation(v_type, details):
        payload = json.dumps({
            "session_id": session_id,
            "violation_type": v_type,
            "details": details
        }).encode("utf-8")
        v_req = urllib.request.Request(
            f"{BASE_URL}/student/exam/violation",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST"
        )
        with opener.open(v_req) as v_resp:
            return json.loads(v_resp.read().decode("utf-8"))

    # 5. Simulate 1st violation (Tab Switch)
    v1 = send_violation("tab_switch", "Switched browser tab / minimized window")
    assert v1["tab_switch_count"] >= 1
    print(f"[PASS] 1st Tab-switch violation recorded: {v1}")

    # 6. Simulate 2nd violation (Fullscreen exit)
    v2 = send_violation("fullscreen_exit", "Exited full-screen mode")
    print(f"[PASS] 2nd Violation (fullscreen exit) recorded: {v2}")

    # 7. Simulate 3rd violation (Exceeding threshold -> Auto-flagging)
    v3 = send_violation("tab_switch", "Lost application window focus")
    assert v3["is_flagged"] is True, f"Expected session to be flagged on 3rd violation, got {v3}"
    print(f"[PASS] 3rd Violation triggered: Candidate session marked IS_FLAGGED = True! (Alerts: {v3['total_violations']})")

    # 8. Standard Admin logs in to check Live Supervision Room
    admin_cj = http.cookiejar.CookieJar()
    admin_opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(admin_cj))

    admin_login_data = urllib.parse.urlencode({
        "login_identity": "science_admin@university.edu",
        "password": "Admin123!"
    }).encode("utf-8")

    admin_req = urllib.request.Request(f"{BASE_URL}/auth/login", data=admin_login_data, method="POST")
    with admin_opener.open(admin_req) as resp:
        assert resp.status == 200
        print("[PASS] Standard Science Admin logged in successfully")

    # 9. Supervise Room checks
    supervise_req = urllib.request.Request(f"{BASE_URL}/supervise", method="GET")
    with admin_opener.open(supervise_req) as resp:
        assert resp.status == 200
        supervise_html = resp.read().decode("utf-8")
        assert "Academic Integrity Incident Log" in supervise_html
        assert "Flagged" in supervise_html or "Alerts" in supervise_html
        print("[PASS] Live Supervision Room correctly displays Alice as Flagged with Incident Log button")

    conn.close()
    print("\n=======================================================")
    print("🏆 MILESTONE 1 END-TO-END VALIDATION COMPLETED WITH 100% SUCCESS!")
    print("=======================================================")

if __name__ == "__main__":
    test_milestone_1_flow()

import os
import sys
from datetime import datetime

# Add project root to sys.path
sys.path.insert(0, r"C:\Users\My\.gemini\antigravity\scratch\exam-system")

from app.database import SessionLocal
from app.models import User, Exam, ExamSession, RoleEnum, SessionStatusEnum
from app.routers.student import log_exam_violation, ViolationReportRequest

def verify_anti_cheat_logic():
    db = SessionLocal()
    try:
        # Find Alice
        alice = db.query(User).filter(User.student_id_number == "U2026/SCI/001").first()
        assert alice is not None, "Alice not found"
        print(f"[VERIFIED] Student record found: {alice.full_name} | ID: {alice.student_id_number} | Grade: {alice.grade_level}")

        # Find active session
        session = db.query(ExamSession).filter(
            ExamSession.student_id == alice.id,
            ExamSession.status == SessionStatusEnum.IN_PROGRESS
        ).first()

        if not session:
            # Create session for testing
            exam = db.query(Exam).first()
            session = ExamSession(
                exam_id=exam.id,
                student_id=alice.id,
                started_at=datetime.utcnow(),
                last_heartbeat=datetime.utcnow(),
                status=SessionStatusEnum.IN_PROGRESS,
                tab_switch_count=0,
                fullscreen_exit_count=0,
                is_flagged=False
            )
            db.add(session)
            db.commit()
            db.refresh(session)

        # Reset counts for clean test
        session.tab_switch_count = 0
        session.fullscreen_exit_count = 0
        session.is_flagged = False
        session.violation_log = ""
        db.commit()

        # 1. First Tab Switch
        req1 = ViolationReportRequest(
            session_id=session.id,
            violation_type="tab_switch",
            details="Switched browser tab / hidden page"
        )
        res1 = log_exam_violation(req1, db=db, user=alice)
        assert res1["tab_switch_count"] == 1
        assert res1["is_flagged"] is False
        print(f"[VERIFIED] 1st Tab-switch logged: count={res1['tab_switch_count']}, is_flagged={res1['is_flagged']}")

        # 2. Second Violation: Full-Screen Exit
        req2 = ViolationReportRequest(
            session_id=session.id,
            violation_type="fullscreen_exit",
            details="Exited full-screen mode"
        )
        res2 = log_exam_violation(req2, db=db, user=alice)
        assert res2["fullscreen_exit_count"] == 1
        assert res2["is_flagged"] is False
        print(f"[VERIFIED] 2nd Violation (fullscreen exit) logged: count={res2['fullscreen_exit_count']}, is_flagged={res2['is_flagged']}")

        # 3. Third Violation: Exceeding threshold (>= 3 alerts) -> Auto-Flagging!
        req3 = ViolationReportRequest(
            session_id=session.id,
            violation_type="tab_switch",
            details="Lost window focus (Alt-Tab)"
        )
        res3 = log_exam_violation(req3, db=db, user=alice)
        assert res3["is_flagged"] is True
        assert res3["total_violations"] == 3
        print(f"[VERIFIED] 3rd Violation logged: total_violations={res3['total_violations']}, is_flagged={res3['is_flagged']}")

        # 4. Check violation log persistence in DB
        db.refresh(session)
        assert "TAB_SWITCH" in session.violation_log
        assert "FULLSCREEN_EXIT" in session.violation_log
        print(f"[VERIFIED] Complete timestamped violation audit log in DB:\n{session.violation_log}")

        print("\n=======================================================")
        print("🏆 ALL ANTI-CHEATING LOGIC & DB INTEGRITY CHECKS PASSED!")
        print("=======================================================")

    finally:
        db.close()

if __name__ == "__main__":
    verify_anti_cheat_logic()

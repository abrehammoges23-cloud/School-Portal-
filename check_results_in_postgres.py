import psycopg2

def check():
    conn = psycopg2.connect(
        dbname="smartexam_db",
        user="postgres",
        password="abreham@12",
        host="localhost",
        port=5432
    )
    cursor = conn.cursor()

    # 1. Student Roster
    cursor.execute("""
        SELECT full_name, student_id_number, grade_level, department 
        FROM users 
        WHERE role = 'STUDENT' 
        ORDER BY full_name
    """)
    students = cursor.fetchall()

    # 2. Exam Results / Sessions
    cursor.execute("""
        SELECT 
            u.full_name, 
            u.student_id_number, 
            e.title, 
            c.title,
            s.total_score, 
            s.is_passed, 
            s.status,
            s.submitted_at
        FROM exam_sessions s
        JOIN users u ON s.student_id = u.id
        JOIN exams e ON s.exam_id = e.id
        JOIN courses c ON e.course_id = c.id
    """)
    results = cursor.fetchall()

    # 3. Individual Question Answers
    cursor.execute("SELECT count(*) FROM student_answers")
    answers_cnt = cursor.fetchone()[0]

    # 4. Enrollments Roster
    cursor.execute("SELECT count(*) FROM enrollments")
    enrollments_cnt = cursor.fetchone()[0]

    print("=" * 65)
    print("LIVE POSTGRESQL DATABASE VERIFICATION (smartexam_db)")
    print("=" * 65)

    print(f"\n[1] STUDENT ROSTER IN POSTGRESQL (Table: 'users', Total: {len(students)}):")
    for s in students:
        print(f"  • {s[0]} | Roll/ID: {s[1]} | Grade: {s[2]} | Stream: {s[3]}")

    print(f"\n[2] ENROLLMENTS ROSTER IN POSTGRESQL (Table: 'enrollments'):")
    print(f"  • Total student-to-subject enrollments: {enrollments_cnt}")

    print(f"\n[3] STUDENT RESULTS IN POSTGRESQL (Table: 'exam_sessions', Total: {len(results)}):")
    for r in results:
        status_text = "PASSED" if r[5] else ("FAILED" if r[5] is False else "PENDING EVALUATION")
        score_text = f"{r[4]}%" if r[4] is not None else "Pending"
        print(f"  • Student: {r[0]} (ID: {r[1]})")
        print(f"    Exam: {r[2]}")
        print(f"    Subject: {r[3]}")
        print(f"    Final Score: {score_text} | Status: {r[6]} | Result: {status_text}")
        print(f"    Submission Timestamp: {r[7]}")

    print(f"\n[4] STUDENT SUBMITTED ANSWERS IN POSTGRESQL (Table: 'student_answers'):")
    print(f"  • Total individual question responses & awarded points: {answers_cnt}")
    print("=" * 65)

    cursor.close()
    conn.close()

if __name__ == "__main__":
    check()

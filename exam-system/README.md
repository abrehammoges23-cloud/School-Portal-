# 🎓 SmartExam - School & University Examination System

SmartExam is a high-concurrency examination management platform engineered for universities, colleges, and secondary schools.

---

## 🚀 Key Features

1. **Multiple Simultaneous Exams:** Run independent exams for different courses and departments concurrently without cross-contamination.
2. **Role-Based Access Control (RBAC):**
   - **Main Admin (Super):** Campus-wide system settings, user management, and global audit reports.
   - **Standard Admin:** Departmental supervision (e.g., Computer Science or Business faculty).
   - **Teacher / Instructor:** Question Bank builder, exam scheduling, live supervision, and grading.
   - **Student:** Live exam room with autosave, countdown timers, and result slips.
3. **Live Exam Supervision Room:** Real-time proctoring telemetry showing active students writing live, connectivity status, and question progress.
4. **General Reports & Results Table:** Tabular candidate evaluation with pass rates, average scores, and CSV export.
5. **Autosave Engine:** Answers are continuously autosaved to prevent work loss from network interruptions.
6. **Cheat-Resistant Server Timers:** Exam durations are enforced server-side, preventing local clock manipulation.

---

## 🔑 Demo Accounts (Pre-Seeded)

| Role | Email | Password | Scope & Privileges |
| :--- | :--- | :--- | :--- |
| **👑 Super Admin** | `admin@university.edu` | `Admin123!` | Full institutional control & campus-wide reports |
| **🏢 Standard Admin** | `cs_admin@university.edu` | `Admin123!` | Computer Science Department supervision |
| **🏢 Standard Admin** | `biz_admin@university.edu` | `Admin123!` | Business & Economics Department supervision |
| **👨‍🏫 Teacher** | `teacher_cs@university.edu` | `Teacher123!` | CS101 Instructor (Question Bank & Class Results) |
| **👨‍🏫 Teacher** | `teacher_biz@university.edu` | `Teacher123!` | BIZ201 Instructor (Question Bank & Class Results) |
| **🎓 Student** | `student1@university.edu` | `Student123!` | Alice Johnson (Roll: `U2026/CS/001`) |
| **🎓 Student** | `student2@university.edu` | `Student123!` | Bob Martinez (Roll: `U2026/CS/002`) |
| **🎓 Student** | `student3@university.edu` | `Student123!` | Charlie Davis (Roll: `U2026/BIZ/001`) |

*(All accounts can be filled with 1 click directly on the login screen!)*

---

## 🏃‍♂️ How to Run

1. Open your terminal in this directory:
   ```bash
   cd "C:\Users\My\.gemini\antigravity\scratch\exam-system"
   ```

2. Start the examination server:
   ```bash
   python main.py
   ```

3. Open your browser and navigate to:
   ```
   http://127.0.0.1:8000
   ```

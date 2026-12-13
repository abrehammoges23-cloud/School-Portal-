# What changed

## Fixes
1. **Time limit enforced on the server** - autosave and submit now check the clock.
   A submit that arrives more than 15 seconds after the deadline is recorded as TIMED_OUT,
   and answers can no longer be saved after time is up.
2. **Exam start/end window enforced** - students can only START an exam that is ACTIVE and
   inside its window. (Draft / not-launched exams can no longer be opened by guessing the URL.)
   The student dashboard also hides exams outside their window.
3. **No more automatic 80% for written answers** - essay and short-answer questions stay
   ungraded until a teacher marks them on the new **Grading** page. A student's final score and
   pass/fail appear only after all written answers are graded ("Awaiting grading" until then).
7. **Teacher privacy** - a teacher can only open exams from their own courses.

## Extra safety checks added along the way
- Autosave rejects questions/options that do not belong to the exam.
- The shuffle no longer changes Python's global random generator (same question order as before).

## Files
- NEW   app/grading.py                   shared time + grading rules
- NEW   app/templates/teacher/grading.html
- NEW   test_fixes.py                    17 automated tests (run: python -m pytest test_fixes.py -v)
- EDIT  app/routers/student.py, app/routers/teacher.py, app/database.py (test DB path only)
- EDIT  app/templates/base.html (Grading link), student/dashboard.html, student/exam_room.html (messages)

No database changes - your existing exam_system.db keeps working.

---

# Round 2 - Admin dashboard split into 3 pages

The admin dashboard had two very large sections. They now have their own pages, with buttons on
the main dashboard next to "Supervise Live Exams" and "Results & Reports":

- **Student Database**  ->  /admin/students  (Pre-Registered Student Master Database + CSV import)
- **Faculty Directory** ->  /admin/faculty   (Teachers & Administrators + invite with OTP)

Also: the "Pre-Registered Students" and "Faculty Staff" number cards on the dashboard are now clickable.
After importing students you return to the Student Database page; after inviting faculty you return to
the Faculty Directory page (where the OTP code is shown). Standard Admins still only see their own
department, and only the Main Admin can invite faculty.

Files for this round:
- EDIT  app/routers/admin.py
- EDIT  app/templates/admin/dashboard.html
- NEW   app/templates/admin/students.html
- NEW   app/templates/admin/faculty.html
- NEW   test_admin_pages.py   (run all tests: python -m pytest test_admin_pages.py test_fixes.py -v)

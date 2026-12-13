import sqlite3
import uuid

conn = sqlite3.connect('exam_system.db')
c = conn.cursor()

# Get existing teacher IDs
c.execute("SELECT id, department FROM users WHERE role = 'TEACHER'")
teachers = c.fetchall()
bio_teacher = None
chem_teacher = None
phys_teacher = None
geo_teacher = None

for t_id, t_dept in teachers:
    if t_dept == 'Social Sciences':
        geo_teacher = t_id
    else:
        if not bio_teacher:
            bio_teacher = t_id
        elif not chem_teacher:
            chem_teacher = t_id
        else:
            phys_teacher = t_id

# Target curriculum dictionary according to Requirement 1
CURRICULUM = {
    "Grade 6": [
        ("AMH06", "Amharic", "Language & Humanities", None),
        ("ENG06", "English", "Language & Humanities", None),
        ("MTH06", "Mathematics", "Mathematical Sciences", None),
        ("ENV06", "Environmental Science", "Natural Sciences", bio_teacher),
        ("MOR06", "Moral Education", "Social Sciences", geo_teacher),
        ("PVA06", "Performing and Visual Arts (PVA)", "Arts & Humanities", None),
        ("HPE06", "Health and Physical Education (HPE)", "Physical Health", None),
    ],
    "Grade 7": [
        ("AMH07", "Amharic", "Language & Humanities", None),
        ("ENG07", "English", "Language & Humanities", None),
        ("MTH07", "Mathematics", "Mathematical Sciences", None),
        ("SCI07", "General Science", "Natural Sciences", bio_teacher),
        ("SOC07", "Social Studies", "Social Sciences", geo_teacher),
        ("CIT07", "Citizenship Education", "Social Sciences", geo_teacher),
        ("CTE07", "Career and Technical Education (CTE)", "Vocational & Tech", None),
        ("IT07", "Information Technology (IT)", "Computer Science", None),
        ("PVA07", "Performing and Visual Arts (PVA)", "Arts & Humanities", None),
        ("HPE07", "Health and Physical Education (HPE)", "Physical Health", None),
    ],
    "Grade 8": [
        ("AMH08", "Amharic", "Language & Humanities", None),
        ("ENG08", "English", "Language & Humanities", None),
        ("MTH08", "Mathematics", "Mathematical Sciences", None),
        ("SCI08", "General Science", "Natural Sciences", bio_teacher),
        ("SOC08", "Social Studies", "Social Sciences", geo_teacher),
        ("CIT08", "Citizenship Education", "Social Sciences", geo_teacher),
        ("CTE08", "Career and Technical Education (CTE)", "Vocational & Tech", None),
        ("IT08", "Information Technology (IT)", "Computer Science", None),
        ("PVA08", "Performing and Visual Arts (PVA)", "Arts & Humanities", None),
        ("HPE08", "Health and Physical Education (HPE)", "Physical Health", None),
    ],
    "Grade 9": [
        ("ENG09", "English", "Language & Humanities", None),
        ("AMH09", "Amharic", "Language & Humanities", None),
        ("MTH09", "Mathematics", "Mathematical Sciences", None),
        ("IT09", "Information Technology (IT)", "Computer Science", None),
        ("BIO09", "Biology", "Natural Sciences", bio_teacher),
        ("CHM09", "Chemistry", "Natural Sciences", chem_teacher),
        ("PHY09", "Physics", "Natural Sciences", phys_teacher),
        ("GEO09", "Geography", "Social Sciences", geo_teacher),
        ("HIS09", "History", "Social Sciences", geo_teacher),
        ("ECN09", "Economics", "Social Sciences", geo_teacher),
        ("CIT09", "Citizenship Education", "Social Sciences", geo_teacher),
        ("HPE09", "Health and Physical Education (HPE)", "Physical Health", None),
    ],
    "Grade 10": [
        ("ENG10", "English", "Language & Humanities", None),
        ("AMH10", "Amharic", "Language & Humanities", None),
        ("MTH10", "Mathematics", "Mathematical Sciences", None),
        ("IT10", "Information Technology (IT)", "Computer Science", None),
        ("BIO10", "Biology", "Natural Sciences", bio_teacher),
        ("CHM10", "Chemistry", "Natural Sciences", chem_teacher),
        ("PHY10", "Physics", "Natural Sciences", phys_teacher),
        ("GEO10", "Geography", "Social Sciences", geo_teacher),
        ("HIS10", "History", "Social Sciences", geo_teacher),
        ("ECN10", "Economics", "Social Sciences", geo_teacher),
        ("CIT10", "Citizenship Education", "Social Sciences", geo_teacher),
        ("HPE10", "Health and Physical Education (HPE)", "Physical Health", None),
    ],
    "Grade 11 Natural Science": [
        ("ENG11N", "English", "Language & Humanities", None),
        ("MTH11N", "Mathematics", "Mathematical Sciences", None),
        ("PHYS101", "Physics", "Natural Sciences", phys_teacher),
        ("CHEM101", "Chemistry", "Natural Sciences", chem_teacher),
        ("BIO101", "Biology", "Natural Sciences", bio_teacher),
        ("IT11N", "Information Technology (IT)", "Computer Science", None),
        ("AGR11N", "Agriculture", "Agricultural Sciences", None),
    ],
    "Grade 11 Social Science": [
        ("ENG11S", "English", "Language & Humanities", None),
        ("MTH11S", "Mathematics", "Mathematical Sciences", None),
        ("GEO11S", "Geography", "Social Sciences", geo_teacher),
        ("HIS11S", "History", "Social Sciences", geo_teacher),
        ("ECN11S", "Economics", "Social Sciences", geo_teacher),
        ("IT11S", "Information Technology (IT)", "Computer Science", None),
    ],
    "Grade 12 Natural Science": [
        ("ENG12N", "English", "Language & Humanities", None),
        ("MTH12N", "Mathematics", "Mathematical Sciences", None),
        ("PHY12N", "Physics", "Natural Sciences", phys_teacher),
        ("CHM12N", "Chemistry", "Natural Sciences", chem_teacher),
        ("BIO12N", "Biology", "Natural Sciences", bio_teacher),
        ("IT12N", "Information Technology (IT)", "Computer Science", None),
        ("AGR12N", "Agriculture", "Agricultural Sciences", None),
    ],
    "Grade 12 Social Science": [
        ("ENG12S", "English", "Language & Humanities", None),
        ("MTH12S", "Mathematics", "Mathematical Sciences", None),
        ("GEO101", "Geography", "Social Sciences", geo_teacher),
        ("HIS12S", "History", "Social Sciences", geo_teacher),
        ("ECN12S", "Economics", "Social Sciences", geo_teacher),
        ("IT12S", "Information Technology (IT)", "Computer Science", None),
    ],
}

# Insert or update courses
inserted = 0
updated = 0

for grade, courses in CURRICULUM.items():
    for code, title, dept, instructor in courses:
        c.execute("SELECT id, title, department, grade_level FROM courses WHERE code = ?", (code,))
        row = c.fetchone()
        if row:
            # Update existing
            c.execute("""
                UPDATE courses 
                SET title = ?, department = ?, grade_level = ?, instructor_id = COALESCE(instructor_id, ?)
                WHERE code = ?
            """, (title, dept, grade, instructor, code))
            updated += 1
        else:
            # Insert new
            cid = str(uuid.uuid4())
            c.execute("""
                INSERT INTO courses (id, code, title, department, grade_level, instructor_id)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (cid, code, title, dept, grade, instructor))
            inserted += 1

conn.commit()

# Now synchronize enrollments for all students based on their grade_level and stream
c.execute("SELECT id, grade_level, department FROM users WHERE role = 'STUDENT'")
students = c.fetchall()
enrolled_count = 0

for s_id, s_grade, s_dept in students:
    if not s_grade:
        continue
    # Determine the target curriculum key
    target_key = None
    if "Grade 6" in s_grade:
        target_key = "Grade 6"
    elif "Grade 7" in s_grade:
        target_key = "Grade 7"
    elif "Grade 8" in s_grade:
        target_key = "Grade 8"
    elif "Grade 9" in s_grade:
        target_key = "Grade 9"
    elif "Grade 10" in s_grade:
        target_key = "Grade 10"
    elif "Grade 11" in s_grade:
        if s_dept and "Social" in s_dept or "Social" in s_grade:
            target_key = "Grade 11 Social Science"
        else:
            target_key = "Grade 11 Natural Science"
    elif "Grade 12" in s_grade:
        if s_dept and "Social" in s_dept or "Social" in s_grade:
            target_key = "Grade 12 Social Science"
        else:
            target_key = "Grade 12 Natural Science"

    if target_key:
        c.execute("SELECT id FROM courses WHERE grade_level = ?", (target_key,))
        c_ids = [r[0] for r in c.fetchall()]
        for cid in c_ids:
            c.execute("SELECT id FROM enrollments WHERE student_id = ? AND course_id = ?", (s_id, cid))
            if not c.fetchone():
                c.execute("INSERT INTO enrollments (id, student_id, course_id) VALUES (?, ?, ?)",
                          (str(uuid.uuid4()), s_id, cid))
                enrolled_count += 1

conn.commit()
print(f"Curriculum seeding complete: {inserted} inserted, {updated} updated, {enrolled_count} enrollments synced.")
conn.close()

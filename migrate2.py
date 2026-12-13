import sqlite3

conn = sqlite3.connect('exam_system.db')
c = conn.cursor()

def get_cols(table):
    c.execute(f'PRAGMA table_info({table})')
    return [r[1] for r in c.fetchall()]

course_cols = get_cols('courses')
if 'grade_level' not in course_cols:
    print("Adding grade_level column to courses table...")
    c.execute("ALTER TABLE courses ADD COLUMN grade_level VARCHAR(50) DEFAULT 'Grade 11'")

exam_cols = get_cols('exams')
if 'target_grade_level' not in exam_cols:
    print("Adding target_grade_level column to exams table...")
    c.execute("ALTER TABLE exams ADD COLUMN target_grade_level VARCHAR(50) DEFAULT 'ALL'")

conn.commit()

# Update existing courses with appropriate grade levels
c.execute("UPDATE courses SET grade_level = 'Grade 11' WHERE grade_level IS NULL OR grade_level = ''")
c.execute("UPDATE courses SET grade_level = 'Grade 12' WHERE code = 'GEO101'")
c.execute("UPDATE exams SET target_grade_level = 'ALL' WHERE target_grade_level IS NULL OR target_grade_level = ''")
conn.commit()

print("Schema migration 2 completed successfully.")
conn.close()

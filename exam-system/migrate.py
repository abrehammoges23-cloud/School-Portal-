import sqlite3

conn = sqlite3.connect('exam_system.db')
c = conn.cursor()

def get_cols(table):
    c.execute(f'PRAGMA table_info({table})')
    return [r[1] for r in c.fetchall()]

user_cols = get_cols('users')
alters = []
if 'login_attempts' not in user_cols:
    alters.append("ALTER TABLE users ADD COLUMN login_attempts INTEGER DEFAULT 0 NOT NULL")
if 'locked_until' not in user_cols:
    alters.append("ALTER TABLE users ADD COLUMN locked_until DATETIME")
if 'locked_ip' not in user_cols:
    alters.append("ALTER TABLE users ADD COLUMN locked_ip VARCHAR(100)")

exam_cols = get_cols('exams')
if 'exam_mode' not in exam_cols:
    alters.append("ALTER TABLE exams ADD COLUMN exam_mode VARCHAR(20) DEFAULT 'STANDARD' NOT NULL")
if 'scheduled_at' not in exam_cols:
    alters.append("ALTER TABLE exams ADD COLUMN scheduled_at DATETIME")
if 'availability_hours' not in exam_cols:
    alters.append("ALTER TABLE exams ADD COLUMN availability_hours INTEGER DEFAULT 3")
if 'availability_minutes' not in exam_cols:
    alters.append("ALTER TABLE exams ADD COLUMN availability_minutes INTEGER DEFAULT 0")

c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='announcements'")
if not c.fetchone():
    alters.append("""CREATE TABLE announcements (
        id VARCHAR(36) PRIMARY KEY,
        sender_id VARCHAR(36) NOT NULL REFERENCES users(id),
        target_role VARCHAR(50) NOT NULL,
        title VARCHAR(200) NOT NULL,
        message TEXT NOT NULL,
        created_at DATETIME DEFAULT CURRENT_TIMESTAMP
    )""")

for sql in alters:
    print(f'Running: {sql[:80]}...')
    c.execute(sql)

conn.commit()
conn.close()
print(f'Done. Ran {len(alters)} migration(s).')

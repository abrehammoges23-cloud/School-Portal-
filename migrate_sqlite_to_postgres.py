"""
SmartExam - SQLite to PostgreSQL Data Migration Script
Transfers all existing users, courses, curriculum, exams, questions,
options, sessions, student answers, and announcements into PostgreSQL.

Usage:
    python migrate_sqlite_to_postgres.py "postgresql://postgres:YOUR_PASSWORD@localhost:5432/smartexam_db"
"""

import sys
import os
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

# Add project root to sys.path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app.database import Base, DB_PATH
from app.models import (
    User, Course, Enrollment, Exam, Question, QuestionOption,
    ExamSession, StudentAnswer, Announcement
)

def migrate(postgres_url: str):
    print("=" * 70)
    print("SmartExam SQLite -> PostgreSQL Migration Utility")
    print("=" * 70)

    # 1. Connect to SQLite source
    sqlite_url = f"sqlite:///{DB_PATH}"
    print(f"[1/4] Reading data from SQLite: {DB_PATH}")
    src_engine = create_engine(sqlite_url, connect_args={"check_same_thread": False})
    SrcSession = sessionmaker(bind=src_engine)
    src_db = SrcSession()

    # 2. Connect to PostgreSQL target using psycopg2 driver
    if postgres_url.startswith("postgres://"):
        postgres_url = postgres_url.replace("postgres://", "postgresql+psycopg2://", 1)
    elif postgres_url.startswith("postgresql://") and not postgres_url.startswith("postgresql+"):
        postgres_url = postgres_url.replace("postgresql://", "postgresql+psycopg2://", 1)

    print(f"[2/4] Connecting to PostgreSQL...")
    tgt_engine = create_engine(postgres_url, pool_pre_ping=True)
    TgtSession = sessionmaker(bind=tgt_engine)

    # 3. Create all tables in PostgreSQL
    print(f"[3/4] Creating database schemas & tables in PostgreSQL...")
    Base.metadata.create_all(bind=tgt_engine)

    tgt_db = TgtSession()

    # 4. Migrate tables in foreign-key dependency order
    try:
        tables_order = [
            ("Users", User),
            ("Courses", Course),
            ("Enrollments", Enrollment),
            ("Exams", Exam),
            ("Questions", Question),
            ("QuestionOptions", QuestionOption),
            ("ExamSessions", ExamSession),
            ("StudentAnswers", StudentAnswer),
            ("Announcements", Announcement),
        ]

        print("[4/4] Transferring records...")
        for name, model in tables_order:
            records = src_db.query(model).all()
            print(f"  -> Migrating {len(records)} records from '{name}'...")
            for r in records:
                src_db.expunge(r)
                tgt_db.merge(r)
            tgt_db.commit()

        print("\n" + "=" * 70)
        print("MIGRATION COMPLETED SUCCESSFULLY!")
        print("All system data, courses, questions, and accounts are now stored in PostgreSQL.")
        print("=" * 70)

    except Exception as e:
        tgt_db.rollback()
        print(f"\n[ERROR] Migration failed: {e}")
        raise e
    finally:
        src_db.close()
        tgt_db.close()

if __name__ == "__main__":
    if len(sys.argv) > 1:
        pg_url = sys.argv[1]
    else:
        pg_url = os.getenv("DATABASE_URL", "postgresql://postgres:postgres@localhost:5432/smartexam_db")
    
    migrate(pg_url)

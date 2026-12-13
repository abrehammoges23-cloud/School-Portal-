import os
from dotenv import load_dotenv
from sqlalchemy import create_engine, event
from sqlalchemy.orm import declarative_base, sessionmaker

# Database file location
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
load_dotenv(os.path.join(BASE_DIR, ".env"))
DB_PATH = os.getenv("EXAM_DB_PATH", os.path.join(BASE_DIR, "exam_system.db"))

# Support PostgreSQL via DATABASE_URL or POSTGRES_URL environment variable
DATABASE_URL = os.getenv("DATABASE_URL") or os.getenv("POSTGRES_URL")

if DATABASE_URL:
    # Ensure psycopg2 driver is used on Windows
    if DATABASE_URL.startswith("postgres://"):
        DATABASE_URL = DATABASE_URL.replace("postgres://", "postgresql+psycopg2://", 1)
    elif DATABASE_URL.startswith("postgresql://") and not DATABASE_URL.startswith("postgresql+"):
        DATABASE_URL = DATABASE_URL.replace("postgresql://", "postgresql+psycopg2://", 1)
    
    engine = create_engine(
        DATABASE_URL,
        pool_size=25,
        max_overflow=15,
        pool_pre_ping=True
    )
else:
    SQLALCHEMY_DATABASE_URL = f"sqlite:///{DB_PATH}"
    # Connect with check_same_thread=False for async FastAPI handling
    engine = create_engine(
        SQLALCHEMY_DATABASE_URL,
        connect_args={"check_same_thread": False}
    )

    # Enable WAL (Write-Ahead Logging) mode in SQLite for high-concurrency simultaneous exams
    @event.listens_for(engine, "connect")
    def set_sqlite_pragma(dbapi_connection, connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA synchronous=NORMAL")
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_account_tables():
    """Ensure students, teachers, and admins tables exist and are synced."""
    from app import models  # noqa: F401
    Base.metadata.create_all(bind=engine)

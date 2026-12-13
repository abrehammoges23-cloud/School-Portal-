import enum
import uuid
from datetime import datetime
from sqlalchemy import (
    Column, String, Integer, Float, Boolean, DateTime,
    ForeignKey, Text, Enum, UniqueConstraint, LargeBinary
)
from sqlalchemy.orm import relationship
from app.database import Base


def generate_uuid():
    return str(uuid.uuid4())


class RoleEnum(str, enum.Enum):
    SUPER_ADMIN = "SUPER_ADMIN"
    STANDARD_ADMIN = "STANDARD_ADMIN"
    TEACHER = "TEACHER"
    STUDENT = "STUDENT"


class PrivilegeEnum(str, enum.Enum):
    STUDENT_DB_ACCESS = "student_db_access"
    FACILITY_DB_ACCESS = "facility_db_access"
    ROSTER_MANAGEMENT = "roster_management"
    EXAM_CONFIG_LAUNCH = "exam_config_launch"
    EXAM_SUPERVISION = "exam_supervision"
    ANNOUNCEMENTS_MANAGE = "announcements_manage"
    QUESTIONS_AND_GRADING = "questions_and_grading"


ROLE_PRIVILEGE_DEFAULTS = {
    RoleEnum.SUPER_ADMIN: [
        PrivilegeEnum.STUDENT_DB_ACCESS,
        PrivilegeEnum.FACILITY_DB_ACCESS,
        PrivilegeEnum.ROSTER_MANAGEMENT,
        PrivilegeEnum.EXAM_CONFIG_LAUNCH,
        PrivilegeEnum.EXAM_SUPERVISION,
        PrivilegeEnum.ANNOUNCEMENTS_MANAGE,
        PrivilegeEnum.QUESTIONS_AND_GRADING,
    ],
    RoleEnum.STANDARD_ADMIN: [
        PrivilegeEnum.STUDENT_DB_ACCESS,
        PrivilegeEnum.FACILITY_DB_ACCESS,
        PrivilegeEnum.ROSTER_MANAGEMENT,
        PrivilegeEnum.EXAM_CONFIG_LAUNCH,
        PrivilegeEnum.EXAM_SUPERVISION,
    ],
    RoleEnum.TEACHER: [
        PrivilegeEnum.EXAM_SUPERVISION,
        PrivilegeEnum.ANNOUNCEMENTS_MANAGE,
    ],
    RoleEnum.STUDENT: [],
}


class ExamStatusEnum(str, enum.Enum):
    DRAFT = "DRAFT"
    READY_FOR_LAUNCH = "READY_FOR_LAUNCH"
    SCHEDULED = "SCHEDULED"
    ACTIVE = "ACTIVE"
    COMPLETED = "COMPLETED"


class QuestionTypeEnum(str, enum.Enum):
    MULTIPLE_CHOICE = "MULTIPLE_CHOICE"
    TRUE_FALSE = "TRUE_FALSE"
    SHORT_ANSWER = "SHORT_ANSWER"
    ESSAY = "ESSAY"


class SessionStatusEnum(str, enum.Enum):
    IN_PROGRESS = "IN_PROGRESS"
    SUBMITTED = "SUBMITTED"
    TIMED_OUT = "TIMED_OUT"


class ExamModeEnum(str, enum.Enum):
    STANDARD = "STANDARD"
    PRACTICE = "PRACTICE"


class LiveSessionStatusEnum(str, enum.Enum):
    LIVE = "LIVE"
    PAUSED = "PAUSED"
    ENDED = "ENDED"


class RosterStatusEnum(str, enum.Enum):
    DRAFT = "DRAFT"
    CALCULATED = "CALCULATED"
    SUBMITTED = "SUBMITTED"
    FINALIZED = "FINALIZED"


ROSTER_ASSESSMENT_COMPONENTS = [
    ("mid_exam", "Mid Exam"),
    ("final_exam", "Final Exam"),
    ("individual_assignment", "Individual Assignment"),
    ("group_assignment", "Group Assignment"),
    ("class_work", "Class Work"),
    ("field_work", "Field Work"),
    ("exercise_book_mark", "Exercise Book Mark"),
    ("presentation", "Presentation"),
]


class User(Base):
    __tablename__ = "users"

    id = Column(String(36), primary_key=True, default=generate_uuid)
    email = Column(String(255), unique=True, index=True, nullable=False)
    password_hash = Column(String(255), nullable=True)
    full_name = Column(String(120), nullable=False, default="Faculty Member")
    role = Column(Enum(RoleEnum), nullable=False, default=RoleEnum.STUDENT)
    subject = Column(String(500), nullable=True)
    department = Column(String(100), nullable=True)
    student_id_number = Column(String(50), nullable=True, unique=True, index=True)
    faculty_id = Column(String(50), nullable=True, unique=True, index=True)
    activation_status = Column(String(50), nullable=False, default="Pending")
    birthday = Column(String(50), nullable=True)
    gender = Column(String(20), nullable=True)
    grade_level = Column(String(500), nullable=True)
    section = Column(String(255), nullable=True)
    privileges = Column(Text, nullable=True)
    preferred_theme = Column(String(32), nullable=False, default="default")
    preferred_layout = Column(String(32), nullable=False, default="comfortable")
    otp_code = Column(String(10), nullable=True)
    otp_expires_at = Column(DateTime, nullable=True)
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    login_attempts = Column(Integer, default=0, nullable=False)
    locked_until = Column(DateTime, nullable=True)
    locked_ip = Column(String(100), nullable=True)

    taught_courses = relationship("Course", back_populates="instructor")
    enrollments = relationship("Enrollment", back_populates="student", cascade="all, delete-orphan")
    exam_sessions = relationship("ExamSession", back_populates="student", cascade="all, delete-orphan")

    def get_privileges(self):
        if self.privileges:
            return [p.strip() for p in self.privileges.split(",") if p.strip()]
        return None

    def set_privileges(self, privilege_list):
        if privilege_list:
            self.privileges = ",".join(privilege_list)
        else:
            self.privileges = None

    def has_privilege(self, privilege_key):
        if self.role == RoleEnum.SUPER_ADMIN:
            return True
        privileges = self.get_privileges()
        if privileges is None:
            return False
        return privilege_key in privileges

    def has_any_privilege(self, privilege_keys):
        if self.role == RoleEnum.SUPER_ADMIN:
            return True
        privileges = self.get_privileges()
        if privileges is None:
            return False
        return any(p in privileges for p in privilege_keys)

    def has_all_privileges(self, privilege_keys):
        if self.role == RoleEnum.SUPER_ADMIN:
            return True
        privileges = self.get_privileges()
        if privileges is None:
            return False
        return all(p in privileges for p in privilege_keys)


class Course(Base):
    __tablename__ = "courses"

    id = Column(String(36), primary_key=True, default=generate_uuid)
    code = Column(String(20), unique=True, index=True, nullable=False)
    title = Column(String(200), nullable=False)
    department = Column(String(100), nullable=False)
    grade_level = Column(String(50), nullable=True, default="Grade 11")
    instructor_id = Column(String(36), ForeignKey("users.id", ondelete="SET NULL"), nullable=True)

    instructor = relationship("User", back_populates="taught_courses")
    enrollments = relationship("Enrollment", back_populates="course", cascade="all, delete-orphan")
    exams = relationship("Exam", back_populates="course", cascade="all, delete-orphan")


class Enrollment(Base):
    __tablename__ = "enrollments"
    __table_args__ = (UniqueConstraint("student_id", "course_id", name="uq_student_course"),)

    id = Column(String(36), primary_key=True, default=generate_uuid)
    student_id = Column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    course_id = Column(String(36), ForeignKey("courses.id"), nullable=False)
    enrolled_at = Column(DateTime, default=datetime.utcnow)

    student = relationship("User", back_populates="enrollments")
    course = relationship("Course", back_populates="enrollments")


class Exam(Base):
    __tablename__ = "exams"

    id = Column(String(36), primary_key=True, default=generate_uuid)
    course_id = Column(String(36), ForeignKey("courses.id"), nullable=False)
    title = Column(String(200), nullable=False)
    description = Column(Text, nullable=True)
    duration_minutes = Column(Integer, nullable=False, default=60)
    start_window = Column(DateTime, nullable=False)
    end_window = Column(DateTime, nullable=False)
    status = Column(Enum(ExamStatusEnum), nullable=False, default=ExamStatusEnum.DRAFT)
    passing_score = Column(Float, nullable=False, default=50.0)
    shuffle_questions = Column(Boolean, default=False)
    created_by_teacher_id = Column(String(36), ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    exam_mode = Column(String(20), nullable=False, default="STANDARD")
    target_grade_level = Column(String(50), nullable=True, default="ALL")
    is_departmental = Column(Boolean, default=False)
    target_sections = Column(String(255), nullable=True)
    main_teacher_id = Column(String(36), ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    scheduled_at = Column(DateTime, nullable=True)
    availability_hours = Column(Integer, nullable=True, default=3)
    availability_minutes = Column(Integer, nullable=True, default=0)

    course = relationship("Course", back_populates="exams")
    created_by_teacher = relationship("User", foreign_keys=[created_by_teacher_id])
    questions = relationship("Question", back_populates="exam", cascade="all, delete-orphan", order_by="Question.order_index")
    sessions = relationship("ExamSession", back_populates="exam", cascade="all, delete-orphan")


class Question(Base):
    __tablename__ = "questions"

    id = Column(String(36), primary_key=True, default=generate_uuid)
    exam_id = Column(String(36), ForeignKey("exams.id"), nullable=False)
    type = Column(Enum(QuestionTypeEnum), nullable=False, default=QuestionTypeEnum.MULTIPLE_CHOICE)
    prompt = Column(Text, nullable=False)
    points = Column(Float, nullable=False, default=1.0)
    order_index = Column(Integer, nullable=False, default=1)
    image_url = Column(String(500), nullable=True)
    added_by_teacher_id = Column(String(36), ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    added_by_teacher_name = Column(String(255), nullable=True)

    exam = relationship("Exam", back_populates="questions")
    options = relationship("QuestionOption", back_populates="question", cascade="all, delete-orphan")
    answers = relationship("StudentAnswer", back_populates="question", cascade="all, delete-orphan")


class QuestionOption(Base):
    __tablename__ = "question_options"

    id = Column(String(36), primary_key=True, default=generate_uuid)
    question_id = Column(String(36), ForeignKey("questions.id"), nullable=False)
    text = Column(Text, nullable=False)
    is_correct = Column(Boolean, nullable=False, default=False)

    question = relationship("Question", back_populates="options")


class ExamSession(Base):
    __tablename__ = "exam_sessions"
    __table_args__ = (UniqueConstraint("exam_id", "student_id", name="uq_exam_student_session"),)

    id = Column(String(36), primary_key=True, default=generate_uuid)
    exam_id = Column(String(36), ForeignKey("exams.id"), nullable=False)
    student_id = Column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    started_at = Column(DateTime, default=datetime.utcnow)
    submitted_at = Column(DateTime, nullable=True)
    status = Column(Enum(SessionStatusEnum), nullable=False, default=SessionStatusEnum.IN_PROGRESS)
    total_score = Column(Float, nullable=True)
    is_passed = Column(Boolean, nullable=True)
    graded_at = Column(DateTime, nullable=True)
    last_heartbeat = Column(DateTime, default=datetime.utcnow)
    tab_switch_count = Column(Integer, default=0, nullable=False)
    fullscreen_exit_count = Column(Integer, default=0, nullable=False)
    is_flagged = Column(Boolean, default=False, nullable=False)
    violation_log = Column(Text, nullable=True)

    exam = relationship("Exam", back_populates="sessions")
    student = relationship("User", back_populates="exam_sessions")
    answers = relationship("StudentAnswer", back_populates="session", cascade="all, delete-orphan")


class StudentAnswer(Base):
    __tablename__ = "student_answers"
    __table_args__ = (UniqueConstraint("session_id", "question_id", name="uq_session_question_answer"),)

    id = Column(String(36), primary_key=True, default=generate_uuid)
    session_id = Column(String(36), ForeignKey("exam_sessions.id"), nullable=False)
    question_id = Column(String(36), ForeignKey("questions.id"), nullable=False)
    selected_option_id = Column(String(36), ForeignKey("question_options.id"), nullable=True)
    text_response = Column(Text, nullable=True)
    points_awarded = Column(Float, nullable=True)
    feedback = Column(Text, nullable=True)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    session = relationship("ExamSession", back_populates="answers")
    question = relationship("Question", back_populates="answers")
    selected_option = relationship("QuestionOption")


class Announcement(Base):
    __tablename__ = "announcements"

    id = Column(String(36), primary_key=True, default=generate_uuid)
    sender_id = Column(String(36), ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    target_role = Column(String(50), nullable=False)
    title = Column(String(200), nullable=False)
    message = Column(Text, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)

    sender = relationship("User")


class AuthToken(Base):
    __tablename__ = "auth_tokens"

    id = Column(String(36), primary_key=True, default=generate_uuid)
    token = Column(String(100), unique=True, index=True, nullable=False)
    user_id = Column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=True)
    role = Column(String(50), nullable=False)
    target_id_number = Column(String(50), nullable=False)
    email = Column(String(255), nullable=False)
    purpose = Column(String(50), nullable=False)
    is_used = Column(Boolean, default=False, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)
    expires_at = Column(DateTime, nullable=False)

    user = relationship("User")


class LibraryBook(Base):
    __tablename__ = "library_books"

    id = Column(String(36), primary_key=True, default=generate_uuid)
    teacher_id = Column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    title = Column(String(255), nullable=False)
    grade_level = Column(String(100), nullable=False)
    section = Column(String(100), nullable=False, default="ALL")
    unit = Column(String(32), nullable=False, default="Unit 1")
    subject = Column(String(100), nullable=False)
    media_category = Column(String(32), nullable=False, default="book")
    description = Column(Text, nullable=True)
    youtube_url = Column(String(500), nullable=True)
    youtube_video_id = Column(String(32), nullable=True)
    file_path = Column(String(500), nullable=True)
    original_filename = Column(String(255), nullable=False)
    mime_type = Column(String(120), nullable=False, default="application/octet-stream")
    file_size_bytes = Column(Integer, default=0)
    file_data = Column(LargeBinary, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    teacher = relationship("User")


class DirectMessage(Base):
    __tablename__ = "direct_messages"

    id = Column(String(36), primary_key=True, default=generate_uuid)
    sender_id = Column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    recipient_id = Column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    course_id = Column(String(36), ForeignKey("courses.id", ondelete="SET NULL"), nullable=True)
    subject_line = Column(String(255), nullable=True)
    body = Column(Text, nullable=True)
    attachment_path = Column(String(500), nullable=True)
    attachment_name = Column(String(255), nullable=True)
    attachment_type = Column(String(100), nullable=True)
    attachment_size = Column(Integer, default=0)
    is_read = Column(Boolean, default=False)
    created_at = Column(DateTime, default=datetime.utcnow)

    sender = relationship("User", foreign_keys=[sender_id])
    recipient = relationship("User", foreign_keys=[recipient_id])
    course = relationship("Course")


class LiveClassSession(Base):
    __tablename__ = "live_class_sessions"

    id = Column(String(36), primary_key=True, default=generate_uuid)
    teacher_id = Column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    course_id = Column(String(36), ForeignKey("courses.id", ondelete="SET NULL"), nullable=True, index=True)
    subject = Column(String(120), nullable=False)
    grade_level = Column(String(100), nullable=False, index=True)
    topic = Column(String(255), nullable=True)
    description = Column(Text, nullable=True)
    screen_sharing = Column(Boolean, default=False, nullable=False)
    uploaded_doc_name = Column(String(255), nullable=True)
    uploaded_doc_url = Column(String(500), nullable=True)
    status = Column(Enum(LiveSessionStatusEnum), nullable=False, default=LiveSessionStatusEnum.LIVE, index=True)
    selected_student_id = Column(String(36), ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    whiteboard_json = Column(Text, nullable=True, default="[]")
    started_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    ended_at = Column(DateTime, nullable=True)

    teacher = relationship("User", foreign_keys=[teacher_id])
    course = relationship("Course", foreign_keys=[course_id])
    selected_student = relationship("User", foreign_keys=[selected_student_id])
    sections = relationship("LiveClassSection", back_populates="session", cascade="all, delete-orphan")
    participants = relationship("LiveClassParticipant", back_populates="session", cascade="all, delete-orphan")
    messages = relationship("LiveClassMessage", back_populates="session", cascade="all, delete-orphan", order_by="LiveClassMessage.created_at")
    polls = relationship("LiveClassPoll", back_populates="session", cascade="all, delete-orphan", order_by="LiveClassPoll.created_at")


class LiveClassSection(Base):
    __tablename__ = "live_class_sections"
    __table_args__ = (UniqueConstraint("session_id", "section_name", name="uq_live_session_section"),)

    id = Column(String(36), primary_key=True, default=generate_uuid)
    session_id = Column(String(36), ForeignKey("live_class_sessions.id", ondelete="CASCADE"), nullable=False, index=True)
    section_name = Column(String(100), nullable=False)

    session = relationship("LiveClassSession", back_populates="sections")


class LiveClassParticipant(Base):
    __tablename__ = "live_class_participants"
    __table_args__ = (UniqueConstraint("session_id", "student_id", name="uq_live_session_student"),)

    id = Column(String(36), primary_key=True, default=generate_uuid)
    session_id = Column(String(36), ForeignKey("live_class_sessions.id", ondelete="CASCADE"), nullable=False, index=True)
    student_id = Column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    section_name = Column(String(100), nullable=True)
    is_active = Column(Boolean, default=True, nullable=False)
    hand_raised = Column(Boolean, default=False, nullable=False)
    can_speak = Column(Boolean, default=False, nullable=False)
    camera_enabled = Column(Boolean, default=False, nullable=False)
    mic_enabled = Column(Boolean, default=False, nullable=False)
    participation_score = Column(Integer, default=0, nullable=False)
    minutes_attended = Column(Integer, default=0, nullable=False)
    attendance_status = Column(String(24), default="Present", nullable=False)
    joined_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    left_at = Column(DateTime, nullable=True)
    last_seen_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    session = relationship("LiveClassSession", back_populates="participants")
    student = relationship("User", foreign_keys=[student_id])


class LiveClassMessage(Base):
    __tablename__ = "live_class_messages"

    id = Column(String(36), primary_key=True, default=generate_uuid)
    session_id = Column(String(36), ForeignKey("live_class_sessions.id", ondelete="CASCADE"), nullable=False, index=True)
    sender_id = Column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    body = Column(Text, nullable=False)
    is_question = Column(Boolean, default=False, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    session = relationship("LiveClassSession", back_populates="messages")
    sender = relationship("User", foreign_keys=[sender_id])


class LiveClassPoll(Base):
    __tablename__ = "live_class_polls"

    id = Column(String(36), primary_key=True, default=generate_uuid)
    session_id = Column(String(36), ForeignKey("live_class_sessions.id", ondelete="CASCADE"), nullable=False, index=True)
    question = Column(String(300), nullable=False)
    options_json = Column(Text, nullable=False)
    votes_json = Column(Text, nullable=False, default="{}")
    is_open = Column(Boolean, default=True, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    session = relationship("LiveClassSession", back_populates="polls")


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id = Column(String(36), primary_key=True, default=generate_uuid)
    created_at = Column(DateTime, default=datetime.utcnow, index=True, nullable=False)
    actor_id = Column(String(36), ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    actor_role = Column(String(50), nullable=False, index=True)
    actor_label = Column(String(255), nullable=False)
    action = Column(String(100), nullable=False, index=True)
    target_type = Column(String(100), nullable=True, index=True)
    target_id = Column(String(100), nullable=True, index=True)
    details = Column(Text, nullable=True)
    ip_address = Column(String(64), nullable=True)

    user = relationship("User", foreign_keys=[actor_id])

    def __repr__(self):
        return f"<AuditLog {self.action} actor={self.actor_label} target={self.target_type}:{self.target_id}>"


class TeacherRoster(Base):
    __tablename__ = "teacher_rosters"
    __table_args__ = (
        UniqueConstraint(
            "teacher_id", "grade_level", "section", "subject", "academic_year", "semester",
            name="uq_teacher_roster_scope"
        ),
    )

    id = Column(String(36), primary_key=True, default=generate_uuid)
    teacher_id = Column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    course_id = Column(String(36), ForeignKey("courses.id", ondelete="SET NULL"), nullable=True, index=True)
    academic_year = Column(String(32), nullable=False, default="2026/2027", index=True)
    semester = Column(String(40), nullable=False, default="Semester one", index=True)
    roster_date = Column(String(32), nullable=True)
    grade_level = Column(String(100), nullable=False, index=True)
    section = Column(String(50), nullable=False, index=True)
    subject = Column(String(150), nullable=False, index=True)
    cut_off_point = Column(Float, nullable=False, default=50.0)
    selected_components_json = Column(Text, nullable=False, default="[]")
    description = Column(Text, nullable=True)
    status = Column(Enum(RosterStatusEnum), nullable=False, default=RosterStatusEnum.DRAFT, index=True)
    submitted_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)

    teacher = relationship("User", foreign_keys=[teacher_id])
    course = relationship("Course", foreign_keys=[course_id])
    student_results = relationship(
        "FinalStudentResult",
        back_populates="teacher_roster",
        cascade="all, delete-orphan"
    )


class AdminRoster(Base):
    __tablename__ = "admin_rosters"
    __table_args__ = (
        UniqueConstraint(
            "academic_year", "grade_level", "section",
            name="uq_admin_roster_year_grade_section"
        ),
    )

    id = Column(String(36), primary_key=True, default=generate_uuid)
    created_by_admin_id = Column(String(36), ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    academic_year = Column(String(32), nullable=False, default="2026/2027", index=True)
    grade_level = Column(String(100), nullable=False, index=True)
    section = Column(String(50), nullable=False, index=True)
    cut_off_point = Column(Float, nullable=False, default=50.0)
    included_subjects_json = Column(Text, nullable=False, default="[]")
    total_students = Column(Integer, nullable=False, default=0)
    pass_count = Column(Integer, nullable=False, default=0)
    fail_count = Column(Integer, nullable=False, default=0)
    class_average = Column(Float, nullable=False, default=0.0)
    highest_score = Column(Float, nullable=False, default=0.0)
    lowest_score = Column(Float, nullable=False, default=0.0)
    analytics_json = Column(Text, nullable=True)
    is_finalized = Column(Boolean, nullable=False, default=False)
    generated_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)

    admin = relationship("User", foreign_keys=[created_by_admin_id])
    student_results = relationship(
        "FinalStudentResult",
        back_populates="admin_roster",
        cascade="all, delete-orphan"
    )


class FinalStudentResult(Base):
    __tablename__ = "final_student_results"
    __table_args__ = (
        UniqueConstraint(
            "admin_roster_id", "academic_year", "student_id",
            name="uq_final_result_roster_year_student"
        ),
    )

    id = Column(String(36), primary_key=True, default=generate_uuid)
    teacher_roster_id = Column(String(36), ForeignKey("teacher_rosters.id", ondelete="SET NULL"), nullable=True, index=True)
    admin_roster_id = Column(String(36), ForeignKey("admin_rosters.id", ondelete="CASCADE"), nullable=True, index=True)
    student_id = Column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)

    academic_year = Column(String(32), nullable=False, default="2026/2027", index=True)
    roll_number = Column(Integer, nullable=False, default=1)
    student_full_name = Column(String(150), nullable=False)
    student_code = Column(String(80), nullable=True)
    grade_level = Column(String(100), nullable=False, index=True)
    section = Column(String(50), nullable=False, index=True)

    subject_scores_json = Column(Text, nullable=False, default="{}")
    component_scores_json = Column(Text, nullable=False, default="{}")

    total_sum = Column(Float, nullable=False, default=0.0)
    average_score = Column(Float, nullable=False, default=0.0)
    rank_position = Column(Integer, nullable=True)
    rank_display = Column(String(32), nullable=True)
    status = Column(String(20), nullable=False, default="PENDING")
    calculated_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)

    teacher_roster = relationship("TeacherRoster", back_populates="student_results")
    admin_roster = relationship("AdminRoster", back_populates="student_results")
    student = relationship("User", foreign_keys=[student_id])


class StudentAccount(Base):
    """Dedicated PostgreSQL table for Student accounts."""
    __tablename__ = "students"

    id = Column(String(36), primary_key=True, default=generate_uuid)
    student_id_number = Column(String(50), nullable=True, unique=True, index=True)
    full_name = Column(String(120), nullable=False, default="Student")
    email = Column(String(255), unique=True, index=True, nullable=False)
    grade_level = Column(String(500), nullable=True)
    section = Column(String(255), nullable=True)
    enrolled_subjects = Column(String(500), nullable=True)
    password_hash = Column(String(255), nullable=True)
    department = Column(String(100), nullable=True)
    activation_status = Column(String(50), nullable=False, default="Pending")
    birthday = Column(String(50), nullable=True)
    gender = Column(String(20), nullable=True)
    preferred_theme = Column(String(32), nullable=False, default="default")
    preferred_layout = Column(String(32), nullable=False, default="comfortable")
    otp_code = Column(String(10), nullable=True)
    otp_expires_at = Column(DateTime, nullable=True)
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    login_attempts = Column(Integer, default=0, nullable=False)
    locked_until = Column(DateTime, nullable=True)
    locked_ip = Column(String(100), nullable=True)


class TeacherAccount(Base):
    """Dedicated PostgreSQL table for Teacher accounts."""
    __tablename__ = "teachers"

    id = Column(String(36), primary_key=True, default=generate_uuid)
    faculty_id = Column(String(50), nullable=True, unique=True, index=True)
    full_name = Column(String(120), nullable=False, default="Teacher")
    email = Column(String(255), unique=True, index=True, nullable=False)
    grade_level = Column(String(500), nullable=True)
    section = Column(String(255), nullable=True)
    subject = Column(String(500), nullable=True)
    subjects = Column(String(500), nullable=True)
    password_hash = Column(String(255), nullable=True)
    department = Column(String(100), nullable=True)
    privileges = Column(Text, nullable=True)
    activation_status = Column(String(50), nullable=False, default="Pending")
    birthday = Column(String(50), nullable=True)
    gender = Column(String(20), nullable=True)
    preferred_theme = Column(String(32), nullable=False, default="default")
    preferred_layout = Column(String(32), nullable=False, default="comfortable")
    otp_code = Column(String(10), nullable=True)
    otp_expires_at = Column(DateTime, nullable=True)
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    login_attempts = Column(Integer, default=0, nullable=False)
    locked_until = Column(DateTime, nullable=True)
    locked_ip = Column(String(100), nullable=True)

    def get_privileges(self):
        if self.privileges:
            return [p.strip() for p in self.privileges.split(",") if p.strip()]
        return None

    def set_privileges(self, privilege_list):
        self.privileges = ",".join(privilege_list) if privilege_list else None

    def has_privilege(self, privilege_key):
        privileges = self.get_privileges()
        return bool(privileges and privilege_key in privileges)

    def has_any_privilege(self, privilege_keys):
        privileges = self.get_privileges()
        return bool(privileges and any(p in privileges for p in privilege_keys))

    def has_all_privileges(self, privilege_keys):
        privileges = self.get_privileges()
        return bool(privileges and all(p in privileges for p in privilege_keys))


class AdminAccount(Base):
    """Dedicated PostgreSQL table for Standard Admin and Super Admin accounts."""
    __tablename__ = "admins"

    id = Column(String(36), primary_key=True, default=generate_uuid)
    faculty_id = Column(String(50), nullable=True, unique=True, index=True)
    full_name = Column(String(120), nullable=False, default="Administrator")
    email = Column(String(255), unique=True, index=True, nullable=False)
    role = Column(Enum(RoleEnum), nullable=False, default=RoleEnum.STANDARD_ADMIN)
    password_hash = Column(String(255), nullable=True)
    department = Column(String(100), nullable=True)
    privileges = Column(Text, nullable=True)
    activation_status = Column(String(50), nullable=False, default="Pending")
    birthday = Column(String(50), nullable=True)
    gender = Column(String(20), nullable=True)
    preferred_theme = Column(String(32), nullable=False, default="default")
    preferred_layout = Column(String(32), nullable=False, default="comfortable")
    otp_code = Column(String(10), nullable=True)
    otp_expires_at = Column(DateTime, nullable=True)
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    login_attempts = Column(Integer, default=0, nullable=False)
    locked_until = Column(DateTime, nullable=True)
    locked_ip = Column(String(100), nullable=True)

    def get_privileges(self):
        if self.privileges:
            return [p.strip() for p in self.privileges.split(",") if p.strip()]
        return None

    def set_privileges(self, privilege_list):
        self.privileges = ",".join(privilege_list) if privilege_list else None

    def has_privilege(self, privilege_key):
        if self.role == RoleEnum.SUPER_ADMIN:
            return True
        privileges = self.get_privileges()
        return bool(privileges and privilege_key in privileges)

    def has_any_privilege(self, privilege_keys):
        if self.role == RoleEnum.SUPER_ADMIN:
            return True
        privileges = self.get_privileges()
        return bool(privileges and any(p in privileges for p in privilege_keys))

    def has_all_privileges(self, privilege_keys):
        if self.role == RoleEnum.SUPER_ADMIN:
            return True
        privileges = self.get_privileges()
        return bool(privileges and all(p in privileges for p in privilege_keys))


def _role_value_str(role_obj) -> str:
    val = getattr(role_obj, "value", role_obj)
    return str(val or "").strip().upper()


def _enrolled_subjects_for_student(db, student_id: str) -> Optional[str]:
    titles: List[str] = []
    enrollments = db.query(Enrollment).filter(Enrollment.student_id == student_id).all()
    for enr in enrollments:
        if enr.course and enr.course.title:
            clean = enr.course.title.strip()
            if clean and clean not in titles:
                titles.append(clean)
    return ", ".join(titles) if titles else None


def upsert_role_table_from_user(db, user_obj: User, commit: bool = False):
    """Synchronize a User record into its dedicated role table (students, teachers, or admins)."""
    if user_obj is None:
        return None
    r_str = _role_value_str(user_obj.role)

    # Remove stale rows in other role tables if role changed
    if r_str != "STUDENT":
        db.query(StudentAccount).filter(StudentAccount.id == user_obj.id).delete(synchronize_session=False)
    if r_str != "TEACHER":
        db.query(TeacherAccount).filter(TeacherAccount.id == user_obj.id).delete(synchronize_session=False)
    if r_str not in ("SUPER_ADMIN", "STANDARD_ADMIN"):
        db.query(AdminAccount).filter(AdminAccount.id == user_obj.id).delete(synchronize_session=False)

    if r_str == "STUDENT":
        rec = db.query(StudentAccount).filter(StudentAccount.id == user_obj.id).first()
        if not rec:
            rec = StudentAccount(id=user_obj.id)
        rec.student_id_number = user_obj.student_id_number
        rec.full_name = user_obj.full_name or "Student"
        rec.email = user_obj.email
        rec.grade_level = user_obj.grade_level
        rec.section = user_obj.section
        derived_subjects = _enrolled_subjects_for_student(db, user_obj.id)
        if derived_subjects is not None:
            rec.enrolled_subjects = derived_subjects
        rec.password_hash = user_obj.password_hash
        rec.department = user_obj.department
        rec.activation_status = user_obj.activation_status or "Pending"
        rec.birthday = user_obj.birthday
        rec.gender = user_obj.gender
        rec.preferred_theme = user_obj.preferred_theme or "default"
        rec.preferred_layout = user_obj.preferred_layout or "comfortable"
        rec.otp_code = user_obj.otp_code
        rec.otp_expires_at = user_obj.otp_expires_at
        rec.is_active = True if user_obj.is_active is None else bool(user_obj.is_active)
        rec.created_at = user_obj.created_at or datetime.utcnow()
        rec.login_attempts = user_obj.login_attempts or 0
        rec.locked_until = user_obj.locked_until
        rec.locked_ip = user_obj.locked_ip
        db.add(rec)
    elif r_str == "TEACHER":
        rec = db.query(TeacherAccount).filter(TeacherAccount.id == user_obj.id).first()
        if not rec:
            rec = TeacherAccount(id=user_obj.id)
        rec.faculty_id = user_obj.faculty_id
        rec.full_name = user_obj.full_name or "Teacher"
        rec.email = user_obj.email
        rec.grade_level = user_obj.grade_level
        rec.section = user_obj.section
        merged_subj = user_obj.subject if user_obj.subject is not None else rec.subjects
        rec.subject = merged_subj
        rec.subjects = merged_subj
        rec.password_hash = user_obj.password_hash
        rec.department = user_obj.department
        rec.privileges = user_obj.privileges
        rec.activation_status = user_obj.activation_status or "Pending"
        rec.birthday = user_obj.birthday
        rec.gender = user_obj.gender
        rec.preferred_theme = user_obj.preferred_theme or "default"
        rec.preferred_layout = user_obj.preferred_layout or "comfortable"
        rec.otp_code = user_obj.otp_code
        rec.otp_expires_at = user_obj.otp_expires_at
        rec.is_active = True if user_obj.is_active is None else bool(user_obj.is_active)
        rec.created_at = user_obj.created_at or datetime.utcnow()
        rec.login_attempts = user_obj.login_attempts or 0
        rec.locked_until = user_obj.locked_until
        rec.locked_ip = user_obj.locked_ip
        db.add(rec)
    else:
        role_enum = RoleEnum.SUPER_ADMIN if r_str == "SUPER_ADMIN" else RoleEnum.STANDARD_ADMIN
        rec = db.query(AdminAccount).filter(AdminAccount.id == user_obj.id).first()
        if not rec:
            rec = AdminAccount(id=user_obj.id)
        rec.faculty_id = user_obj.faculty_id
        rec.full_name = user_obj.full_name or "Administrator"
        rec.email = user_obj.email
        rec.role = role_enum
        rec.password_hash = user_obj.password_hash
        rec.department = user_obj.department
        rec.privileges = user_obj.privileges
        rec.activation_status = user_obj.activation_status or "Pending"
        rec.birthday = user_obj.birthday
        rec.gender = user_obj.gender
        rec.preferred_theme = user_obj.preferred_theme or "default"
        rec.preferred_layout = user_obj.preferred_layout or "comfortable"
        rec.otp_code = user_obj.otp_code
        rec.otp_expires_at = user_obj.otp_expires_at
        rec.is_active = True if user_obj.is_active is None else bool(user_obj.is_active)
        rec.created_at = user_obj.created_at or datetime.utcnow()
        rec.login_attempts = user_obj.login_attempts or 0
        rec.locked_until = user_obj.locked_until
        rec.locked_ip = user_obj.locked_ip
        db.add(rec)

    if commit:
        db.commit()
    return rec


def upsert_user_from_role_record(db, role_rec, commit: bool = False) -> User:
    """Ensure the unified User directory row mirrors a StudentAccount, TeacherAccount, or AdminAccount."""
    if role_rec is None:
        return None
    u = db.query(User).filter(User.id == role_rec.id).first()
    if not u:
        u = User(id=role_rec.id)

    if isinstance(role_rec, StudentAccount):
        u.role = RoleEnum.STUDENT
        u.student_id_number = role_rec.student_id_number
        u.grade_level = role_rec.grade_level
        u.section = role_rec.section
        if role_rec.enrolled_subjects:
            u.subject = role_rec.enrolled_subjects
        u.department = role_rec.department
    elif isinstance(role_rec, TeacherAccount):
        u.role = RoleEnum.TEACHER
        u.faculty_id = role_rec.faculty_id
        u.grade_level = role_rec.grade_level
        u.section = role_rec.section
        merged_subj = role_rec.subjects if role_rec.subjects is not None else role_rec.subject
        u.subject = merged_subj
        role_rec.subject = merged_subj
        role_rec.subjects = merged_subj
        u.department = role_rec.department
        u.privileges = role_rec.privileges
    elif isinstance(role_rec, AdminAccount):
        u.role = role_rec.role or RoleEnum.STANDARD_ADMIN
        u.faculty_id = role_rec.faculty_id
        u.department = role_rec.department
        u.privileges = role_rec.privileges

    u.email = role_rec.email
    u.full_name = role_rec.full_name
    u.password_hash = role_rec.password_hash
    u.activation_status = role_rec.activation_status or "Pending"
    u.birthday = role_rec.birthday
    u.gender = role_rec.gender
    u.preferred_theme = role_rec.preferred_theme or "default"
    u.preferred_layout = role_rec.preferred_layout or "comfortable"
    u.otp_code = role_rec.otp_code
    u.otp_expires_at = role_rec.otp_expires_at
    u.is_active = True if role_rec.is_active is None else bool(role_rec.is_active)
    u.created_at = role_rec.created_at or datetime.utcnow()
    u.login_attempts = role_rec.login_attempts or 0
    u.locked_until = role_rec.locked_until
    u.locked_ip = role_rec.locked_ip
    db.add(u)
    if commit:
        db.commit()
    return u


def delete_role_table_records_for_user_id(db, user_id: str, commit: bool = False):
    db.query(StudentAccount).filter(StudentAccount.id == user_id).delete(synchronize_session=False)
    db.query(TeacherAccount).filter(TeacherAccount.id == user_id).delete(synchronize_session=False)
    db.query(AdminAccount).filter(AdminAccount.id == user_id).delete(synchronize_session=False)
    if commit:
        db.commit()




# -------------------------------------------------------------
# Assignment Feature Models (Separate PostgreSQL Tables)
# -------------------------------------------------------------
class Assignment(Base):
    __tablename__ = "assignments"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    title = Column(String, nullable=False)
    subject = Column(String, nullable=True, default="General Subject")
    grade_level = Column(String, nullable=False)
    section = Column(String, nullable=False)
    total_points = Column(Float, nullable=False, default=10.0)
    deadline = Column(DateTime, nullable=False)
    questions_text = Column(Text, nullable=True)
    status = Column(String, nullable=False, default="DRAFT")  # DRAFT or PUBLISHED
    teacher_id = Column(String, ForeignKey("users.id"), nullable=False)
    teacher_name = Column(String, nullable=False)
    given_at = Column(DateTime, default=datetime.utcnow)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    documents = relationship(
        "AssignmentDocument",
        back_populates="assignment",
        cascade="all, delete-orphan",
        order_by="AssignmentDocument.uploaded_at.asc()",
    )
    submissions = relationship(
        "AssignmentSubmission",
        back_populates="assignment",
        cascade="all, delete-orphan",
        order_by="AssignmentSubmission.submitted_at.desc()",
    )
    graded_records = relationship(
        "GradedAssignment",
        back_populates="assignment",
        cascade="all, delete-orphan",
        order_by="GradedAssignment.awarded_at.desc()",
    )


class AssignmentDocument(Base):
    __tablename__ = "assignment_documents"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    assignment_id = Column(String, ForeignKey("assignments.id", ondelete="CASCADE"), nullable=False)
    original_filename = Column(String, nullable=False)
    mime_type = Column(String, nullable=False, default="application/octet-stream")
    file_size_bytes = Column(Integer, nullable=False, default=0)
    file_data = Column(LargeBinary, nullable=False)
    uploaded_at = Column(DateTime, default=datetime.utcnow)

    assignment = relationship("Assignment", back_populates="documents")


class AssignmentSubmission(Base):
    __tablename__ = "assignment_submissions"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    assignment_id = Column(String, ForeignKey("assignments.id", ondelete="CASCADE"), nullable=False)
    student_id = Column(String, ForeignKey("users.id"), nullable=False)
    student_name = Column(String, nullable=False)
    student_id_number = Column(String, nullable=True)
    grade_level = Column(String, nullable=False)
    section = Column(String, nullable=False)
    original_filename = Column(String, nullable=False)
    mime_type = Column(String, nullable=False, default="application/octet-stream")
    file_size_bytes = Column(Integer, nullable=False, default=0)
    file_data = Column(LargeBinary, nullable=False)
    status = Column(String, nullable=False, default="SUBMITTED")  # SUBMITTED or GRADED
    submitted_at = Column(DateTime, default=datetime.utcnow)

    assignment = relationship("Assignment", back_populates="submissions")
    graded = relationship("GradedAssignment", back_populates="submission", uselist=False, cascade="all, delete-orphan")


class GradedAssignment(Base):
    __tablename__ = "graded_assignments"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    assignment_id = Column(String, ForeignKey("assignments.id", ondelete="CASCADE"), nullable=False)
    submission_id = Column(String, ForeignKey("assignment_submissions.id", ondelete="CASCADE"), nullable=False, unique=True)
    student_id = Column(String, ForeignKey("users.id"), nullable=False)
    student_name = Column(String, nullable=False)
    student_id_number = Column(String, nullable=True)
    grade_level = Column(String, nullable=False)
    section = Column(String, nullable=False)
    awarded_points = Column(Float, nullable=False, default=0.0)
    feedback_description = Column(Text, nullable=True)
    graded_by_teacher_id = Column(String, ForeignKey("users.id"), nullable=True)
    graded_by_teacher_name = Column(String, nullable=True)
    submitted_at = Column(DateTime, nullable=False)
    awarded_at = Column(DateTime, default=datetime.utcnow)

    assignment = relationship("Assignment", back_populates="graded_records")
    submission = relationship("AssignmentSubmission", back_populates="graded")


def migrate_all_accounts_to_separate_tables(db):
    """Idempotently create and synchronize rows between users and students/teachers/admins tables."""
    Base.metadata.create_all(bind=db.get_bind())

    # 1. Sync any rows created directly in students, teachers, or admins into users
    for s in db.query(StudentAccount).all():
        upsert_user_from_role_record(db, s, commit=False)
    for t in db.query(TeacherAccount).all():
        upsert_user_from_role_record(db, t, commit=False)
    for a in db.query(AdminAccount).all():
        upsert_user_from_role_record(db, a, commit=False)
    db.flush()

    # 2. Sync all rows in users into their dedicated role table (students, teachers, admins)
    for u in db.query(User).all():
        upsert_role_table_from_user(db, u, commit=False)

    db.commit()

# -------------------------------------------------------------
# Lesson Plan & Submission Schedule Window Models
# -------------------------------------------------------------
class LessonPlan(Base):
    __tablename__ = "lesson_plans"

    id = Column(String(36), primary_key=True, default=generate_uuid)
    teacher_id = Column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    teacher_name = Column(String(150), nullable=False)
    grade_level = Column(String(100), nullable=False, index=True)
    sections = Column(String(255), nullable=False)  # Comma-separated e.g. "Section 1, Section 2"
    subject = Column(String(150), nullable=False, index=True)
    plan_type = Column(String(32), nullable=False, index=True)  # DAILY, WEEKLY, ANNUAL
    academic_year = Column(String(32), nullable=False, default="2019 E.C.")
    semester = Column(String(40), nullable=False, default="1st Semester", index=True)
    start_date = Column(String(32), nullable=False)
    end_date = Column(String(32), nullable=False)
    school_name = Column(String(200), nullable=True, default="Addis Ababa Secondary School")
    sub_city = Column(String(120), nullable=True, default="Addis Ababa")
    plan_data_json = Column(Text, nullable=False, default="{}")
    status = Column(String(32), nullable=False, default="SUBMITTED")
    submitted_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)

    teacher = relationship("User", foreign_keys=[teacher_id])


class LessonPlanWindow(Base):
    __tablename__ = "lesson_plan_windows"

    id = Column(String(36), primary_key=True, default=generate_uuid)
    mode = Column(String(32), nullable=False, default="ALL")  # ALL or PRIVILEGE
    target_teacher_id = Column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=True, index=True)
    target_teacher_name = Column(String(150), nullable=True)
    target_teacher_code = Column(String(80), nullable=True)
    start_date = Column(DateTime, nullable=False)
    end_date = Column(DateTime, nullable=False)
    announced_by_id = Column(String(36), ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    announced_by_name = Column(String(150), nullable=True)
    is_active = Column(Boolean, default=True, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    target_teacher = relationship("User", foreign_keys=[target_teacher_id])
    announced_by = relationship("User", foreign_keys=[announced_by_id])

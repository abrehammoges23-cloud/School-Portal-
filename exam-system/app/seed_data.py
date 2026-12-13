from datetime import datetime, timedelta
from app.database import SessionLocal, Base, engine
from app.models import (
    StudentAccount, TeacherAccount, AdminAccount, migrate_all_accounts_to_separate_tables,
    User, Course, Enrollment, Exam, Question, QuestionOption,
    ExamSession, StudentAnswer, RoleEnum, ExamStatusEnum,
    QuestionTypeEnum, SessionStatusEnum
)
from app.auth import hash_password

def seed_database(force: bool = False):
    Base.metadata.create_all(bind=engine)
    db = SessionLocal()

    if not force and (db.query(User).first() or db.query(StudentAccount).first() or db.query(TeacherAccount).first() or db.query(AdminAccount).first()):
        migrate_all_accounts_to_separate_tables(db)
        print("Database already has records. Synchronized students, teachers, and admins tables.")
        db.close()
        return

    if force:
        print("Clearing existing records for fresh reseed...")
        db.query(StudentAnswer).delete()
        db.query(ExamSession).delete()
        db.query(QuestionOption).delete()
        db.query(Question).delete()
        db.query(Exam).delete()
        db.query(Enrollment).delete()
        db.query(Course).delete()
        db.query(StudentAccount).delete()
        db.query(TeacherAccount).delete()
        db.query(AdminAccount).delete()
        db.query(User).delete()
        db.commit()

    print("Seeding examination system with STEM LaTeX/mhchem questions, Subject Teachers, and Analytics datasets...")

    # 1. MAIN ADMIN & STANDARD ADMIN
    super_admin = User(
        email="admin@university.edu",
        password_hash=hash_password("Admin123!"),
        full_name="Dr. Eleanor Vance (Main Admin)",
        role=RoleEnum.SUPER_ADMIN,
        department="Central Administration",
        is_active=True
    )

    science_admin = User(
        email="science_admin@university.edu",
        password_hash=hash_password("Admin123!"),
        full_name="Marcus Brody (Science Dean)",
        role=RoleEnum.STANDARD_ADMIN,
        department="Natural Sciences",
        is_active=True
    )

    # 2. TEACHERS WITH SUBJECTS
    teacher_bio = User(
        email="teacher_bio@university.edu",
        password_hash=hash_password("Teacher123!"),
        full_name="Dr. Gregor Mendel",
        role=RoleEnum.TEACHER,
        subject="Biology",
        department="Natural Sciences",
        is_active=True
    )

    teacher_chem = User(
        email="teacher_chem@university.edu",
        password_hash=hash_password("Teacher123!"),
        full_name="Dr. Marie Curie",
        role=RoleEnum.TEACHER,
        subject="Chemistry",
        department="Natural Sciences",
        is_active=True
    )

    teacher_phys = User(
        email="teacher_phys@university.edu",
        password_hash=hash_password("Teacher123!"),
        full_name="Prof. Albert Einstein",
        role=RoleEnum.TEACHER,
        subject="Physics",
        department="Natural Sciences",
        is_active=True
    )

    teacher_geo = User(
        email="teacher_geo@university.edu",
        password_hash=hash_password("Teacher123!"),
        full_name="Prof. Alexander Humboldt",
        role=RoleEnum.TEACHER,
        subject="Geography",
        department="Social Sciences",
        is_active=True
    )

    # 3. STUDENTS PRE-REGISTERED FROM SCHOOL DATABASE / EXCEL
    student1 = User(
        email="student1@university.edu",
        password_hash=hash_password("Student123!"),
        full_name="Alice Johnson",
        role=RoleEnum.STUDENT,
        department="Natural Sciences",
        student_id_number="U2026/SCI/001",
        grade_level="Grade 11-A",
        is_active=True
    )

    student2 = User(
        email="student2@university.edu",
        password_hash=hash_password("Student123!"),
        full_name="Bob Martinez",
        role=RoleEnum.STUDENT,
        department="Natural Sciences",
        student_id_number="U2026/SCI/002",
        grade_level="Grade 11-A",
        is_active=True
    )

    student3 = User(
        email="student3@university.edu",
        password_hash=hash_password("Student123!"),
        full_name="Charlie Davis",
        role=RoleEnum.STUDENT,
        department="Social Sciences",
        student_id_number="U2026/SOC/001",
        grade_level="Grade 12-B",
        is_active=True
    )

    student4 = User(
        email="student4@university.edu",
        password_hash=hash_password("Student123!"),
        full_name="Diana Prince",
        role=RoleEnum.STUDENT,
        department="Natural Sciences",
        student_id_number="U2026/SCI/003",
        grade_level="Grade 11-A",
        is_active=True
    )

    student5 = User(
        email="student5@university.edu",
        password_hash=hash_password("Student123!"),
        full_name="Evan Wright",
        role=RoleEnum.STUDENT,
        department="Natural Sciences",
        student_id_number="U2026/SCI/004",
        grade_level="Grade 11-B",
        is_active=True
    )

    student6 = User(
        email="student6@university.edu",
        password_hash=hash_password("Student123!"),
        full_name="Fiona Gallagher",
        role=RoleEnum.STUDENT,
        department="Social Sciences",
        student_id_number="U2026/SOC/002",
        grade_level="Grade 12-A",
        is_active=True
    )

    db.add_all([super_admin, science_admin, teacher_bio, teacher_chem, teacher_phys, teacher_geo, student1, student2, student3, student4, student5, student6])
    db.commit()
    migrate_all_accounts_to_separate_tables(db)

    # 4. COURSES FOR EACH SUBJECT
    course_bio = Course(code="BIO101", title="General Biology & Cell Genetics", department="Natural Sciences", instructor_id=teacher_bio.id)
    course_chem = Course(code="CHEM101", title="Organic Chemistry & Laboratory", department="Natural Sciences", instructor_id=teacher_chem.id)
    course_phys = Course(code="PHYS101", title="Classical Mechanics & Thermodynamics", department="Natural Sciences", instructor_id=teacher_phys.id)
    course_geo = Course(code="GEO101", title="Physical Geography & Cartography", department="Social Sciences", instructor_id=teacher_geo.id)

    db.add_all([course_bio, course_chem, course_phys, course_geo])
    db.commit()

    # 5. ENROLLMENTS
    db.add_all([
        Enrollment(student_id=student1.id, course_id=course_bio.id),
        Enrollment(student_id=student1.id, course_id=course_chem.id),
        Enrollment(student_id=student1.id, course_id=course_phys.id),
        Enrollment(student_id=student2.id, course_id=course_bio.id),
        Enrollment(student_id=student2.id, course_id=course_chem.id),
        Enrollment(student_id=student4.id, course_id=course_bio.id),
        Enrollment(student_id=student4.id, course_id=course_chem.id),
        Enrollment(student_id=student4.id, course_id=course_phys.id),
        Enrollment(student_id=student5.id, course_id=course_bio.id),
        Enrollment(student_id=student5.id, course_id=course_chem.id),
        Enrollment(student_id=student3.id, course_id=course_geo.id),
        Enrollment(student_id=student6.id, course_id=course_geo.id)
    ])
    db.commit()

    # 6. EXAMS IN VARIOUS LIFECYCLE STATES
    now = datetime.utcnow()

    # Exam 1: Biology (ACTIVE)
    exam_bio = Exam(
        course_id=course_bio.id,
        created_by_teacher_id=teacher_bio.id,
        title="BIO101 Term Examination 2026",
        description="Comprehensive evaluation on Cell Structure, Genetics, and Hardy-Weinberg equilibrium.",
        duration_minutes=60,
        start_window=now - timedelta(minutes=10),
        end_window=now + timedelta(hours=4),
        status=ExamStatusEnum.ACTIVE,
        passing_score=50.0
    )

    # Exam 2: Chemistry (ACTIVE)
    exam_chem = Exam(
        course_id=course_chem.id,
        created_by_teacher_id=teacher_chem.id,
        title="CHEM101 Periodic Table & Chemical Reactions Exam",
        description="Stoichiometry, combustion reactions, enthalpy and pH calculations.",
        duration_minutes=45,
        start_window=now - timedelta(minutes=10),
        end_window=now + timedelta(hours=4),
        status=ExamStatusEnum.ACTIVE,
        passing_score=50.0
    )

    # Exam 3: Physics (ACTIVE)
    exam_phys = Exam(
        course_id=course_phys.id,
        created_by_teacher_id=teacher_phys.id,
        title="PHYS101 Classical Mechanics & Relativity Midterm",
        description="Einstein's mass-energy equation, Newton's gravitation, and kinematics.",
        duration_minutes=60,
        start_window=now - timedelta(minutes=10),
        end_window=now + timedelta(hours=4),
        status=ExamStatusEnum.ACTIVE,
        passing_score=50.0
    )

    # Exam 4: Geography (ACTIVE)
    exam_geo = Exam(
        course_id=course_geo.id,
        created_by_teacher_id=teacher_geo.id,
        title="GEO101 Plate Tectonics & Continental Drift",
        description="Lithospheric dynamics and map projections.",
        duration_minutes=45,
        start_window=now - timedelta(minutes=10),
        end_window=now + timedelta(hours=4),
        status=ExamStatusEnum.ACTIVE,
        passing_score=50.0
    )

    db.add_all([exam_bio, exam_chem, exam_phys, exam_geo])
    db.commit()

    # =========================================================
    # 7. STEM QUESTIONS WITH AUTHENTIC LaTeX & CHEMICAL NOTATION
    # =========================================================

    # --- BIOLOGY QUESTIONS ---
    q_b1 = Question(
        exam_id=exam_bio.id,
        type=QuestionTypeEnum.MULTIPLE_CHOICE,
        prompt="In a diploid population in Hardy-Weinberg equilibrium with allele frequencies $p = 0.7$ and $q = 0.3$, what is the expected frequency of heterozygous genotypes according to: $$p^2 + 2pq + q^2 = 1$$",
        points=35.0,
        order_index=1
    )
    db.add(q_b1)
    db.commit()
    db.add_all([
        QuestionOption(question_id=q_b1.id, text="$2pq = 2(0.7)(0.3) = 0.42$ (42%)", is_correct=True),
        QuestionOption(question_id=q_b1.id, text="$p^2 = (0.7)^2 = 0.49$ (49%)", is_correct=False),
        QuestionOption(question_id=q_b1.id, text="$q^2 = (0.3)^2 = 0.09$ (9%)", is_correct=False),
        QuestionOption(question_id=q_b1.id, text="$p + q = 1.00$ (100%)", is_correct=False)
    ])

    q_b2 = Question(
        exam_id=exam_bio.id,
        type=QuestionTypeEnum.TRUE_FALSE,
        prompt="The overall balanced chemical equation for aerobic cellular respiration is accurately given by: $$\\ce{C6H12O6 + 6O2 -> 6CO2 + 6H2O + 38 ATP}$$",
        points=35.0,
        order_index=2
    )
    db.add(q_b2)
    db.commit()
    db.add_all([
        QuestionOption(question_id=q_b2.id, text="True (Correct stoichiometric balance)", is_correct=True),
        QuestionOption(question_id=q_b2.id, text="False (Incorrect stoichiometry)", is_correct=False)
    ])

    q_b3 = Question(
        exam_id=exam_bio.id,
        type=QuestionTypeEnum.SHORT_ANSWER,
        prompt="Describe the structural components of the DNA double helix ($5' \\rightarrow 3'$ antiparallel strands, phosphodiester backbone, and complementary base pairing).",
        points=30.0,
        order_index=3
    )
    db.add(q_b3)

    # --- CHEMISTRY QUESTIONS ---
    q_c1 = Question(
        exam_id=exam_chem.id,
        type=QuestionTypeEnum.MULTIPLE_CHOICE,
        prompt="Consider the complete combustion of methane gas: $$\\ce{CH4(g) + 2O2(g) -> CO2(g) + 2H2O(l)}$$ What is the stoichiometric mole ratio between $\\ce{CH4}$ and $\\ce{O2}$?",
        points=35.0,
        order_index=1
    )
    db.add(q_c1)
    db.commit()
    db.add_all([
        QuestionOption(question_id=q_c1.id, text="$1 : 2$ mole ratio", is_correct=True),
        QuestionOption(question_id=q_c1.id, text="$1 : 1$ mole ratio", is_correct=False),
        QuestionOption(question_id=q_c1.id, text="$2 : 1$ mole ratio", is_correct=False),
        QuestionOption(question_id=q_c1.id, text="$1 : 4$ mole ratio", is_correct=False)
    ])

    q_c2 = Question(
        exam_id=exam_chem.id,
        type=QuestionTypeEnum.MULTIPLE_CHOICE,
        prompt="What is the hydronium ion concentration $[\\ce{H3O+}]$ for an aqueous solution at $25^\\circ\\text{C}$ with $\\text{pH} = 3.0$ using: $$\\text{pH} = -\\log_{10}[\\ce{H3O+}]$$",
        points=35.0,
        order_index=2
    )
    db.add(q_c2)
    db.commit()
    db.add_all([
        QuestionOption(question_id=q_c2.id, text="$[\\ce{H3O+}] = 1.0 \\times 10^{-3}\\text{ M}$", is_correct=True),
        QuestionOption(question_id=q_c2.id, text="$[\\ce{H3O+}] = 1.0 \\times 10^{-7}\\text{ M}$", is_correct=False),
        QuestionOption(question_id=q_c2.id, text="$[\\ce{H3O+}] = 3.0 \\times 10^{-1}\\text{ M}$", is_correct=False),
        QuestionOption(question_id=q_c2.id, text="$[\\ce{H3O+}] = 1.0 \\times 10^{-11}\\text{ M}$", is_correct=False)
    ])

    q_c3 = Question(
        exam_id=exam_chem.id,
        type=QuestionTypeEnum.TRUE_FALSE,
        prompt="According to the Gibbs free energy relation $$\\Delta G^\\circ = \\Delta H^\\circ - T\\Delta S^\\circ$$, a chemical reaction is thermodynamically spontaneous at all temperatures whenever $\\Delta H^\\circ < 0$ (exothermic) and $\\Delta S^\\circ > 0$ (entropy increases).",
        points=30.0,
        order_index=3
    )
    db.add(q_c3)
    db.commit()
    db.add_all([
        QuestionOption(question_id=q_c3.id, text="True (Spontaneous under all conditions)", is_correct=True),
        QuestionOption(question_id=q_c3.id, text="False (Only spontaneous at low T)", is_correct=False)
    ])

    # --- PHYSICS QUESTIONS ---
    q_p1 = Question(
        exam_id=exam_phys.id,
        type=QuestionTypeEnum.MULTIPLE_CHOICE,
        prompt="According to Einstein's mass-energy equivalence $$E = mc^2$$, what is the total rest-mass energy equivalent of $m = 2.0\\text{ kg}$ where the speed of light in vacuum is $c \\approx 3.0 \\times 10^8\\text{ m/s}$?",
        points=50.0,
        order_index=1
    )
    db.add(q_p1)
    db.commit()
    db.add_all([
        QuestionOption(question_id=q_p1.id, text="$$E = (2.0)(3.0 \\times 10^8)^2 = 1.8 \\times 10^{17}\\text{ Joules}$$", is_correct=True),
        QuestionOption(question_id=q_p1.id, text="$$E = (2.0)(3.0 \\times 10^8) = 6.0 \\times 10^8\\text{ Joules}$$", is_correct=False),
        QuestionOption(question_id=q_p1.id, text="$$E = 9.0 \\times 10^{16}\\text{ Joules}$$", is_correct=False)
    ])

    q_p2 = Question(
        exam_id=exam_phys.id,
        type=QuestionTypeEnum.TRUE_FALSE,
        prompt="Newton's Law of Universal Gravitation states: $$F = G \\frac{m_1 m_2}{r^2}$$. If the orbital distance $r$ is doubled, the attractive force decreases to $\\frac{1}{4}F$ following the inverse-square law.",
        points=50.0,
        order_index=2
    )
    db.add(q_p2)
    db.commit()
    db.add_all([
        QuestionOption(question_id=q_p2.id, text="True (Inverse-Square Law verified)", is_correct=True),
        QuestionOption(question_id=q_p2.id, text="False (Linear reduction to 1/2)", is_correct=False)
    ])

    # --- GEOGRAPHY QUESTIONS ---
    q_g1 = Question(
        exam_id=exam_geo.id,
        type=QuestionTypeEnum.MULTIPLE_CHOICE,
        prompt="Alfred Wegener's theory of Continental Drift proposed that all modern continents were originally joined in a single supercontinent known as:",
        points=50.0,
        order_index=1
    )
    db.add(q_g1)
    db.commit()
    db.add_all([
        QuestionOption(question_id=q_g1.id, text="Pangaea", is_correct=True),
        QuestionOption(question_id=q_g1.id, text="Gondwana", is_correct=False),
        QuestionOption(question_id=q_g1.id, text="Laurasia", is_correct=False)
    ])

    q_g2 = Question(
        exam_id=exam_geo.id,
        type=QuestionTypeEnum.TRUE_FALSE,
        prompt="Subduction zones occur where an oceanic tectonic plate slides beneath a continental plate into the mantle.",
        points=50.0,
        order_index=2
    )
    db.add(q_g2)
    db.commit()
    db.add_all([
        QuestionOption(question_id=q_g2.id, text="True", is_correct=True),
        QuestionOption(question_id=q_g2.id, text="False", is_correct=False)
    ])

    # =========================================================
    # 8. SEEDED STUDENT SESSIONS FOR ANALYTICS VISUALIZATION
    # =========================================================
    # Student 4 (Diana Prince) - High Honor Roll (95%)
    s_diana = ExamSession(
        exam_id=exam_bio.id,
        student_id=student4.id,
        started_at=now - timedelta(hours=2),
        submitted_at=now - timedelta(hours=1, minutes=10),
        status=SessionStatusEnum.SUBMITTED,
        total_score=95.0,
        is_passed=True,
        graded_at=now - timedelta(hours=1)
    )
    db.add(s_diana)
    db.commit()
    db.add_all([
        StudentAnswer(session_id=s_diana.id, question_id=q_b1.id, selected_option_id=[o.id for o in q_b1.options if o.is_correct][0], points_awarded=35.0),
        StudentAnswer(session_id=s_diana.id, question_id=q_b2.id, selected_option_id=[o.id for o in q_b2.options if o.is_correct][0], points_awarded=35.0),
        StudentAnswer(session_id=s_diana.id, question_id=q_b3.id, text_response="Antiparallel double helix with adenine pairing to thymine and cytosine to guanine.", points_awarded=25.0)
    ])

    # Student 2 (Bob Martinez) - Distinction (85%)
    s_bob = ExamSession(
        exam_id=exam_bio.id,
        student_id=student2.id,
        started_at=now - timedelta(hours=1, minutes=40),
        submitted_at=now - timedelta(hours=1),
        status=SessionStatusEnum.SUBMITTED,
        total_score=85.0,
        is_passed=True,
        graded_at=now - timedelta(minutes=50)
    )
    db.add(s_bob)
    db.commit()
    db.add_all([
        StudentAnswer(session_id=s_bob.id, question_id=q_b1.id, selected_option_id=[o.id for o in q_b1.options if o.is_correct][0], points_awarded=35.0),
        StudentAnswer(session_id=s_bob.id, question_id=q_b2.id, selected_option_id=[o.id for o in q_b2.options if o.is_correct][0], points_awarded=35.0),
        StudentAnswer(session_id=s_bob.id, question_id=q_b3.id, text_response="Double helix with nucleotide bases.", points_awarded=15.0)
    ])

    # Student 5 (Evan Wright) - Merit (68%)
    s_evan = ExamSession(
        exam_id=exam_bio.id,
        student_id=student5.id,
        started_at=now - timedelta(hours=1, minutes=20),
        submitted_at=now - timedelta(minutes=30),
        status=SessionStatusEnum.SUBMITTED,
        total_score=68.0,
        is_passed=True,
        graded_at=now - timedelta(minutes=25)
    )
    db.add(s_evan)
    db.commit()
    db.add_all([
        StudentAnswer(session_id=s_evan.id, question_id=q_b1.id, selected_option_id=[o.id for o in q_b1.options if not o.is_correct][0], points_awarded=0.0),
        StudentAnswer(session_id=s_evan.id, question_id=q_b2.id, selected_option_id=[o.id for o in q_b2.options if o.is_correct][0], points_awarded=35.0),
        StudentAnswer(session_id=s_evan.id, question_id=q_b3.id, text_response="DNA has sugar phosphate backbone.", points_awarded=33.0)
    ])

    # Student 3 (Charlie Davis) - At Risk / Below Passing (45%)
    s_charlie = ExamSession(
        exam_id=exam_geo.id,
        student_id=student3.id,
        started_at=now - timedelta(hours=2),
        submitted_at=now - timedelta(hours=1, minutes=20),
        status=SessionStatusEnum.SUBMITTED,
        total_score=45.0,
        is_passed=False,
        tab_switch_count=1,
        graded_at=now - timedelta(hours=1)
    )
    db.add(s_charlie)
    db.commit()
    db.add_all([
        StudentAnswer(session_id=s_charlie.id, question_id=q_g1.id, selected_option_id=[o.id for o in q_g1.options if not o.is_correct][0], points_awarded=0.0),
        StudentAnswer(session_id=s_charlie.id, question_id=q_g2.id, selected_option_id=[o.id for o in q_g2.options if o.is_correct][0], points_awarded=45.0)
    ])

    # Student 6 (Fiona Gallagher) - At Risk / Flagged Proctoring (35%)
    s_fiona = ExamSession(
        exam_id=exam_geo.id,
        student_id=student6.id,
        started_at=now - timedelta(hours=1),
        submitted_at=now - timedelta(minutes=15),
        status=SessionStatusEnum.SUBMITTED,
        total_score=35.0,
        is_passed=False,
        tab_switch_count=3,
        is_flagged=True,
        violation_log="[13:10:02] TAB_SWITCH: Switched tab\n[13:12:15] FULLSCREEN_EXIT: Exited fullscreen\n[13:14:00] TAB_SWITCH: Lost window focus",
        graded_at=now - timedelta(minutes=10)
    )
    db.add(s_fiona)
    db.commit()

    db.close()
    print("Database reseeded with rich STEM LaTeX/mhchem content and realistic analytics distribution!")

if __name__ == "__main__":
    seed_database(force=True)

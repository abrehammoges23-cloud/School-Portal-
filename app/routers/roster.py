import json
import os
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple
from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app.audit import log_audit
from app.auth import require_roles
from app.database import get_db
from app.models import (
    AdminRoster,
    Course,
    FinalStudentResult,
    ROSTER_ASSESSMENT_COMPONENTS,
    RoleEnum,
    RosterStatusEnum,
    TeacherRoster,
    User,
)
from app.roster_service import (
    ADMIN_GRADE_CHOICES,
    COMPONENT_LABEL_MAP,
    SECTION_CHOICES,
    apply_ethiopian_ranking,
    build_tabular_export_response,
    compute_cohort_analytics,
    get_roster_students,
    normalize_section,
    parse_strict_cutoff,
    safe_json_loads,
)
from app.routers.teacher import get_teacher_courses, get_teacher_grade_levels, get_teacher_subjects

router = APIRouter(tags=["roster"])
templates = Jinja2Templates(
    directory=os.path.join(os.path.dirname(os.path.dirname(__file__)), "templates")
)

VALID_SEMESTERS = ["Semester one", "Semester two", "Semester three"]


def _normalize_semester(raw_sem: Optional[str]) -> str:
    if not raw_sem:
        return "Semester one"
    cleaned = str(raw_sem).strip()
    for s in VALID_SEMESTERS:
        if cleaned.lower() == s.lower():
            return s
    return "Semester one"


def _grade_matches(student_grade: Optional[str], target_grade: str) -> bool:
    sg = (student_grade or "").strip().lower()
    tg = (target_grade or "").strip().lower()
    if not sg or not tg:
        return False
    return sg == tg or tg in sg or sg in tg


def _section_matches(student_section: Optional[str], target_section: str) -> bool:
    norm_s = normalize_section(student_section)
    norm_t = normalize_section(target_section)
    if norm_s and norm_t:
        return norm_s == norm_t
    return (student_section or "").strip().lower() == (target_section or "").strip().lower()



def _teacher_section_options(user: User) -> List[str]:
    raw_sec = getattr(user, "section", None) or ""
    secs: List[str] = []
    for part in str(raw_sec).split(","):
        norm = normalize_section(part)
        if norm and norm not in secs:
            secs.append(norm)
    return secs if secs else SECTION_CHOICES


def _teacher_grade_options(user: User) -> List[str]:
    grades = get_teacher_grade_levels(user)
    return grades if grades else ADMIN_GRADE_CHOICES


def _build_teacher_rows(
    students: List[User],
    selected_keys: List[str],
    existing_map: Dict[str, Dict[str, Any]],
    cut_off: float,
    strict_all_filled: bool,
) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    rows: List[Dict[str, Any]] = []
    for idx, stu in enumerate(students, start=1):
        prev_entry = existing_map.get(stu.id, {})
        prev_comps = prev_entry.get("components") or {}

        comp_values: Dict[str, Optional[float]] = {}
        missing_or_invalid = False
        running_sum = 0.0

        for key in selected_keys:
            raw_val = prev_comps.get(key)
            if raw_val is None or str(raw_val).strip() == "":
                if strict_all_filled:
                    missing_or_invalid = True
                comp_values[key] = None
            else:
                try:
                    fval = float(raw_val)
                    if fval < 0:
                        return [], f"Score for {stu.full_name} ({COMPONENT_LABEL_MAP.get(key, key)}) cannot be negative."
                    comp_values[key] = round(fval, 2)
                    running_sum += fval
                except (ValueError, TypeError):
                    if strict_all_filled:
                        missing_or_invalid = True
                    comp_values[key] = None

        if strict_all_filled and missing_or_invalid:
            return [], "All checked assessment components must be filled with valid numbers before calculating."

        if round(running_sum, 2) > 100.0:
            return [], f"Total sum ({round(running_sum, 2)}) for {stu.full_name} exceeds 100. Subject sum must be out of 100."

        has_any_val = any(v is not None for v in comp_values.values())
        calculated_sum = round(running_sum, 2) if (has_any_val or strict_all_filled) else None
        status_label = None
        if calculated_sum is not None:
            status_label = "PASS" if calculated_sum >= cut_off else "FAIL"

        rows.append({
            "roll_number": idx,
            "student_id": stu.id,
            "student_full_name": stu.full_name,
            "student_code": stu.student_id_number or stu.email,
            "grade_level": stu.grade_level or "",
            "section": stu.section or "",
            "components": comp_values,
            "calculated_sum": calculated_sum,
            "status": status_label,
        })

    return rows, None


@router.get("/teacher/roster", response_class=HTMLResponse)
def teacher_roster_page(
    request: Request,
    roster_id: Optional[str] = None,
    academic_year: Optional[str] = None,
    semester: Optional[str] = None,
    roster_date: Optional[str] = None,
    grade_level: Optional[str] = None,
    section: Optional[str] = None,
    subject: Optional[str] = None,
    cut_off_point: Optional[str] = None,
    description: Optional[str] = None,
    components: List[str] = Query([]),
    show_previous: Optional[str] = None,
    msg: Optional[str] = None,
    error: Optional[str] = None,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.TEACHER])),
):
    teacher_subjects = get_teacher_subjects(user)
    teacher_grades = _teacher_grade_options(user)
    teacher_sections = _teacher_section_options(user)
    teacher_courses = get_teacher_courses(db, user)

    saved_rosters = (
        db.query(TeacherRoster)
        .filter(TeacherRoster.teacher_id == user.id)
        .order_by(TeacherRoster.academic_year.desc(), TeacherRoster.updated_at.desc())
        .all()
    )

    active_roster: Optional[TeacherRoster] = None
    if roster_id:
        active_roster = db.query(TeacherRoster).filter(
            TeacherRoster.id == roster_id, TeacherRoster.teacher_id == user.id
        ).first()

    sel_year = (academic_year or (active_roster.academic_year if active_roster else "2026/2027")).strip() or "2026/2027"
    sel_semester = _normalize_semester(
        semester if semester is not None else (active_roster.semester if active_roster else "Semester one")
    )
    sel_roster_date = (
        roster_date.strip()
        if roster_date is not None
        else ((active_roster.roster_date or "") if active_roster else "")
    )
    sel_grade = (grade_level or (active_roster.grade_level if active_roster else (teacher_grades[0] if teacher_grades else "Grade 9"))).strip()
    sel_section = normalize_section(section) or (active_roster.section if active_roster else (teacher_sections[0] if teacher_sections else "Section 1"))
    sel_subject = (subject or (active_roster.subject if active_roster else (teacher_subjects[0] if teacher_subjects else ""))).strip()
    sel_desc = description if description is not None else (active_roster.description if active_roster else "")

    valid_comp_keys = [k for k, _ in ROSTER_ASSESSMENT_COMPONENTS]
    if components:
        sel_components = [k for k in components if k in valid_comp_keys]
    elif active_roster:
        sel_components = [k for k in safe_json_loads(active_roster.selected_components_json, []) if k in valid_comp_keys]
    else:
        sel_components = ["mid_exam", "final_exam", "individual_assignment", "class_work"]

    ok_cutoff, cutoff_val, cutoff_err = parse_strict_cutoff(
        cut_off_point if cut_off_point is not None else (active_roster.cut_off_point if active_roster else 50.0)
    )
    if not ok_cutoff:
        cutoff_val = 50.0
        if not error and cut_off_point is not None:
            error = cutoff_err

    existing_map: Dict[str, Dict[str, Any]] = {}
    if active_roster:
        for res in active_roster.student_results:
            comp_data = safe_json_loads(res.component_scores_json, {})
            existing_map[res.student_id] = {
                "components": comp_data,
                "calculated_sum": res.total_sum,
                "status": res.status,
            }

    students = get_roster_students(db, sel_grade, sel_section, sel_subject or None)
    rows, build_err = _build_teacher_rows(
        students=students,
        selected_keys=sel_components,
        existing_map=existing_map,
        cut_off=cutoff_val,
        strict_all_filled=False,
    )
    if build_err and not error:
        error = build_err

    previous_by_year_map: Dict[str, Dict[str, Any]] = {}
    for sr in saved_rosters:
        yr = (sr.academic_year or "2026/2027").strip() or "2026/2027"
        sem_val = _normalize_semester(getattr(sr, "semester", None))
        r_date_val = getattr(sr, "roster_date", None) or ""
        bucket = previous_by_year_map.setdefault(yr, {
            "academic_year": yr,
            "subjects": [],
            "rosters": [],
        })
        if sr.subject and sr.subject not in bucket["subjects"]:
            bucket["subjects"].append(sr.subject)
        bucket["rosters"].append({
            "id": sr.id,
            "academic_year": yr,
            "semester": sem_val,
            "roster_date": r_date_val,
            "subject": sr.subject,
            "grade_level": sr.grade_level,
            "section": sr.section,
            "cut_off_point": sr.cut_off_point,
            "status": sr.status.value if hasattr(sr.status, "value") else str(sr.status),
            "student_count": len(sr.student_results),
            "updated_at": sr.updated_at,
        })

    previous_by_year = list(previous_by_year_map.values())
    previous_open_default = bool(show_previous and show_previous.lower() in ("1", "true", "yes"))

    return templates.TemplateResponse(
        request=request,
        name="teacher/roster.html",
        context={
            "user": user,
            "teacher_subjects": teacher_subjects,
            "teacher_grades": teacher_grades,
            "teacher_courses": teacher_courses,
            "section_choices": teacher_sections,
            "teacher_sections": teacher_sections,
            "assessment_components": ROSTER_ASSESSMENT_COMPONENTS,
            "component_label_map": COMPONENT_LABEL_MAP,
            "saved_rosters": saved_rosters,
            "previous_by_year": previous_by_year,
            "previous_open_default": previous_open_default,
            "active_roster": active_roster,
            "academic_year": sel_year,
            "semester": sel_semester,
            "roster_date": sel_roster_date,
            "grade_level": sel_grade,
            "section": sel_section,
            "subject": sel_subject,
            "cut_off_point": cutoff_val,
            "selected_components": sel_components,
            "description": sel_desc or "",
            "rows": rows,
            "msg": msg,
            "error": error,
        },
    )


@router.post("/teacher/roster/generate")
async def teacher_roster_generate(
    request: Request,
    academic_year: str = Form("2026/2027"),
    semester: str = Form("Semester one"),
    roster_date: Optional[str] = Form(""),
    grade_level: str = Form(...),
    section: str = Form(...),
    subject: str = Form(...),
    cut_off_point: str = Form(...),
    components: List[str] = Form([]),
    description: Optional[str] = Form(""),
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.TEACHER])),
):
    teacher_subjects = get_teacher_subjects(user)
    if teacher_subjects and subject.strip() not in teacher_subjects:
        raise HTTPException(status_code=403, detail="You are not authorized to prepare a roster for this subject.")

    ok_cutoff, cutoff_val, cutoff_err = parse_strict_cutoff(cut_off_point)
    if not ok_cutoff:
        return RedirectResponse(
            url=f"/teacher/roster?error={cutoff_err}",
            status_code=status.HTTP_302_FOUND,
        )

    norm_sec = normalize_section(section)
    if not norm_sec:
        return RedirectResponse(
            url="/teacher/roster?error=Please+select+a+valid+section+(Section+1+to+Section+10).",
            status_code=status.HTTP_302_FOUND,
        )

    valid_keys = [k for k, _ in ROSTER_ASSESSMENT_COMPONENTS]
    sel_comps = [k for k in components if k in valid_keys]
    if not sel_comps:
        return RedirectResponse(
            url="/teacher/roster?error=Please+check+at+least+one+assessment+component.",
            status_code=status.HTTP_302_FOUND,
        )

    clean_year = academic_year.strip() or "2026/2027"
    clean_sem = _normalize_semester(semester)
    clean_date = (roster_date or "").strip() or None
    clean_grade = grade_level.strip()
    clean_subj = subject.strip()

    try:
        roster = db.query(TeacherRoster).filter(
            TeacherRoster.teacher_id == user.id,
            TeacherRoster.grade_level == clean_grade,
            TeacherRoster.section == norm_sec,
            TeacherRoster.subject == clean_subj,
            TeacherRoster.academic_year == clean_year,
            TeacherRoster.semester == clean_sem,
        ).first()

        matched_course = db.query(Course).filter(
            Course.grade_level == clean_grade,
            Course.title.ilike(f"%{clean_subj}%"),
        ).first()

        if not roster:
            roster = TeacherRoster(
                teacher_id=user.id,
                course_id=matched_course.id if matched_course else None,
                academic_year=clean_year,
                semester=clean_sem,
                roster_date=clean_date,
                grade_level=clean_grade,
                section=norm_sec,
                subject=clean_subj,
                cut_off_point=cutoff_val,
                selected_components_json=json.dumps(sel_comps),
                description=(description or "").strip() or None,
                status=RosterStatusEnum.DRAFT,
            )
            db.add(roster)
        else:
            roster.semester = clean_sem
            roster.roster_date = clean_date
            roster.cut_off_point = cutoff_val
            roster.selected_components_json = json.dumps(sel_comps)
            roster.description = (description or "").strip() or None
            if matched_course:
                roster.course_id = matched_course.id

        db.commit()
        return RedirectResponse(
            url=f"/teacher/roster?roster_id={roster.id}&msg=Roster+generated+successfully.",
            status_code=status.HTTP_302_FOUND,
        )
    except Exception as exc:
        db.rollback()
        return RedirectResponse(
            url=f"/teacher/roster?error=Failed+to+generate+roster:+{str(exc)[:140]}",
            status_code=status.HTTP_302_FOUND,
        )


@router.post("/teacher/roster/calculate")
async def teacher_roster_calculate(
    request: Request,
    roster_id: Optional[str] = Form(None),
    academic_year: str = Form("2026/2027"),
    semester: str = Form("Semester one"),
    roster_date: Optional[str] = Form(""),
    grade_level: str = Form(...),
    section: str = Form(...),
    subject: str = Form(...),
    cut_off_point: str = Form(...),
    components: List[str] = Form([]),
    description: Optional[str] = Form(""),
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.TEACHER])),
):
    teacher_subjects = get_teacher_subjects(user)
    if teacher_subjects and subject.strip() not in teacher_subjects:
        raise HTTPException(status_code=403, detail="You are not authorized for this subject.")

    ok_cutoff, cutoff_val, cutoff_err = parse_strict_cutoff(cut_off_point)
    if not ok_cutoff:
        return RedirectResponse(
            url=f"/teacher/roster?{'roster_id=' + roster_id + '&' if roster_id else ''}error={cutoff_err}",
            status_code=status.HTTP_302_FOUND,
        )

    norm_sec = normalize_section(section) or "Section 1"
    valid_keys = [k for k, _ in ROSTER_ASSESSMENT_COMPONENTS]
    sel_comps = [k for k in components if k in valid_keys]
    if not sel_comps:
        return RedirectResponse(
            url=f"/teacher/roster?{'roster_id=' + roster_id + '&' if roster_id else ''}error=Select+at+least+one+assessment+component.",
            status_code=status.HTTP_302_FOUND,
        )

    form_data = await request.form()
    students = get_roster_students(db, grade_level.strip(), norm_sec, subject.strip())

    submitted_map: Dict[str, Dict[str, Any]] = {}
    for stu in students:
        comp_dict: Dict[str, Any] = {}
        for c_key in sel_comps:
            field_name = f"score_{stu.id}_{c_key}"
            raw_v = form_data.get(field_name)
            comp_dict[c_key] = "" if raw_v is None else str(raw_v).strip()
        submitted_map[stu.id] = {"components": comp_dict}

    rows, err_msg = _build_teacher_rows(
        students=students,
        selected_keys=sel_comps,
        existing_map=submitted_map,
        cut_off=cutoff_val,
        strict_all_filled=True,
    )
    if err_msg:
        return RedirectResponse(
            url=f"/teacher/roster?{'roster_id=' + roster_id + '&' if roster_id else ''}error={err_msg}",
            status_code=status.HTTP_302_FOUND,
        )

    try:
        clean_year = academic_year.strip() or "2026/2027"
        clean_sem = _normalize_semester(semester)
        clean_date = (roster_date or "").strip() or None
        clean_grade = grade_level.strip()
        clean_subj = subject.strip()

        roster = None
        if roster_id:
            roster = db.query(TeacherRoster).filter(
                TeacherRoster.id == roster_id, TeacherRoster.teacher_id == user.id
            ).first()
        if not roster:
            roster = db.query(TeacherRoster).filter(
                TeacherRoster.teacher_id == user.id,
                TeacherRoster.grade_level == clean_grade,
                TeacherRoster.section == norm_sec,
                TeacherRoster.subject == clean_subj,
                TeacherRoster.academic_year == clean_year,
                TeacherRoster.semester == clean_sem,
            ).first()

        if not roster:
            roster = TeacherRoster(
                teacher_id=user.id,
                academic_year=clean_year,
                semester=clean_sem,
                roster_date=clean_date,
                grade_level=clean_grade,
                section=norm_sec,
                subject=clean_subj,
                cut_off_point=cutoff_val,
                selected_components_json=json.dumps(sel_comps),
                description=(description or "").strip() or None,
                status=RosterStatusEnum.CALCULATED,
            )
            db.add(roster)
            db.flush()
        else:
            roster.academic_year = clean_year
            roster.semester = clean_sem
            roster.roster_date = clean_date
            roster.grade_level = clean_grade
            roster.section = norm_sec
            roster.subject = clean_subj
            roster.cut_off_point = cutoff_val
            roster.selected_components_json = json.dumps(sel_comps)
            roster.description = (description or "").strip() or None
            if roster.status != RosterStatusEnum.SUBMITTED:
                roster.status = RosterStatusEnum.CALCULATED

        now = datetime.utcnow()
        for r in rows:
            existing_row = db.query(FinalStudentResult).filter(
                FinalStudentResult.teacher_roster_id == roster.id,
                FinalStudentResult.admin_roster_id.is_(None),
                FinalStudentResult.student_id == r["student_id"],
            ).first()
            subj_payload = {clean_subj: r["calculated_sum"]}
            if existing_row:
                existing_row.roll_number = r["roll_number"]
                existing_row.student_full_name = r["student_full_name"]
                existing_row.student_code = r["student_code"]
                existing_row.academic_year = clean_year
                existing_row.grade_level = clean_grade
                existing_row.section = norm_sec
                existing_row.component_scores_json = json.dumps(r["components"])
                existing_row.subject_scores_json = json.dumps(subj_payload)
                existing_row.total_sum = float(r["calculated_sum"])
                existing_row.average_score = float(r["calculated_sum"])
                existing_row.status = r["status"]
                existing_row.calculated_at = now
            else:
                db.add(FinalStudentResult(
                    teacher_roster_id=roster.id,
                    admin_roster_id=None,
                    student_id=r["student_id"],
                    academic_year=clean_year,
                    roll_number=r["roll_number"],
                    student_full_name=r["student_full_name"],
                    student_code=r["student_code"],
                    grade_level=clean_grade,
                    section=norm_sec,
                    subject_scores_json=json.dumps(subj_payload),
                    component_scores_json=json.dumps(r["components"]),
                    total_sum=float(r["calculated_sum"]),
                    average_score=float(r["calculated_sum"]),
                    status=r["status"],
                    calculated_at=now,
                ))

        db.commit()
        log_audit(
            db, "TEACHER_ROSTER_CALCULATED", user=user, request=request,
            target_type="teacher_roster", target_id=roster.id,
            details={"subject": clean_subj, "grade": clean_grade, "section": norm_sec, "semester": clean_sem, "cut_off": cutoff_val},
        )
        return RedirectResponse(
            url=f"/teacher/roster?roster_id={roster.id}&msg=Scores+calculated+successfully+(out+of+100).+You+can+re-calculate+anytime.",
            status_code=status.HTTP_302_FOUND,
        )
    except Exception as exc:
        db.rollback()
        return RedirectResponse(
            url=f"/teacher/roster?{'roster_id=' + roster_id + '&' if roster_id else ''}error=Calculation+error:+{str(exc)[:140]}",
            status_code=status.HTTP_302_FOUND,
        )


@router.post("/teacher/roster/submit")
async def teacher_roster_submit(
    request: Request,
    roster_id: Optional[str] = Form(None),
    academic_year: str = Form("2026/2027"),
    semester: str = Form("Semester one"),
    roster_date: Optional[str] = Form(""),
    grade_level: str = Form(...),
    section: str = Form(...),
    subject: str = Form(...),
    cut_off_point: str = Form(...),
    components: List[str] = Form([]),
    description: Optional[str] = Form(""),
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.TEACHER])),
):
    teacher_subjects = get_teacher_subjects(user)
    if teacher_subjects and subject.strip() not in teacher_subjects:
        raise HTTPException(status_code=403, detail="Unauthorized subject submission.")

    ok_cutoff, cutoff_val, cutoff_err = parse_strict_cutoff(cut_off_point)
    if not ok_cutoff:
        return RedirectResponse(
            url=f"/teacher/roster?{'roster_id=' + roster_id + '&' if roster_id else ''}error={cutoff_err}",
            status_code=status.HTTP_302_FOUND,
        )

    norm_sec = normalize_section(section) or "Section 1"
    valid_keys = [k for k, _ in ROSTER_ASSESSMENT_COMPONENTS]
    sel_comps = [k for k in components if k in valid_keys]
    if not sel_comps:
        return RedirectResponse(
            url=f"/teacher/roster?{'roster_id=' + roster_id + '&' if roster_id else ''}error=Select+at+least+one+assessment+component.",
            status_code=status.HTTP_302_FOUND,
        )

    form_data = await request.form()
    students = get_roster_students(db, grade_level.strip(), norm_sec, subject.strip())
    submitted_map: Dict[str, Dict[str, Any]] = {}
    for stu in students:
        comp_dict = {}
        for c_key in sel_comps:
            raw_v = form_data.get(f"score_{stu.id}_{c_key}")
            comp_dict[c_key] = "" if raw_v is None else str(raw_v).strip()
        submitted_map[stu.id] = {"components": comp_dict}

    rows, err_msg = _build_teacher_rows(
        students=students,
        selected_keys=sel_comps,
        existing_map=submitted_map,
        cut_off=cutoff_val,
        strict_all_filled=True,
    )
    if err_msg:
        return RedirectResponse(
            url=f"/teacher/roster?{'roster_id=' + roster_id + '&' if roster_id else ''}error={err_msg}",
            status_code=status.HTTP_302_FOUND,
        )

    clean_year = academic_year.strip() or "2026/2027"
    clean_sem = _normalize_semester(semester)
    clean_date = (roster_date or "").strip() or None
    clean_grade = grade_level.strip()
    clean_subj = subject.strip()

    try:
        roster = None
        if roster_id:
            roster = db.query(TeacherRoster).filter(
                TeacherRoster.id == roster_id, TeacherRoster.teacher_id == user.id
            ).first()
        if not roster:
            roster = db.query(TeacherRoster).filter(
                TeacherRoster.teacher_id == user.id,
                TeacherRoster.grade_level == clean_grade,
                TeacherRoster.section == norm_sec,
                TeacherRoster.subject == clean_subj,
                TeacherRoster.academic_year == clean_year,
                TeacherRoster.semester == clean_sem,
            ).first()

        if not roster:
            roster = TeacherRoster(
                teacher_id=user.id,
                academic_year=clean_year,
                semester=clean_sem,
                roster_date=clean_date,
                grade_level=clean_grade,
                section=norm_sec,
                subject=clean_subj,
                cut_off_point=cutoff_val,
                selected_components_json=json.dumps(sel_comps),
                description=(description or "").strip() or None,
                status=RosterStatusEnum.SUBMITTED,
                submitted_at=datetime.utcnow(),
            )
            db.add(roster)
            db.flush()
        else:
            roster.academic_year = clean_year
            roster.semester = clean_sem
            roster.roster_date = clean_date
            roster.grade_level = clean_grade
            roster.section = norm_sec
            roster.subject = clean_subj
            roster.cut_off_point = cutoff_val
            roster.selected_components_json = json.dumps(sel_comps)
            roster.description = (description or "").strip() or None
            roster.status = RosterStatusEnum.SUBMITTED
            roster.submitted_at = datetime.utcnow()

        now = datetime.utcnow()
        for r in rows:
            existing_row = db.query(FinalStudentResult).filter(
                FinalStudentResult.teacher_roster_id == roster.id,
                FinalStudentResult.admin_roster_id.is_(None),
                FinalStudentResult.student_id == r["student_id"],
            ).first()
            subj_payload = {clean_subj: r["calculated_sum"]}
            if existing_row:
                existing_row.roll_number = r["roll_number"]
                existing_row.student_full_name = r["student_full_name"]
                existing_row.student_code = r["student_code"]
                existing_row.academic_year = clean_year
                existing_row.grade_level = clean_grade
                existing_row.section = norm_sec
                existing_row.component_scores_json = json.dumps(r["components"])
                existing_row.subject_scores_json = json.dumps(subj_payload)
                existing_row.total_sum = float(r["calculated_sum"])
                existing_row.average_score = float(r["calculated_sum"])
                existing_row.status = r["status"]
                existing_row.calculated_at = now
            else:
                db.add(FinalStudentResult(
                    teacher_roster_id=roster.id,
                    admin_roster_id=None,
                    student_id=r["student_id"],
                    academic_year=clean_year,
                    roll_number=r["roll_number"],
                    student_full_name=r["student_full_name"],
                    student_code=r["student_code"],
                    grade_level=clean_grade,
                    section=norm_sec,
                    subject_scores_json=json.dumps(subj_payload),
                    component_scores_json=json.dumps(r["components"]),
                    total_sum=float(r["calculated_sum"]),
                    average_score=float(r["calculated_sum"]),
                    status=r["status"],
                    calculated_at=now,
                ))

        db.commit()
        log_audit(
            db, "TEACHER_ROSTER_SUBMITTED", user=user, request=request,
            target_type="teacher_roster", target_id=roster.id,
            details={"subject": clean_subj, "grade": clean_grade, "section": norm_sec, "semester": clean_sem, "students": len(rows)},
        )
        return RedirectResponse(
            url=f"/teacher/roster?roster_id={roster.id}&msg=Submitted+to+Admin+Main+Roster+without+errors.",
            status_code=status.HTTP_302_FOUND,
        )
    except Exception as exc:
        db.rollback()
        return RedirectResponse(
            url=f"/teacher/roster?{'roster_id=' + roster_id + '&' if roster_id else ''}error=Submission+rolled+back+due+to+error:+{str(exc)[:140]}",
            status_code=status.HTTP_302_FOUND,
        )


@router.post("/teacher/roster/{roster_id}/submit-admin")
def teacher_roster_submit_existing(
    roster_id: str,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.TEACHER])),
):
    roster = (
        db.query(TeacherRoster)
        .filter(TeacherRoster.id == roster_id, TeacherRoster.teacher_id == user.id)
        .first()
    )
    if not roster:
        raise HTTPException(status_code=404, detail="Roster not found.")

    if not roster.student_results:
        return RedirectResponse(
            url=f"/teacher/roster?roster_id={roster.id}&show_previous=1&error=Open+and+calculate+student+scores+before+submitting+to+Admin.",
            status_code=status.HTTP_302_FOUND,
        )

    for res in roster.student_results:
        if res.status not in ("PASS", "FAIL") or res.calculated_at is None:
            return RedirectResponse(
                url=f"/teacher/roster?roster_id={roster.id}&show_previous=1&error=Please+calculate+all+scores+first+before+submitting+to+Admin.",
                status_code=status.HTTP_302_FOUND,
            )

    try:
        roster.status = RosterStatusEnum.SUBMITTED
        roster.submitted_at = datetime.utcnow()
        db.commit()
        log_audit(
            db,
            "TEACHER_ROSTER_SUBMITTED",
            user=user,
            request=request,
            target_type="teacher_roster",
            target_id=roster.id,
            details={
                "subject": roster.subject,
                "grade": roster.grade_level,
                "section": roster.section,
                "academic_year": roster.academic_year,
                "semester": roster.semester,
            },
        )
        return RedirectResponse(
            url=f"/teacher/roster?roster_id={roster.id}&show_previous=1&msg=Roster+submitted+to+Admin+Main+Roster.",
            status_code=status.HTTP_302_FOUND,
        )
    except Exception as exc:
        db.rollback()
        return RedirectResponse(
            url=f"/teacher/roster?roster_id={roster.id}&show_previous=1&error=Submit+failed:+{str(exc)[:140]}",
            status_code=status.HTTP_302_FOUND,
        )


@router.get("/teacher/roster/export")
def teacher_roster_export(
    roster_id: str,
    fmt: str = "csv",
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.TEACHER])),
):
    roster = db.query(TeacherRoster).filter(
        TeacherRoster.id == roster_id, TeacherRoster.teacher_id == user.id
    ).first()
    if not roster:
        raise HTTPException(status_code=404, detail="Roster not found.")

    sel_keys = safe_json_loads(roster.selected_components_json, [])
    comp_headers = [COMPONENT_LABEL_MAP.get(k, k) for k in sel_keys]
    headers = ["Roll No", "Student Full Name", "ID"] + comp_headers + ["Calculated Sum (/100)", "Status"]

    entries = sorted(roster.student_results, key=lambda e: e.roll_number)
    export_rows: List[List[Any]] = []
    for e in entries:
        c_scores = safe_json_loads(e.component_scores_json, {})
        c_cells = ["" if c_scores.get(k) is None else c_scores.get(k) for k in sel_keys]
        export_rows.append([
            e.roll_number,
            e.student_full_name,
            e.student_code or "",
        ] + c_cells + [
            e.total_sum,
            e.status,
        ])

    sem_label = _normalize_semester(getattr(roster, "semester", None))
    title = f"{roster.subject} Roster - {roster.grade_level} ({roster.section}) | AY {roster.academic_year} ({sem_label})"
    return build_tabular_export_response(fmt, title, headers, export_rows, f"teacher_roster_{roster.subject}_{roster.section}")


def _find_matching_teacher_rosters(
    db: Session,
    grade_level: str,
    section: str,
    academic_year: str,
    semester: str,
) -> List[TeacherRoster]:
    """Return teacher rosters matching grade level, section, academic year, and semester."""
    target_sem = _normalize_semester(semester)
    candidates = (
        db.query(TeacherRoster)
        .filter(
            TeacherRoster.academic_year == academic_year.strip(),
            TeacherRoster.status.in_([RosterStatusEnum.SUBMITTED, RosterStatusEnum.CALCULATED]),
        )
        .order_by(TeacherRoster.submitted_at.desc(), TeacherRoster.updated_at.desc())
        .all()
    )

    matched: List[TeacherRoster] = []
    seen_subjects = set()
    for tr in candidates:
        if not _grade_matches(tr.grade_level, grade_level) or not _section_matches(tr.section, section):
            continue
        if _normalize_semester(getattr(tr, "semester", None)) != target_sem:
            continue
        if tr.subject in seen_subjects:
            continue
        seen_subjects.add(tr.subject)
        matched.append(tr)
    return matched


def _get_available_subjects_for_scope(
    db: Session,
    grade_level: str,
    section: str,
    academic_year: str,
    semester: str,
) -> List[str]:
    rosters = _find_matching_teacher_rosters(db, grade_level, section, academic_year, semester)
    return [tr.subject for tr in rosters if tr.subject]


def _latest_teacher_scores_map(
    db: Session,
    grade_level: str,
    section: str,
    academic_year: str,
    semester: str,
    selected_subjects: List[str],
) -> Dict[str, Dict[str, float]]:
    rosters = _find_matching_teacher_rosters(db, grade_level, section, academic_year, semester)
    score_map: Dict[str, Dict[str, float]] = {}
    for tr in rosters:
        if tr.subject not in selected_subjects:
            continue
        for res in tr.student_results:
            if res.status == "INCOMPLETE" or res.total_sum is None:
                continue
            stu_dict = score_map.setdefault(res.student_id, {})
            if tr.subject not in stu_dict:
                stu_dict[tr.subject] = round(float(res.total_sum), 2)
    return score_map


@router.get("/admin/roster", response_class=HTMLResponse)
def admin_roster_page(
    request: Request,
    roster_id: Optional[str] = None,
    academic_year: Optional[str] = None,
    semester: Optional[str] = None,
    roster_date: Optional[str] = None,
    grade_level: Optional[str] = None,
    section: Optional[str] = None,
    cut_off_point: Optional[str] = None,
    view: Optional[str] = None,
    searched: Optional[str] = None,
    subjects: List[str] = Query([]),
    msg: Optional[str] = None,
    error: Optional[str] = None,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.SUPER_ADMIN, RoleEnum.STANDARD_ADMIN])),
):
    all_admin_rosters = (
        db.query(AdminRoster)
        .order_by(AdminRoster.academic_year.desc(), AdminRoster.updated_at.desc())
        .all()
    )

    active_admin_roster: Optional[AdminRoster] = None
    if roster_id:
        active_admin_roster = db.query(AdminRoster).filter(AdminRoster.id == roster_id).first()

    sel_year = (academic_year or (active_admin_roster.academic_year if active_admin_roster else "2026/2027")).strip() or "2026/2027"
    sel_semester = _normalize_semester(
        semester if semester is not None else (getattr(active_admin_roster, "semester", None) if active_admin_roster else "Semester one")
    )
    sel_roster_date = (
        roster_date.strip()
        if roster_date is not None
        else ((getattr(active_admin_roster, "roster_date", None) or "") if active_admin_roster else "")
    )
    sel_grade = (grade_level or (active_admin_roster.grade_level if active_admin_roster else ADMIN_GRADE_CHOICES[0])).strip()
    sel_section = normalize_section(section) or (active_admin_roster.section if active_admin_roster else "Section 1")

    ok_cutoff, cutoff_val, cutoff_err = parse_strict_cutoff(
        cut_off_point if cut_off_point is not None else (active_admin_roster.cut_off_point if active_admin_roster else 50.0)
    )
    if not ok_cutoff:
        cutoff_val = 50.0
        if not error and cut_off_point is not None:
            error = cutoff_err

    matching_trs = [
        tr for tr in _find_matching_teacher_rosters(db, sel_grade, sel_section, sel_year, sel_semester)
        if getattr(tr, "teacher_id", None) and (
            (hasattr(tr.status, "value") and tr.status.value == "SUBMITTED") or str(tr.status).endswith("SUBMITTED")
        )
    ]
    available_subjects = [tr.subject for tr in matching_trs if tr.subject]
    available_teacher_rosters = [
        {
            "id": tr.id,
            "subject": tr.subject,
            "teacher_name": tr.teacher.full_name if getattr(tr, "teacher", None) else "Teacher",
            "student_count": len(tr.student_results),
            "status": tr.status.value if hasattr(tr.status, "value") else str(tr.status),
        }
        for tr in matching_trs
    ]

    if subjects:
        included_subjects = [s for s in subjects if s in available_subjects] or subjects
    elif active_admin_roster:
        included_subjects = safe_json_loads(active_admin_roster.included_subjects_json, available_subjects)
    else:
        included_subjects = list(available_subjects)

    students = get_roster_students(db, sel_grade, sel_section, None)
    latest_scores = _latest_teacher_scores_map(db, sel_grade, sel_section, sel_year, sel_semester, included_subjects)

    saved_results_map: Dict[str, FinalStudentResult] = {}
    if active_admin_roster:
        for fr in active_admin_roster.student_results:
            saved_results_map[fr.student_id] = fr

    table_rows: List[Dict[str, Any]] = []
    for idx, stu in enumerate(students, start=1):
        saved_fr = saved_results_map.get(stu.id)
        subj_scores: Dict[str, Optional[float]] = {}
        for subj in included_subjects:
            if saved_fr:
                s_json = safe_json_loads(saved_fr.subject_scores_json, {})
                if subj in s_json and s_json[subj] is not None:
                    subj_scores[subj] = float(s_json[subj])
                else:
                    subj_scores[subj] = latest_scores.get(stu.id, {}).get(subj)
            else:
                subj_scores[subj] = latest_scores.get(stu.id, {}).get(subj)

        table_rows.append({
            "roll_number": idx,
            "student_id": stu.id,
            "student_full_name": stu.full_name,
            "student_code": stu.student_id_number or stu.email,
            "subject_scores": subj_scores,
            "total_sum": saved_fr.total_sum if saved_fr else None,
            "average_score": saved_fr.average_score if saved_fr else None,
            "rank_display": saved_fr.rank_display if saved_fr else "—",
            "status": saved_fr.status if saved_fr else "PENDING",
        })

    analytics_data = (
        safe_json_loads(active_admin_roster.analytics_json, None)
        if active_admin_roster and active_admin_roster.analytics_json
        else compute_cohort_analytics(
            [r for r in table_rows if r["status"] in ("PASS", "FAIL", "INCOMPLETE")],
            included_subjects,
            cutoff_val,
        )
    )

    searched_flag = bool(searched and searched.lower() in ("1", "true", "yes"))
    allowed_views = {"home", "new", "created", "report", "previous"}
    if view and view.lower() in allowed_views:
        initial_view = view.lower()
    elif active_admin_roster or msg or error:
        initial_view = "created"
    else:
        initial_view = "home"

    return templates.TemplateResponse(
        request=request,
        name="admin/roster.html",
        context={
            "user": user,
            "grade_choices": ADMIN_GRADE_CHOICES,
            "section_choices": SECTION_CHOICES,
            "semester_choices": VALID_SEMESTERS,
            "active_admin_roster": active_admin_roster,
            "all_admin_rosters": all_admin_rosters,
            "initial_view": initial_view,
            "searched_flag": searched_flag,
            "academic_year": sel_year,
            "semester": sel_semester,
            "roster_date": sel_roster_date,
            "grade_level": sel_grade,
            "section": sel_section,
            "cut_off_point": cutoff_val,
            "submitted_subjects": available_subjects,
            "available_teacher_rosters": available_teacher_rosters,
            "included_subjects": included_subjects,
            "rows": table_rows,
            "analytics": analytics_data,
            "msg": msg,
            "error": error,
        },
    )


@router.post("/admin/roster/generate")
def admin_roster_generate(
    academic_year: str = Form("2026/2027"),
    semester: str = Form("Semester one"),
    roster_date: Optional[str] = Form(""),
    grade_level: str = Form(...),
    section: str = Form(...),
    cut_off_point: str = Form(...),
    subjects: List[str] = Form([]),
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.SUPER_ADMIN, RoleEnum.STANDARD_ADMIN])),
):
    ok_cutoff, cutoff_val, cutoff_err = parse_strict_cutoff(cut_off_point)
    if not ok_cutoff:
        return RedirectResponse(url=f"/admin/roster?view=new&error={cutoff_err}", status_code=status.HTTP_302_FOUND)

    norm_sec = normalize_section(section)
    if not norm_sec:
        return RedirectResponse(url="/admin/roster?view=new&error=Invalid+section.", status_code=status.HTTP_302_FOUND)

    clean_year = academic_year.strip() or "2026/2027"
    clean_sem = _normalize_semester(semester)
    clean_date = (roster_date or "").strip() or None
    clean_grade = grade_level.strip()
    available_subjs = _get_available_subjects_for_scope(db, clean_grade, norm_sec, clean_year, clean_sem)
    chosen_subjs = [s for s in subjects if s in available_subjs]

    if not chosen_subjs:
        return RedirectResponse(
            url=f"/admin/roster?view=new&searched=1&academic_year={clean_year}&semester={clean_sem}&roster_date={clean_date or ''}&grade_level={clean_grade}&section={norm_sec}&cut_off_point={cutoff_val}&error=Please+check+at+least+one+subject+roster+before+clicking+Create.",
            status_code=status.HTTP_302_FOUND,
        )

    try:
        admin_roster = db.query(AdminRoster).filter(
            AdminRoster.academic_year == clean_year,
            AdminRoster.grade_level == clean_grade,
            AdminRoster.section == norm_sec,
        ).first()
        if not admin_roster:
            admin_roster = AdminRoster(
                created_by_admin_id=user.id,
                academic_year=clean_year,
                grade_level=clean_grade,
                section=norm_sec,
                cut_off_point=cutoff_val,
                included_subjects_json=json.dumps(chosen_subjs),
            )
            db.add(admin_roster)
        else:
            admin_roster.created_by_admin_id = user.id
            admin_roster.cut_off_point = cutoff_val
            admin_roster.included_subjects_json = json.dumps(chosen_subjs)
            admin_roster.generated_at = datetime.utcnow()

        if hasattr(admin_roster, "semester"):
            admin_roster.semester = clean_sem
        if hasattr(admin_roster, "roster_date"):
            admin_roster.roster_date = clean_date

        db.flush()

        # Pre-calculate and save student rows from selected teacher subject rosters so Created Main Roster shows them immediately
        students = get_roster_students(db, clean_grade, norm_sec, None)
        latest_scores = _latest_teacher_scores_map(db, clean_grade, norm_sec, clean_year, clean_sem, chosen_subjs)

        calc_rows: List[Dict[str, Any]] = []
        for idx, stu in enumerate(students, start=1):
            subj_vals: Dict[str, Optional[float]] = {}
            missing_any = False
            total_pts = 0.0
            for subj in chosen_subjs:
                sc = latest_scores.get(stu.id, {}).get(subj)
                if sc is None:
                    missing_any = True
                    subj_vals[subj] = None
                else:
                    subj_vals[subj] = round(float(sc), 2)
                    total_pts += float(sc)

            subj_count = len(chosen_subjs)
            if missing_any:
                calc_rows.append({
                    "roll_number": idx,
                    "student_id": stu.id,
                    "student_full_name": stu.full_name,
                    "student_code": stu.student_id_number or stu.email,
                    "subject_scores": subj_vals,
                    "total_sum": round(total_pts, 2),
                    "average_score": 0.0,
                    "status": "INCOMPLETE",
                })
            else:
                avg_pts = round(total_pts / subj_count, 2) if subj_count > 0 else 0.0
                calc_rows.append({
                    "roll_number": idx,
                    "student_id": stu.id,
                    "student_full_name": stu.full_name,
                    "student_code": stu.student_id_number or stu.email,
                    "subject_scores": subj_vals,
                    "total_sum": round(total_pts, 2),
                    "average_score": avg_pts,
                    "status": "PASS" if avg_pts >= cutoff_val else "FAIL",
                })

        ranked_rows = apply_ethiopian_ranking(calc_rows, metric_key="average_score")
        analytics = compute_cohort_analytics(ranked_rows, chosen_subjs, cutoff_val)

        admin_roster.total_students = analytics["total_students"]
        admin_roster.pass_count = analytics["pass_count"]
        admin_roster.fail_count = analytics["fail_count"]
        admin_roster.class_average = analytics["class_average"]
        admin_roster.highest_score = analytics["highest_score"]
        admin_roster.lowest_score = analytics["lowest_score"]
        admin_roster.analytics_json = json.dumps(analytics)
        admin_roster.updated_at = datetime.utcnow()

        now = datetime.utcnow()
        for r in ranked_rows:
            fr = db.query(FinalStudentResult).filter(
                FinalStudentResult.admin_roster_id == admin_roster.id,
                FinalStudentResult.academic_year == clean_year,
                FinalStudentResult.student_id == r["student_id"],
            ).first()
            if fr:
                fr.roll_number = r["roll_number"]
                fr.student_full_name = r["student_full_name"]
                fr.student_code = r["student_code"]
                fr.grade_level = clean_grade
                fr.section = norm_sec
                fr.subject_scores_json = json.dumps(r["subject_scores"])
                fr.total_sum = float(r["total_sum"])
                fr.average_score = float(r["average_score"])
                fr.rank_position = r.get("rank_position")
                fr.rank_display = r.get("rank_display")
                fr.status = r["status"]
                fr.calculated_at = now
            else:
                db.add(FinalStudentResult(
                    admin_roster_id=admin_roster.id,
                    student_id=r["student_id"],
                    academic_year=clean_year,
                    roll_number=r["roll_number"],
                    student_full_name=r["student_full_name"],
                    student_code=r["student_code"],
                    grade_level=clean_grade,
                    section=norm_sec,
                    subject_scores_json=json.dumps(r["subject_scores"]),
                    component_scores_json="{}",
                    total_sum=float(r["total_sum"]),
                    average_score=float(r["average_score"]),
                    rank_position=r.get("rank_position"),
                    rank_display=r.get("rank_display"),
                    status=r["status"],
                    calculated_at=now,
                ))

        db.commit()
        subj_qs = "".join(f"&subjects={s}" for s in chosen_subjs)
        return RedirectResponse(
            url=f"/admin/roster?view=created&roster_id={admin_roster.id}&academic_year={clean_year}&semester={clean_sem}&roster_date={clean_date or ''}&grade_level={clean_grade}&section={norm_sec}&cut_off_point={cutoff_val}{subj_qs}&msg=Main+roster+created+successfully.",
            status_code=status.HTTP_302_FOUND,
        )
    except Exception as exc:
        db.rollback()
        return RedirectResponse(
            url=f"/admin/roster?view=new&error=Create+failed:+{str(exc)[:140]}",
            status_code=status.HTTP_302_FOUND,
        )


@router.post("/admin/roster/calculate")
async def admin_roster_calculate(
    request: Request,
    roster_id: Optional[str] = Form(None),
    academic_year: str = Form("2026/2027"),
    semester: str = Form("Semester one"),
    roster_date: Optional[str] = Form(""),
    grade_level: str = Form(...),
    section: str = Form(...),
    cut_off_point: str = Form(...),
    subjects: List[str] = Form([]),
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.SUPER_ADMIN, RoleEnum.STANDARD_ADMIN])),
):
    ok_cutoff, cutoff_val, cutoff_err = parse_strict_cutoff(cut_off_point)
    if not ok_cutoff:
        return RedirectResponse(url=f"/admin/roster?error={cutoff_err}", status_code=status.HTTP_302_FOUND)

    norm_sec = normalize_section(section) or "Section 1"
    clean_year = academic_year.strip() or "2026/2027"
    clean_sem = _normalize_semester(semester)
    clean_date = (roster_date or "").strip() or None
    clean_grade = grade_level.strip()

    available_subjs = _get_available_subjects_for_scope(db, clean_grade, norm_sec, clean_year, clean_sem)
    chosen_subjs = [s for s in subjects if s in available_subjs] if subjects else available_subjs
    if not chosen_subjs:
        return RedirectResponse(
            url=f"/admin/roster?academic_year={clean_year}&semester={clean_sem}&grade_level={clean_grade}&section={norm_sec}&cut_off_point={cutoff_val}&error=No+submitted+subjects+available+for+this+grade+and+section.",
            status_code=status.HTTP_302_FOUND,
        )

    form_data = await request.form()
    students = get_roster_students(db, clean_grade, norm_sec, None)

    calc_rows: List[Dict[str, Any]] = []
    for idx, stu in enumerate(students, start=1):
        subj_vals: Dict[str, Optional[float]] = {}
        missing_any = False
        total_pts = 0.0

        for s_idx, subj in enumerate(chosen_subjs):
            field_key = f"subj_{stu.id}_{s_idx}"
            raw_val = form_data.get(field_key)
            if raw_val is None or str(raw_val).strip() == "":
                missing_any = True
                subj_vals[subj] = None
            else:
                try:
                    num_v = float(str(raw_val).strip())
                    if num_v < 0 or num_v > 100:
                        return RedirectResponse(
                            url=f"/admin/roster?academic_year={clean_year}&semester={clean_sem}&grade_level={clean_grade}&section={norm_sec}&cut_off_point={cutoff_val}&error=Subject+score+for+{stu.full_name}+must+be+between+0+and+100.",
                            status_code=status.HTTP_302_FOUND,
                        )
                    subj_vals[subj] = round(num_v, 2)
                    total_pts += num_v
                except ValueError:
                    return RedirectResponse(
                        url=f"/admin/roster?academic_year={clean_year}&semester={clean_sem}&grade_level={clean_grade}&section={norm_sec}&cut_off_point={cutoff_val}&error=Invalid+numeric+score+for+{stu.full_name}.",
                        status_code=status.HTTP_302_FOUND,
                    )

        subj_count = len(chosen_subjs)
        if missing_any:
            calc_rows.append({
                "roll_number": idx,
                "student_id": stu.id,
                "student_full_name": stu.full_name,
                "student_code": stu.student_id_number or stu.email,
                "subject_scores": subj_vals,
                "total_sum": round(total_pts, 2),
                "average_score": 0.0,
                "status": "INCOMPLETE",
            })
        else:
            avg_pts = round(total_pts / subj_count, 2) if subj_count > 0 else 0.0
            status_val = "PASS" if avg_pts >= cutoff_val else "FAIL"
            calc_rows.append({
                "roll_number": idx,
                "student_id": stu.id,
                "student_full_name": stu.full_name,
                "student_code": stu.student_id_number or stu.email,
                "subject_scores": subj_vals,
                "total_sum": round(total_pts, 2),
                "average_score": avg_pts,
                "status": status_val,
            })

    ranked_rows = apply_ethiopian_ranking(calc_rows, metric_key="average_score")
    analytics = compute_cohort_analytics(ranked_rows, chosen_subjs, cutoff_val)

    try:
        admin_roster = None
        if roster_id:
            admin_roster = db.query(AdminRoster).filter(AdminRoster.id == roster_id).first()
        if not admin_roster:
            admin_roster = db.query(AdminRoster).filter(
                AdminRoster.academic_year == clean_year,
                AdminRoster.grade_level == clean_grade,
                AdminRoster.section == norm_sec,
            ).first()
        if not admin_roster:
            admin_roster = AdminRoster(
                created_by_admin_id=user.id,
                academic_year=clean_year,
                grade_level=clean_grade,
                section=norm_sec,
            )
            db.add(admin_roster)
            db.flush()

        admin_roster.created_by_admin_id = user.id
        admin_roster.cut_off_point = cutoff_val
        admin_roster.included_subjects_json = json.dumps(chosen_subjs)
        admin_roster.total_students = analytics["total_students"]
        admin_roster.pass_count = analytics["pass_count"]
        admin_roster.fail_count = analytics["fail_count"]
        admin_roster.class_average = analytics["class_average"]
        admin_roster.highest_score = analytics["highest_score"]
        admin_roster.lowest_score = analytics["lowest_score"]
        admin_roster.analytics_json = json.dumps(analytics)
        admin_roster.updated_at = datetime.utcnow()
        if hasattr(admin_roster, "semester"):
            admin_roster.semester = clean_sem
        if hasattr(admin_roster, "roster_date"):
            admin_roster.roster_date = clean_date

        now = datetime.utcnow()
        for r in ranked_rows:
            fr = db.query(FinalStudentResult).filter(
                FinalStudentResult.admin_roster_id == admin_roster.id,
                FinalStudentResult.academic_year == clean_year,
                FinalStudentResult.student_id == r["student_id"],
            ).first()
            if fr:
                fr.roll_number = r["roll_number"]
                fr.student_full_name = r["student_full_name"]
                fr.student_code = r["student_code"]
                fr.grade_level = clean_grade
                fr.section = norm_sec
                fr.subject_scores_json = json.dumps(r["subject_scores"])
                fr.total_sum = float(r["total_sum"])
                fr.average_score = float(r["average_score"])
                fr.rank_position = r.get("rank_position")
                fr.rank_display = r.get("rank_display")
                fr.status = r["status"]
                fr.calculated_at = now
            else:
                db.add(FinalStudentResult(
                    admin_roster_id=admin_roster.id,
                    student_id=r["student_id"],
                    academic_year=clean_year,
                    roll_number=r["roll_number"],
                    student_full_name=r["student_full_name"],
                    student_code=r["student_code"],
                    grade_level=clean_grade,
                    section=norm_sec,
                    subject_scores_json=json.dumps(r["subject_scores"]),
                    component_scores_json="{}",
                    total_sum=float(r["total_sum"]),
                    average_score=float(r["average_score"]),
                    rank_position=r.get("rank_position"),
                    rank_display=r.get("rank_display"),
                    status=r["status"],
                    calculated_at=now,
                ))

        db.commit()
        log_audit(
            db, "ADMIN_ROSTER_CALCULATED", user=user, request=request,
            target_type="admin_roster", target_id=admin_roster.id,
            details={"year": clean_year, "semester": clean_sem, "grade": clean_grade, "section": norm_sec, "cut_off": cutoff_val},
        )
        subj_qs = "".join(f"&subjects={s}" for s in chosen_subjs)
        return RedirectResponse(
            url=f"/admin/roster?view=created&roster_id={admin_roster.id}&academic_year={clean_year}&semester={clean_sem}&roster_date={clean_date or ''}&grade_level={clean_grade}&section={norm_sec}&cut_off_point={cutoff_val}{subj_qs}&msg=Calculated+Sum,+Average,+Rank,+Status+and+Report.",
            status_code=status.HTTP_302_FOUND,
        )
    except Exception as exc:
        db.rollback()
        return RedirectResponse(
            url=f"/admin/roster?error=Calculation+error:+{str(exc)[:140]}",
            status_code=status.HTTP_302_FOUND,
        )


@router.get("/admin/roster/previous", response_class=HTMLResponse)
def admin_previous_rosters_page(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.SUPER_ADMIN, RoleEnum.STANDARD_ADMIN])),
):
    rosters = (
        db.query(AdminRoster)
        .order_by(AdminRoster.grade_level.asc(), AdminRoster.section.asc(), AdminRoster.academic_year.desc())
        .all()
    )

    grouped_map: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for ar in rosters:
        key = (ar.grade_level, ar.section)
        bucket = grouped_map.setdefault(key, {
            "grade_level": ar.grade_level,
            "section": ar.section,
            "years": [],
        })
        bucket["years"].append({
            "roster_id": ar.id,
            "academic_year": ar.academic_year,
            "semester": getattr(ar, "semester", None) or "Semester one",
            "cut_off_point": ar.cut_off_point,
            "total_students": ar.total_students,
            "pass_count": ar.pass_count,
            "fail_count": ar.fail_count,
            "class_average": ar.class_average,
            "updated_at": ar.updated_at,
        })

    grouped_list = list(grouped_map.values())
    return templates.TemplateResponse(
        request=request,
        name="admin/previous_rosters.html",
        context={
            "user": user,
            "grouped_rosters": grouped_list,
        },
    )


@router.get("/admin/roster/export")
def admin_roster_export(
    roster_id: str,
    fmt: str = "xlsx",
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.SUPER_ADMIN, RoleEnum.STANDARD_ADMIN])),
):
    ar = db.query(AdminRoster).filter(AdminRoster.id == roster_id).first()
    if not ar:
        raise HTTPException(status_code=404, detail="Admin roster not found.")

    subjects = safe_json_loads(ar.included_subjects_json, [])
    headers = ["Roll No", "Student Full Name", "ID"] + subjects + ["Sum", "Average", "Rank", "Status"]

    results = sorted(ar.student_results, key=lambda r: r.roll_number)
    rows: List[List[Any]] = []
    for r in results:
        s_map = safe_json_loads(r.subject_scores_json, {})
        s_cells = ["" if s_map.get(s) is None else s_map.get(s) for s in subjects]
        rows.append([
            r.roll_number,
            r.student_full_name,
            r.student_code or "",
        ] + s_cells + [
            r.total_sum,
            r.average_score,
            r.rank_display or "",
            r.status,
        ])

    title = f"Admin Main Roster - {ar.grade_level} ({ar.section}) | AY {ar.academic_year} | Cut-Off: {ar.cut_off_point}"
    return build_tabular_export_response(fmt, title, headers, rows, f"admin_roster_{ar.grade_level}_{ar.section}_{ar.academic_year}")
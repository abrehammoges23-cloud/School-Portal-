import io
import csv
import os
from typing import Optional
from fastapi import APIRouter, Request, Depends, HTTPException, status, Response
from fastapi.responses import HTMLResponse, StreamingResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session
from app.database import get_db
from app.models import (
    User, Course, Exam, ExamSession, RoleEnum,
    SessionStatusEnum, ExamStatusEnum, Question, QuestionOption,
    StudentAnswer, QuestionTypeEnum
)
from app.auth import get_current_user, require_roles
from app.audit import log_audit
from app.routers.teacher import get_teacher_course_filter

router = APIRouter(tags=["reports"])
templates = Jinja2Templates(directory=os.path.join(os.path.dirname(os.path.dirname(__file__)), "templates"))

@router.get("/supervise", response_class=HTMLResponse)
def live_supervision_room(
    request: Request,
    exam_id: Optional[str] = None,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.SUPER_ADMIN, RoleEnum.STANDARD_ADMIN]))
):
    # Determine accessible exams based on Role Privilege
    exams_query = db.query(Exam).join(Course)

    if user.role == RoleEnum.STANDARD_ADMIN:
        exams_query = exams_query.filter(Course.department == user.department)
    # SUPER_ADMIN sees all

    available_exams = exams_query.all()
    available_exam_ids = [e.id for e in available_exams]

    # Query active student sessions
    sessions_query = db.query(ExamSession).filter(ExamSession.exam_id.in_(available_exam_ids))
    if exam_id and exam_id in available_exam_ids:
        sessions_query = sessions_query.filter(ExamSession.exam_id == exam_id)

    sessions = sessions_query.order_by(ExamSession.started_at.desc()).all()

    active_count = sum(1 for s in sessions if s.status == SessionStatusEnum.IN_PROGRESS)
    submitted_count = sum(1 for s in sessions if s.status == SessionStatusEnum.SUBMITTED)
    flagged_count = sum(1 for s in sessions if s.is_flagged or (s.tab_switch_count or 0) >= 3)

    return templates.TemplateResponse(
        request=request,
        name="supervision.html",
        context={
            "user": user,
            "sessions": sessions,
            "available_exams": available_exams,
            "selected_exam_id": exam_id,
            "active_count": active_count,
            "submitted_count": submitted_count,
            "flagged_count": flagged_count
        }
    )

@router.get("/reports", response_class=HTMLResponse)
def general_reports_and_results(
    request: Request,
    exam_id: Optional[str] = None,
    session_id: Optional[str] = None,
    section: Optional[str] = None,
    result_status: Optional[str] = None,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.SUPER_ADMIN, RoleEnum.STANDARD_ADMIN, RoleEnum.TEACHER]))
):
    # Determine scope based on Role Privilege
    exams_query = db.query(Exam).join(Course)

    if user.role == RoleEnum.TEACHER:
        exams_query = exams_query.filter(get_teacher_course_filter(user))
    elif user.role == RoleEnum.STANDARD_ADMIN:
        exams_query = exams_query.filter(Course.department == user.department)
    # SUPER_ADMIN sees all

    available_exams = exams_query.all()
    available_exam_ids = [e.id for e in available_exams]

    # Query student results
    results_query = db.query(ExamSession).filter(ExamSession.exam_id.in_(available_exam_ids))
    if exam_id and exam_id in available_exam_ids:
        results_query = results_query.filter(ExamSession.exam_id == exam_id)
    if session_id:
        results_query = results_query.filter(ExamSession.id == session_id)

    results = results_query.order_by(ExamSession.submitted_at.desc(), ExamSession.started_at.desc()).all()

    # Teachers only see students belonging to their assigned sections (if sections are assigned)
    if user.role == RoleEnum.TEACHER and user.section:
        teacher_sections = {s.strip().lower() for s in user.section.split(",") if s.strip()}
        if teacher_sections:
            results = [r for r in results if r.student and r.student.section and r.student.section.strip().lower() in teacher_sections]

    if section and section.strip():
        results = [r for r in results if r.student and r.student.section == section.strip()]

    if result_status == "passed":
        results = [r for r in results if r.is_passed is True]
    elif result_status == "failed":
        results = [r for r in results if r.is_passed is False]

    # Calculate General Analytics
    total_students_took = len(results)
    graded_sessions = [r for r in results if r.total_score is not None]
    total_graded = len(graded_sessions)

    if total_graded > 0:
        pass_count = sum(1 for r in graded_sessions if r.is_passed)
        fail_count = total_graded - pass_count
        pass_rate = round((pass_count / total_graded) * 100, 1)
        fail_rate = round((fail_count / total_graded) * 100, 1)
        highest_score = round(max(r.total_score for r in graded_sessions), 1)
        lowest_score = round(min(r.total_score for r in graded_sessions), 1)
        avg_score = round(sum(r.total_score for r in graded_sessions) / total_graded, 1)
    else:
        pass_count = 0
        fail_count = 0
        pass_rate = 0.0
        fail_rate = 0.0
        highest_score = 0.0
        lowest_score = 0.0
        avg_score = 0.0

    # Line chart score progression data
    sorted_by_submission = sorted(graded_sessions, key=lambda s: s.submitted_at or s.started_at)
    line_labels = [s.student.full_name for s in sorted_by_submission]
    line_scores = [s.total_score for s in sorted_by_submission]

    analytics = {
        "total_students_took": total_students_took,
        "total_graded": total_graded,
        "pass_count": pass_count,
        "pass_rate": pass_rate,
        "fail_count": fail_count,
        "fail_rate": fail_rate,
        "highest_score": highest_score,
        "lowest_score": lowest_score,
        "avg_score": avg_score,
        "line_labels": line_labels,
        "line_scores": line_scores
    }

    return templates.TemplateResponse(
        request=request,
        name="reports.html",
        context={
            "user": user,
            "available_exams": available_exams,
            "selected_exam_id": exam_id,
            "selected_section": section or "",
            "selected_result_status": result_status or "",
            "results": results,
            "analytics": analytics
        }
    )

# --- Optional real-format libraries (graceful fallback if missing) ---
try:
    import openpyxl  # type: ignore
    from openpyxl.styles import Font  # type: ignore
    _HAS_OPENPYXL = True
except Exception:
    _HAS_OPENPYXL = False

try:
    import docx  # type: ignore
    from docx.shared import Pt  # type: ignore
    _HAS_DOCX = True
except Exception:
    _HAS_DOCX = False

try:
    from reportlab.lib.pagesizes import letter  # type: ignore
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle  # type: ignore
    from reportlab.lib import colors  # type: ignore
    from reportlab.lib.units import inch  # type: ignore
    _HAS_REPORTLAB = True
except Exception:
    _HAS_REPORTLAB = False


def _build_export_rows(results):
    """Build (headers, rows) from ExamSession results. Never leaks passwords/tokens."""
    headers = [
        "Student Name", "Roll ID", "Grade Level", "Email", "Department",
        "Course Code", "Course Title", "Exam Title",
        "Score", "Percentage", "Status", "Evaluation", "Submitted At"
    ]
    rows = []
    for r in results:
        total_possible = sum(q.points for q in r.exam.questions) if r.exam and r.exam.questions else 0
        earned = sum(a.points_awarded for a in r.answers if a.points_awarded is not None) if r.answers else 0
        score_str = (
            f"{round(earned, 1)} / {round(total_possible, 1)}"
            if (r.total_score is not None and total_possible > 0)
            else (str(r.total_score) if r.total_score is not None else "N/A")
        )
        rows.append([
            r.student.full_name,
            r.student.student_id_number or "N/A",
            r.student.grade_level or "N/A",
            r.student.email,
            r.exam.course.department,
            r.exam.course.code,
            r.exam.course.title,
            r.exam.title,
            score_str,
            f"{r.total_score}%" if r.total_score is not None else "N/A",
            r.status.value,
            "PASS" if r.is_passed else ("FAIL" if r.is_passed is False else "PENDING"),
            r.submitted_at.strftime("%Y-%m-%d %H:%M:%S") if r.submitted_at else "IN_PROGRESS",
        ])
    return headers, rows


def _csv_response(headers, rows, filename):
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(headers)
    for row in rows:
        writer.writerow(row)
    output.seek(0)
    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


def _html_table(headers, rows, title):
    html = f"<!DOCTYPE html><html><head><meta charset=\"utf-8\"><title>{title}</title>"
    html += "<style>body{font-family:sans-serif;font-size:12px;}table{border-collapse:collapse;width:100%;}"
    html += "th,td{border:1px solid #999;padding:4px;text-align:left;}"
    html += "th{background:#1e40af;color:#fff;}</style></head><body>"
    html += f"<h2>{title}</h2><table><thead><tr>"
    for h in headers:
        html += f"<th>{h}</th>"
    html += "</tr></thead><tbody>"
    for row in rows:
        html += "<tr>"
        for val in row:
            html += f"<td>{val}</td>"
        html += "</tr>"
    html += "</tbody></table></body></html>"
    return html


def _xlsx_response(headers, rows, filename):
    if _HAS_OPENPYXL:
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Results"
        header_font = Font(bold=True)
        for c, h in enumerate(headers, start=1):
            cell = ws.cell(row=1, column=c, value=h)
            cell.font = header_font
        for ri, row in enumerate(rows, start=2):
            for ci, val in enumerate(row, start=1):
                ws.cell(row=ri, column=ci, value=val)
        buf = io.BytesIO()
        wb.save(buf)
        buf.seek(0)
        return StreamingResponse(
            iter([buf.getvalue()]),
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f"attachment; filename={filename}"},
        )
    # Fallback: Excel-compatible HTML (.xls)
    html = _html_table(headers, rows, "Exam Results")
    return StreamingResponse(
        iter([html.encode("utf-8")]),
        media_type="application/vnd.ms-excel",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


def _docx_response(headers, rows, filename):
    if _HAS_DOCX:
        document = docx.Document()
        document.add_heading("Exam Results", level=1)
        table = document.add_table(rows=1, cols=len(headers))
        table.style = "Light Grid Accent 1"
        hdr_cells = table.rows[0].cells
        for i, h in enumerate(headers):
            hdr_cells[i].text = h
            for p in hdr_cells[i].paragraphs:
                for run in p.runs:
                    run.font.bold = True
        for row in rows:
            cells = table.add_row().cells
            for i, val in enumerate(row):
                cells[i].text = str(val)
        buf = io.BytesIO()
        document.save(buf)
        buf.seek(0)
        return StreamingResponse(
            iter([buf.getvalue()]),
            media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            headers={"Content-Disposition": f"attachment; filename={filename}"},
        )
    # Fallback: plain text
    lines = ["\t".join(headers)]
    for row in rows:
        lines.append("\t".join(str(v) for v in row))
    content = "\n".join(lines).encode("utf-8")
    return StreamingResponse(
        iter([content]),
        media_type="application/ms-word",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


def _pdf_response(headers, rows, filename):
    if _HAS_REPORTLAB:
        buf = io.BytesIO()
        doc = SimpleDocTemplate(buf, pagesize=letter)
        data = [headers] + rows
        table = Table(data, repeatRows=1)
        table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1e40af")),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
            ("FONTSIZE", (0, 0), (-1, -1), 7),
            ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
            ("ALIGN", (0, 0), (-1, -1), "CENTER"),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f1f5f9")]),
        ]))
        doc.build([table])
        buf.seek(0)
        return StreamingResponse(
            iter([buf.getvalue()]),
            media_type="application/pdf",
            headers={"Content-Disposition": f"attachment; filename={filename}"},
        )
    # Fallback: plain text
    lines = [" | ".join(headers), "-" * 60]
    for row in rows:
        lines.append(" | ".join(str(v) for v in row))
    content = ("PDF export (reportlab not installed — plain text fallback):\n\n" + "\n".join(lines)).encode("utf-8")
    return StreamingResponse(
        iter([content]),
        media_type="application/pdf",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


def _resolve_format(format_value: str) -> str:
    f = (format_value or "csv").strip().lower()
    if f in ("xlsx", "excel"):
        return "xlsx"
    if f in ("docx", "word"):
        return "docx"
    if f in ("pdf",):
        return "pdf"
    if f in ("csv",):
        return "csv"
    return "csv"


@router.get("/reports/export")
def export_results(
    request: Request,
    format: Optional[str] = None,
    exam_id: Optional[str] = None,
    session_id: Optional[str] = None,
    section: Optional[str] = None,
    result_status: Optional[str] = None,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.SUPER_ADMIN, RoleEnum.STANDARD_ADMIN, RoleEnum.TEACHER])),
):
    # Scope exams by role
    exams_query = db.query(Exam).join(Course)
    if user.role == RoleEnum.TEACHER:
        exams_query = exams_query.filter(get_teacher_course_filter(user))
    elif user.role == RoleEnum.STANDARD_ADMIN:
        exams_query = exams_query.filter(Course.department == user.department)

    available_exam_ids = [e.id for e in exams_query.all()]

    results_query = db.query(ExamSession).filter(ExamSession.exam_id.in_(available_exam_ids))
    if exam_id and exam_id in available_exam_ids:
        results_query = results_query.filter(ExamSession.exam_id == exam_id)
    if session_id:
        results_query = results_query.filter(ExamSession.id == session_id)

    results = results_query.order_by(ExamSession.submitted_at.desc(), ExamSession.started_at.desc()).all()

    # Teacher section filtering
    if user.role == RoleEnum.TEACHER and user.section:
        teacher_sections = {s.strip().lower() for s in user.section.split(",") if s.strip()}
        if teacher_sections:
            results = [r for r in results if r.student and r.student.section and r.student.section.strip().lower() in teacher_sections]

    if section and section.strip():
        results = [r for r in results if r.student and r.student.section == section.strip()]

    if result_status == "passed":
        results = [r for r in results if r.is_passed is True]
    elif result_status == "failed":
        results = [r for r in results if r.is_passed is False]

    fmt = _resolve_format(format)
    headers, rows = _build_export_rows(results)

    query_bits = []
    if exam_id:
        query_bits.append(f"exam_id={exam_id}")
    if session_id:
        query_bits.append(f"session_id={session_id}")
    if section:
        query_bits.append(f"section={section}")
    if result_status:
        query_bits.append(f"result_status={result_status}")
    qs = ("?" + "&".join(query_bits)) if query_bits else ""

    filename = f"student_exam_results.{fmt}"

    log_audit(
        db, "REPORT_EXPORTED", user=user, request=request, target_type="report_export", target_id=None,
        details={"format": fmt, "rows": len(rows), "query": qs},
        fallback_identifier=getattr(user, "email", None) or str(getattr(user, "id", "")),
    )

    if fmt == "csv":
        return _csv_response(headers, rows, filename)
    if fmt == "xlsx":
        return _xlsx_response(headers, rows, filename)
    if fmt == "docx":
        return _docx_response(headers, rows, filename)
    return _pdf_response(headers, rows, filename)


@router.get("/analytics", response_class=HTMLResponse)
def advanced_analytics_dashboard(
    request: Request,
    exam_id: Optional[str] = None,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles([RoleEnum.SUPER_ADMIN, RoleEnum.STANDARD_ADMIN, RoleEnum.TEACHER]))
):
    # Scope based on Role
    exams_query = db.query(Exam).join(Course)
    if user.role == RoleEnum.TEACHER:
        exams_query = exams_query.filter(get_teacher_course_filter(user))
    elif user.role == RoleEnum.STANDARD_ADMIN:
        exams_query = exams_query.filter(Course.department == user.department)

    available_exams = exams_query.all()
    available_exam_ids = [e.id for e in available_exams]

    # Filter sessions
    sessions_query = db.query(ExamSession).filter(ExamSession.exam_id.in_(available_exam_ids))
    if exam_id and exam_id in available_exam_ids:
        sessions_query = sessions_query.filter(ExamSession.exam_id == exam_id)
        current_exam = db.query(Exam).filter(Exam.id == exam_id).first()
    else:
        current_exam = None

    all_sessions = sessions_query.all()
    evaluated_sessions = [s for s in all_sessions if s.total_score is not None]

    # 1. Score Distribution Histogram (5 bins: 0-20, 21-40, 41-60, 61-80, 81-100)
    score_bins = {
        "0-20%": 0,
        "21-40%": 0,
        "41-60%": 0,
        "61-80%": 0,
        "81-100%": 0
    }
    for s in evaluated_sessions:
        sc = s.total_score
        if sc > 80:
            score_bins["81-100%"] += 1
        elif sc > 60:
            score_bins["61-80%"] += 1
        elif sc > 40:
            score_bins["41-60%"] += 1
        elif sc > 20:
            score_bins["21-40%"] += 1
        else:
            score_bins["0-20%"] += 1

    # 2. Overall Institutional Metrics
    total_candidates = len(evaluated_sessions)
    if total_candidates > 0:
        pass_count = sum(1 for s in evaluated_sessions if s.is_passed)
        overall_pass_rate = round((pass_count / total_candidates) * 100, 1)
        avg_score = round(sum(s.total_score for s in evaluated_sessions) / total_candidates, 1)
        highest_score = round(max(s.total_score for s in evaluated_sessions), 1)
        lowest_score = round(min(s.total_score for s in evaluated_sessions), 1)
    else:
        overall_pass_rate = 0.0
        avg_score = 0.0
        highest_score = 0.0
        lowest_score = 0.0

    # 3. Item Discrimination & Question Difficulty Analysis
    if exam_id and exam_id in available_exam_ids:
        target_questions = db.query(Question).filter(Question.exam_id == exam_id).all()
    else:
        target_questions = db.query(Question).filter(Question.exam_id.in_(available_exam_ids)).all()

    question_stats = []
    session_ids = [s.id for s in evaluated_sessions]
    for q in target_questions:
        answers = db.query(StudentAnswer).filter(
            StudentAnswer.question_id == q.id,
            StudentAnswer.session_id.in_(session_ids)
        ).all()
        total_attempts = len(answers)
        if total_attempts > 0:
            if q.type in [QuestionTypeEnum.MULTIPLE_CHOICE, QuestionTypeEnum.TRUE_FALSE]:
                correct_opt = db.query(QuestionOption).filter(QuestionOption.question_id == q.id, QuestionOption.is_correct == True).first()
                correct_count = sum(1 for a in answers if a.selected_option_id and correct_opt and a.selected_option_id == correct_opt.id)
            else:
                correct_count = sum(1 for a in answers if a.points_awarded and a.points_awarded >= (q.points * 0.5))
            
            incorrect_count = total_attempts - correct_count
            error_rate = round((incorrect_count / total_attempts) * 100, 1)
            mastery_rate = round((correct_count / total_attempts) * 100, 1)
        else:
            total_attempts = 0
            correct_count = 0
            incorrect_count = 0
            error_rate = 0.0
            mastery_rate = 100.0

        if error_rate >= 50:
            difficulty_label = "Challenging"
            difficulty_badge = "bg-red-100 text-red-800 border-red-300"
        elif error_rate >= 25:
            difficulty_label = "Moderate"
            difficulty_badge = "bg-amber-100 text-amber-800 border-amber-300"
        else:
            difficulty_label = "High Mastery"
            difficulty_badge = "bg-emerald-100 text-emerald-800 border-emerald-300"

        question_stats.append({
            "id": q.id,
            "prompt": q.prompt,
            "type": q.type.value,
            "exam_title": q.exam.title,
            "attempts": total_attempts,
            "correct": correct_count,
            "incorrect": incorrect_count,
            "error_rate": error_rate,
            "mastery_rate": mastery_rate,
            "difficulty_label": difficulty_label,
            "difficulty_badge": difficulty_badge
        })

    # Sort questions by highest error rate first
    question_stats.sort(key=lambda x: x["error_rate"], reverse=True)

    # 4. Department Academic Comparison
    departments_summary = {}
    for s in evaluated_sessions:
        dept = s.exam.course.department or "General"
        if dept not in departments_summary:
            departments_summary[dept] = {"total": 0, "passed": 0, "scores": []}
        departments_summary[dept]["total"] += 1
        if s.is_passed:
            departments_summary[dept]["passed"] += 1
        departments_summary[dept]["scores"].append(s.total_score)

    dept_stats = []
    for dept_name, ddata in departments_summary.items():
        cnt = ddata["total"]
        pr = round((ddata["passed"] / cnt) * 100, 1) if cnt > 0 else 0
        avg = round(sum(ddata["scores"]) / cnt, 1) if cnt > 0 else 0
        dept_stats.append({
            "department": dept_name,
            "total_students": cnt,
            "pass_rate": pr,
            "avg_score": avg
        })

    # 5. Top Achievers & At-Risk Intervention
    sorted_by_score = sorted(evaluated_sessions, key=lambda s: s.total_score, reverse=True)
    top_achievers = sorted_by_score[:5]
    at_risk_students = [s for s in evaluated_sessions if (s.total_score < 50.0 or s.is_flagged or (s.tab_switch_count or 0) >= 3)]

    # 6. Proctoring Integrity Breakdown
    integrity_clean = sum(1 for s in all_sessions if not s.is_flagged and (s.tab_switch_count or 0) == 0 and (s.fullscreen_exit_count or 0) == 0)
    integrity_warnings = sum(1 for s in all_sessions if not s.is_flagged and ((s.tab_switch_count or 0) > 0 or (s.fullscreen_exit_count or 0) > 0))
    integrity_flagged = sum(1 for s in all_sessions if s.is_flagged or (s.tab_switch_count or 0) >= 3)

    return templates.TemplateResponse(
        request=request,
        name="analytics.html",
        context={
            "user": user,
            "available_exams": available_exams,
            "selected_exam_id": exam_id,
            "current_exam": current_exam,
            "total_candidates": total_candidates,
            "overall_pass_rate": overall_pass_rate,
            "avg_score": avg_score,
            "highest_score": highest_score,
            "lowest_score": lowest_score,
            "score_bins": score_bins,
            "question_stats": question_stats[:8],
            "dept_stats": dept_stats,
            "top_achievers": top_achievers,
            "at_risk_students": at_risk_students,
            "integrity_breakdown": {
                "clean": integrity_clean,
                "warnings": integrity_warnings,
                "flagged": integrity_flagged
            }
        }
    )


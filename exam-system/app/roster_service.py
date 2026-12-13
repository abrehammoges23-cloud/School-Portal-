import csv
import io
import json
from typing import Any, Dict, List, Optional, Tuple
from fastapi.responses import Response, StreamingResponse
from sqlalchemy.orm import Session
from app.models import (
    Course, Enrollment, ROSTER_ASSESSMENT_COMPONENTS, RoleEnum, User
)

SECTION_CHOICES = [f"Section {i}" for i in range(1, 11)]
ADMIN_GRADE_CHOICES = [
    "Grade 6",
    "Grade 7",
    "Grade 8",
    "Grade 9",
    "Grade 10",
    "Grade 11 Natural Science",
    "Grade 11 Social Science",
    "Grade 12 Natural Science",
    "Grade 12 Social Science",
]
COMPONENT_LABEL_MAP = dict(ROSTER_ASSESSMENT_COMPONENTS)


def parse_strict_cutoff(raw_value: Any) -> Tuple[bool, float, str]:
    """Validate that cut-off point is strictly a number between 0 and 100 inclusive."""
    if raw_value is None:
        return False, 0.0, "Cut-off point is required and must be a number between 0 and 100."
    text = str(raw_value).strip()
    if not text:
        return False, 0.0, "Cut-off point cannot be blank."
    try:
        val = float(text)
    except (ValueError, TypeError):
        return False, 0.0, "Cut-off point must be strictly numeric (e.g., 50 or 75)."
    if val != val or val in (float("inf"), float("-inf")):
        return False, 0.0, "Cut-off point must be a finite number between 0 and 100."
    if val < 0.0 or val > 100.0:
        return False, 0.0, "Cut-off point must be between 0 and 100."
    return True, round(val, 2), ""


def normalize_section(raw_section: Optional[str]) -> Optional[str]:
    if not raw_section:
        return None
    cleaned = str(raw_section).strip().lower().replace("section", "").strip()
    if cleaned.isdigit():
        num = int(cleaned)
        if 1 <= num <= 10:
            return f"Section {num}"
    title_val = str(raw_section).strip().title()
    return title_val if title_val in SECTION_CHOICES else None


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


def get_roster_students(
    db: Session,
    grade_level: str,
    section: str,
    subject: Optional[str] = None,
) -> List[User]:
    """Return active students registered in the given grade level, section, and (if given) subject."""
    all_students = (
        db.query(User)
        .filter(User.role == RoleEnum.STUDENT, User.is_active == True)
        .order_by(User.full_name.asc(), User.student_id_number.asc())
        .all()
    )

    matched_courses: List[Course] = []
    if subject:
        all_courses = db.query(Course).all()
        subj_l = subject.strip().lower()
        for c in all_courses:
            if _grade_matches(c.grade_level, grade_level) and (
                subj_l == (c.title or "").strip().lower() or subj_l in (c.title or "").strip().lower()
            ):
                matched_courses.append(c)

    enrolled_student_ids = set()
    if matched_courses:
        course_ids = [c.id for c in matched_courses]
        enrollments = db.query(Enrollment).filter(Enrollment.course_id.in_(course_ids)).all()
        enrolled_student_ids = {e.student_id for e in enrollments}

    result: List[User] = []
    for stu in all_students:
        if not _grade_matches(stu.grade_level, grade_level):
            continue
        if not _section_matches(stu.section, section):
            continue
        if subject and enrolled_student_ids:
            if stu.id not in enrolled_student_ids:
                continue
        result.append(stu)

    result.sort(key=lambda u: ((u.student_id_number or "").lower(), (u.full_name or "").lower()))
    return result


def apply_ethiopian_ranking(rows: List[Dict[str, Any]], metric_key: str = "average_score") -> List[Dict[str, Any]]:
    """
    Ethiopian traditional school ranking:
    - Sorts descending by metric (default: average_score)
    - Standard competition tie-breaking: tied scores get the same rank, next rank skips (1/N, 2/N, 2/N, 4/N)
    - Rows marked INCOMPLETE do not receive a ranked position
    """
    eligible = [r for r in rows if r.get("status") != "INCOMPLETE"]
    ineligible = [r for r in rows if r.get("status") == "INCOMPLETE"]
    total_n = len(eligible)

    eligible.sort(key=lambda x: (-float(x.get(metric_key, 0.0)), (x.get("student_full_name") or "").lower()))

    prev_val: Optional[float] = None
    current_rank = 0
    for idx, item in enumerate(eligible):
        score_val = round(float(item.get(metric_key, 0.0)), 4)
        if prev_val is None or score_val < prev_val:
            current_rank = idx + 1
            prev_val = score_val
        item["rank_position"] = current_rank
        item["rank_display"] = f"{current_rank}/{total_n}" if total_n > 0 else "—"

    for item in ineligible:
        item["rank_position"] = None
        item["rank_display"] = "N/A"

    return eligible + ineligible


def compute_cohort_analytics(
    student_rows: List[Dict[str, Any]],
    subjects: List[str],
    cut_off_point: float,
) -> Dict[str, Any]:
    """Compute cohort pass/fail counts, averages, extremes, grade distribution, and subject pass rates."""
    total_students = len(student_rows)
    pass_count = sum(1 for r in student_rows if r.get("status") == "PASS")
    fail_count = sum(1 for r in student_rows if r.get("status") == "FAIL")
    incomplete_count = sum(1 for r in student_rows if r.get("status") == "INCOMPLETE")

    ranked_or_valid = [r for r in student_rows if r.get("status") != "INCOMPLETE"]
    averages = [float(r.get("average_score", 0.0)) for r in ranked_or_valid]

    class_avg = round(sum(averages) / len(averages), 2) if averages else 0.0
    highest_score = round(max(averages), 2) if averages else 0.0
    lowest_score = round(min(averages), 2) if averages else 0.0

    brackets = [
        ("90 - 100 (A)", 0),
        ("80 - 89 (B)", 0),
        ("75 - 79 (B-)", 0),
        ("60 - 74 (C)", 0),
        ("50 - 59 (D)", 0),
        ("Below 50 (F)", 0),
    ]
    b_counts = [0] * len(brackets)
    for avg in averages:
        if avg >= 90:
            b_counts[0] += 1
        elif avg >= 80:
            b_counts[1] += 1
        elif avg >= 75:
            b_counts[2] += 1
        elif avg >= 60:
            b_counts[3] += 1
        elif avg >= 50:
            b_counts[4] += 1
        else:
            b_counts[5] += 1

    grade_distribution = [
        {"label": brackets[i][0], "count": b_counts[i]}
        for i in range(len(brackets))
    ]

    subject_stats: List[Dict[str, Any]] = []
    for subj in subjects:
        vals: List[float] = []
        subj_pass = 0
        for r in student_rows:
            s_scores = r.get("subject_scores") or {}
            if subj in s_scores and s_scores[subj] is not None:
                sc = float(s_scores[subj])
                vals.append(sc)
                if sc >= cut_off_point:
                    subj_pass += 1
        if vals:
            s_avg = round(sum(vals) / len(vals), 2)
            s_high = round(max(vals), 2)
            s_low = round(min(vals), 2)
            s_pass_rate = round((subj_pass / len(vals)) * 100.0, 1)
        else:
            s_avg = 0.0
            s_high = 0.0
            s_low = 0.0
            s_pass_rate = 0.0
        subject_stats.append({
            "subject": subj,
            "average": s_avg,
            "highest": s_high,
            "lowest": s_low,
            "pass_rate": s_pass_rate,
            "graded_count": len(vals),
        })

    return {
        "total_students": total_students,
        "pass_count": pass_count,
        "fail_count": fail_count,
        "incomplete_count": incomplete_count,
        "class_average": class_avg,
        "highest_score": highest_score,
        "lowest_score": lowest_score,
        "grade_distribution": grade_distribution,
        "subject_stats": subject_stats,
    }


def safe_json_loads(raw: Optional[str], default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except Exception:
        return default


def build_tabular_export_response(
    fmt: str,
    title: str,
    headers: List[str],
    rows: List[List[Any]],
    filename_base: str,
) -> Response:
    """Export tabular roster data to CSV, Excel (.xlsx), Word (.docx), or PDF (.pdf)."""
    clean_fmt = (fmt or "csv").strip().lower()
    safe_base = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in filename_base) or "roster"

    if clean_fmt == "csv":
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(headers)
        for r in rows:
            writer.writerow(["" if v is None else v for v in r])
        return Response(
            content=buf.getvalue().encode("utf-8-sig"),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{safe_base}.csv"'},
        )

    if clean_fmt in ("xlsx", "excel"):
        try:
            import openpyxl
            from openpyxl.styles import Font, PatternFill, Alignment

            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = "Roster"
            ws.append([title])
            ws["A1"].font = Font(bold=True, size=14, color="1B365D")
            ws.append([])
            ws.append(headers)

            header_fill = PatternFill(start_color="1B365D", end_color="1B365D", fill_type="solid")
            header_font = Font(bold=True, color="FFFFFF")
            for col_idx in range(1, len(headers) + 1):
                cell = ws.cell(row=3, column=col_idx)
                cell.fill = header_fill
                cell.font = header_font
                cell.alignment = Alignment(horizontal="center")

            for r in rows:
                ws.append(["" if v is None else v for v in r])

            out = io.BytesIO()
            wb.save(out)
            out.seek(0)
            return StreamingResponse(
                out,
                media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                headers={"Content-Disposition": f'attachment; filename="{safe_base}.xlsx"'},
            )
        except ImportError:
            return build_tabular_export_response("csv", title, headers, rows, filename_base)

    if clean_fmt in ("docx", "word"):
        try:
            from docx import Document

            doc = Document()
            doc.add_heading(title, level=1)
            table = doc.add_table(rows=1 + len(rows), cols=len(headers))
            table.style = "Table Grid"
            for c_idx, h in enumerate(headers):
                table.cell(0, c_idx).text = str(h)
            for r_idx, r in enumerate(rows, start=1):
                for c_idx, val in enumerate(r):
                    table.cell(r_idx, c_idx).text = "" if val is None else str(val)
            out = io.BytesIO()
            doc.save(out)
            out.seek(0)
            return StreamingResponse(
                out,
                media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                headers={"Content-Disposition": f'attachment; filename="{safe_base}.docx"'},
            )
        except ImportError:
            return build_tabular_export_response("csv", title, headers, rows, filename_base)

    if clean_fmt == "pdf":
        try:
            from reportlab.lib import colors
            from reportlab.lib.pagesizes import landscape, letter
            from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
            from reportlab.lib.styles import getSampleStyleSheet

            out = io.BytesIO()
            pdf_doc = SimpleDocTemplate(out, pagesize=landscape(letter))
            styles = getSampleStyleSheet()
            story = [
                Paragraph(title, styles["Title"]),
                Spacer(1, 10),
            ]
            table_data = [headers] + [["" if v is None else str(v) for v in r] for r in rows]
            tbl = Table(table_data, repeatRows=1)
            tbl.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1B365D")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, -1), 8),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F8FAFC")]),
            ]))
            story.append(tbl)
            pdf_doc.build(story)
            out.seek(0)
            return StreamingResponse(
                out,
                media_type="application/pdf",
                headers={"Content-Disposition": f'attachment; filename="{safe_base}.pdf"'},
            )
        except ImportError:
            return build_tabular_export_response("csv", title, headers, rows, filename_base)

    return build_tabular_export_response("csv", title, headers, rows, filename_base)
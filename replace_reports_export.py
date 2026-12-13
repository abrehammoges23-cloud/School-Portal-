#!/usr/bin/env python3
import io

path = r'c:/Users/My/.gemini/antigravity/scratch/exam-system/app/routers/reports.py'

with open(path, 'r', encoding='utf-8') as f:
    lines = f.readlines()

# Find the start and end of the export-csv function
start = None
end = None
for i, line in enumerate(lines):
    if '@router.get("/reports/export-csv")' in line:
        start = i
    if start is not None and line.strip() == '' and i > start + 5:
        # blank line after function
        end = i
        break
    if start is not None and i > start and lines[i].startswith('@router.get'):
        end = i
        break

if start is None:
    print('Could not find export-csv route')
    exit(1)

if end is None:
    end = start + 55  # fallback

print(f'Found export-csv function at lines {start+1} to {end}')

# Extract the old function content
old_lines = lines[start:end]

# Build the new function
new_lines = [
    '@router.get("/reports/export")\n',
    'def export_results(\n',
    '    request: Request,\n',
    '    format: Optional[str] = None,\n',
    '    exam_id: Optional[str] = None,\n',
    '    session_id: Optional[str] = None,\n',
    '    section: Optional[str] = None,\n',
    '    result_status: Optional[str] = None,\n',
    '    db: Session = Depends(get_db),\n',
    '    user: User = Depends(require_roles([RoleEnum.SUPER_ADMIN, RoleEnum.STANDARD_ADMIN, RoleEnum.TEACHER])),\n',
    '):\n',
    '    # Scope exams by role\n',
    '    exams_query = db.query(Exam).join(Course)\n',
    '    if user.role == RoleEnum.TEACHER:\n',
    '        exams_query = exams_query.filter(get_teacher_course_filter(user))\n',
    '    elif user.role == RoleEnum.STANDARD_ADMIN:\n',
    '        exams_query = exams_query.filter(Course.department == user.department)\n',
    '\n',
    '    available_exam_ids = [e.id for e in exams_query.all()]\n',
    '\n',
    '    results_query = db.query(ExamSession).filter(ExamSession.exam_id.in_(available_exam_ids))\n',
    '    if exam_id and exam_id in available_exam_ids:\n',
    '        results_query = results_query.filter(ExamSession.exam_id == exam_id)\n',
    '    if session_id:\n',
    '        results_query = results_query.filter(ExamSession.id == session_id)\n',
    '\n',
    '    results = results_query.order_by(ExamSession.submitted_at.desc(), ExamSession.started_at.desc()).all()\n',
    '\n',
    '    # Teacher section filtering\n',
    '    if user.role == RoleEnum.TEACHER and user.section:\n',
    '        teacher_sections = {s.strip().lower() for s in user.section.split(",") if s.strip()}\n',
    '        if teacher_sections:\n',
    '            results = [r for r in results if r.student and r.student.section and r.student.section.strip().lower() in teacher_sections]\n',
    '\n',
    '    if section and section.strip():\n',
    '        results = [r for r in results if r.student and r.student.section == section.strip()]\n',
    '\n',
    '    if result_status == "passed":\n',
    '        results = [r for r in results if r.is_passed is True]\n',
    '    elif result_status == "failed":\n',
    '        results = [r for r in results if r.is_passed is False]\n',
    '\n',
    '    fmt = _resolve_format(format)\n',
    '    headers, rows = _build_export_rows(results)\n',
    '\n',
    '    query_bits = []\n',
    '    if exam_id:\n',
    '        query_bits.append(f"exam_id={exam_id}")\n',
    '    if session_id:\n',
    '        query_bits.append(f"session_id={session_id}")\n',
    '    if section:\n',
    '        query_bits.append(f"section={section}")\n',
    '    if result_status:\n',
    '        query_bits.append(f"result_status={result_status}")\n',
    '    qs = ("?" + "&".join(query_bits)) if query_bits else ""\n',
    '\n',
    '    filename = f"student_exam_results.{fmt}"\n',
    '\n',
    '    log_audit(\n',
    '        db, "REPORT_EXPORTED", user=user, request=request, target_type="report_export", target_id=None,\n',
    '        details={"format": fmt, "rows": len(rows), "query": qs},\n',
    '        fallback_identifier=getattr(user, "email", None) or str(getattr(user, "id", "")),\n',
    '    )\n',
    '\n',
    '    if fmt == "csv":\n',
    '        return _csv_response(headers, rows, filename)\n',
    '    if fmt == "xlsx":\n',
    '        return _xlsx_response(headers, rows, filename)\n',
    '    if fmt == "docx":\n',
    '        return _docx_response(headers, rows, filename)\n',
    '    return _pdf_response(headers, rows, filename)\n',
]

# Replace lines
new_lines_list = lines[:start] + new_lines + lines[end:]

with open(path, 'w', encoding='utf-8') as f:
    f.writelines(new_lines_list)

print(f'Replaced export endpoint. Old lines {start+1}-{end} replaced with {len(new_lines)} new lines.')
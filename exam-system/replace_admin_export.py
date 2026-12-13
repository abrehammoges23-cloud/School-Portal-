#!/usr/bin/env python3

path = r'c:/Users/My/.gemini/antigravity/scratch/exam-system/app/routers/admin.py'

with open(path, 'r', encoding='utf-8') as f:
    lines = f.readlines()

# Find the export_audit_logs_csv function
start = None
end = None
for i, line in enumerate(lines):
    if '@router.get("/audit-logs/export")' in line:
        start = i
    if start is not None and line.strip().startswith('@router.get'):
        end = i
        break

if start is None:
    print('Could not find audit-logs/export route')
    exit(1)

if end is None:
    # Find the end of file or next route
    for i in range(start + 1, len(lines)):
        if lines[i].strip().startswith('@router.get'):
            end = i
            break
    if end is None:
        end = len(lines)

print(f'Found export endpoint at lines {start+1} to {end}')

new_lines = [
    '@router.get("/audit-logs/export")\n',
    'def export_audit_logs(\n',
    '    request: Request,\n',
    '    format: Optional[str] = None,\n',
    '    role: Optional[str] = "",\n',
    '    action: Optional[str] = "",\n',
    '    q: Optional[str] = "",\n',
    '    date_from: Optional[str] = "",\n',
    '    date_to: Optional[str] = "",\n',
    '    db: Session = Depends(get_db),\n',
    '    user: User = Depends(require_roles([RoleEnum.SUPER_ADMIN])),\n',
    '):\n',
    '    query = _filter_audit_query(db, role, action, q, date_from, date_to)\n',
    '    logs = query.order_by(AuditLog.created_at.desc()).all()\n',
    '\n',
    '    fmt = _resolve_admin_format(format)\n',
    '    headers = ["Timestamp (UTC)", "Actor Role", "Actor", "Action", "Target Type", "Target ID", "Details", "IP Address"]\n',
    '    rows = []\n',
    '    for l in logs:\n',
    '        rows.append([\n',
    '            l.created_at.strftime("%Y-%m-%d %H:%M:%S"),\n',
    '            l.actor_role,\n',
    '            l.actor_label,\n',
    '            l.action,\n',
    '            l.target_type or "",\n',
    '            l.target_id or "",\n',
    '            l.details or "",\n',
    '            l.ip_address or "",\n',
    '        ])\n',
    '\n',
    '    query_bits = []\n',
    '    if role:\n',
    '        query_bits.append(f"role={role}")\n',
    '    if action:\n',
    '        query_bits.append(f"action={action}")\n',
    '    if q:\n',
    '        query_bits.append(f"q={q}")\n',
    '    if date_from:\n',
    '        query_bits.append(f"date_from={date_from}")\n',
    '    if date_to:\n',
    '        query_bits.append(f"date_to={date_to}")\n',
    '    qs = ("?" + "&".join(query_bits)) if query_bits else ""\n',
    '\n',
    '    filename = f"smartexam_audit_logs.{fmt}"\n',
    '\n',
    '    log_audit(\n',
    '        db, "AUDIT_LOG_EXPORTED", user=user, request=request, target_type="audit_export", target_id=None,\n',
    '        details={"format": fmt, "rows": len(rows), "query": qs},\n',
    '        fallback_identifier=getattr(user, "email", None) or str(getattr(user, "id", "")),\n',
    '    )\n',
    '\n',
    '    if fmt == "csv":\n',
    '        return _admin_csv_response(headers, rows, filename)\n',
    '    if fmt == "xlsx":\n',
    '        return _admin_xlsx_response(headers, rows, filename)\n',
    '    if fmt == "docx":\n',
    '        return _admin_docx_response(headers, rows, filename)\n',
    '    return _admin_pdf_response(headers, rows, filename)\n',
]

new_lines_list = lines[:start] + new_lines + lines[end:]

with open(path, 'w', encoding='utf-8') as f:
    f.writelines(new_lines_list)

print(f'Replaced admin export endpoint. Lines {start+1}-{end} replaced.')
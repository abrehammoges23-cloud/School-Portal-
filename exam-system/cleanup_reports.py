#!/usr/bin/env python3

path = r'c:/Users/My/.gemini/antigravity/scratch/exam-system/app/routers/reports.py'

with open(path, 'r', encoding='utf-8') as f:
    lines = f.readlines()

# Find the end of the new export_results function (line with "return _pdf_response")
# and the start of @router.get("/analytics")
start_remove = None
end_remove = None
for i, line in enumerate(lines):
    if 'return _pdf_response(headers, rows, filename)' in line and start_remove is None:
        start_remove = i  # this is the last line to keep
    if start_remove is not None and line.strip().startswith('@router.get("/analytics"'):
        end_remove = i
        break

if start_remove is None or end_remove is None:
    print(f'Could not find boundaries: start_remove={start_remove}, end_remove={end_remove}')
    exit(1)

# Remove lines between start_remove+1 and end_remove-1 (the leftover old code)
# Keep start_remove (return _pdf_response) and end_remove (@router.get)
removed = lines[start_remove+1:end_remove]
print(f'Removing {len(removed)} leftover lines ({start_remove+2} to {end_remove})')

new_lines = lines[:start_remove+1] + lines[end_remove:]

with open(path, 'w', encoding='utf-8') as f:
    f.writelines(new_lines)

print('Cleanup done.')
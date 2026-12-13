#!/usr/bin/env python3

path = r'c:/Users/My/.gemini/antigravity/scratch/exam-system/app/routers/admin.py'

with open(path, 'r', encoding='utf-8') as f:
    lines = f.readlines()

# Find the second @router.get("/audit-logs/export") - the old duplicate
first = None
second = None
for i, line in enumerate(lines):
    if '@router.get("/audit-logs/export")' in line:
        if first is None:
            first = i
        else:
            second = i
            break

if first is None or second is None:
    print(f'Could not find both routes: first={first}, second={second}')
    exit(1)

# Remove from second to end of file (or to next major section)
# The old function goes from second to end of file
print(f'Removing lines {second+1} to {len(lines)} (old duplicate export function)')

new_lines = lines[:second]

with open(path, 'w', encoding='utf-8') as f:
    f.writelines(new_lines)

print('Cleanup done.')
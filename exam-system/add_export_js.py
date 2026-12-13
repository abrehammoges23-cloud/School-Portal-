#!/usr/bin/env python3

path = r'c:/Users/My/.gemini/antigravity/scratch/exam-system/app/templates/reports.html'

with open(path, 'r', encoding='utf-8') as f:
    lines = f.readlines()

# Find the line with just "});" that closes DOMContentLoaded (before </script>)
insert_idx = None
for i in range(len(lines) - 1, -1, -1):
    if lines[i].strip() == '});' and i > 500:
        insert_idx = i
        break

if insert_idx is None:
    print('Could not find insertion point')
    exit(1)

js_block = [
    '\n',
    '    // Export dropdown toggle\n',
    '    const exportBtn = document.getElementById(\'exportMenu\');\n',
    '    const exportDropdown = document.getElementById(\'exportDropdown\');\n',
    '    if (exportBtn && exportDropdown) {\n',
    '        exportBtn.addEventListener(\'click\', function (e) {\n',
    '            e.stopPropagation();\n',
    '            exportDropdown.classList.toggle(\'hidden\');\n',
    '        });\n',
    '        // Close on outside click\n',
    '        document.addEventListener(\'click\', function (e) {\n',
    '            if (!exportBtn.contains(e.target) && !exportDropdown.contains(e.target)) {\n',
    '                exportDropdown.classList.add(\'hidden\');\n',
    '            }\n',
    '        });\n',
    '        // Close on Escape key\n',
    '        document.addEventListener(\'keydown\', function (e) {\n',
    '            if (e.key === \'Escape\') {\n',
    '                exportDropdown.classList.add(\'hidden\');\n',
    '            }\n',
    '        });\n',
    '    }\n',
]

new_lines = lines[:insert_idx] + js_block + lines[insert_idx:]

with open(path, 'w', encoding='utf-8') as f:
    f.writelines(new_lines)

print(f'Inserted export dropdown JS at line {insert_idx+1}.')
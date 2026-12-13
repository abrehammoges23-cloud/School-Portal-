#!/usr/bin/env python3

path = r'c:/Users/My/.gemini/antigravity/scratch/exam-system/app/templates/reports.html'

with open(path, 'r', encoding='utf-8') as f:
    lines = f.readlines()

# Replace lines 56-61 (0-indexed: 55-60) with the dropdown
old_start = 55  # 0-indexed line 56
old_end = 61    # 0-indexed line 61 (exclusive)

new_block = [
    '            <!-- Export Dropdown (CSV / PDF / Word / Excel) -->\n',
    '            <div class="relative inline-block">\n',
    '                <button id="exportMenu" class="px-4 py-2 bg-emerald-600 hover:bg-emerald-700 text-white text-xs font-bold rounded-xl shadow-sm transition flex items-center space-x-1.5">\n',
    '                    <i class="fa-solid fa-file-export text-xs"></i>\n',
    '                    <span>Export</span>\n',
    '                    <i class="fa-solid fa-chevron-down text-[10px] ml-1"></i>\n',
    '                </button>\n',
    '                <div id="exportDropdown" class="hidden absolute right-0 mt-2 w-32 bg-white border border-slate-200 rounded-xl shadow-lg py-1 z-50">\n',
    '                    <a href="/reports/export?format=csv{% if selected_exam_id %}&exam_id={{ selected_exam_id }}{% endif %}{% if selected_section %}&section={{ selected_section }}{% endif %}{% if selected_result_status %}&result_status={{ selected_result_status }}{% endif %}"\n',
    '                       class="block px-4 py-2 text-xs text-slate-700 hover:bg-slate-100">CSV</a>\n',
    '                    <a href="/reports/export?format=pdf{% if selected_exam_id %}&exam_id={{ selected_exam_id }}{% endif %}{% if selected_section %}&section={{ selected_section }}{% endif %}{% if selected_result_status %}&result_status={{ selected_result_status }}{% endif %}"\n',
    '                       class="block px-4 py-2 text-xs text-slate-700 hover:bg-slate-100">PDF</a>\n',
    '                    <a href="/reports/export?format=docx{% if selected_exam_id %}&exam_id={{ selected_exam_id }}{% endif %}{% if selected_section %}&section={{ selected_section }}{% endif %}{% if selected_result_status %}&result_status={{ selected_result_status }}{% endif %}"\n',
    '                       class="block px-4 py-2 text-xs text-slate-700 hover:bg-slate-100">Word</a>\n',
    '                    <a href="/reports/export?format=xlsx{% if selected_exam_id %}&exam_id={{ selected_exam_id }}{% endif %}{% if selected_section %}&section={{ selected_section }}{% endif %}{% if selected_result_status %}&result_status={{ selected_result_status }}{% endif %}"\n',
    '                       class="block px-4 py-2 text-xs text-slate-700 hover:bg-slate-100">Excel</a>\n',
    '                </div>\n',
    '            </div>\n',
]

new_lines = lines[:old_start] + new_block + lines[old_end:]

with open(path, 'w', encoding='utf-8') as f:
    f.writelines(new_lines)

print(f'Replaced lines {old_start+1}-{old_end} with dropdown button.')
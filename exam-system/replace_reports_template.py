#!/usr/bin/env python3

path = r'c:/Users/My/.gemini/antigravity/scratch/exam-system/app/templates/reports.html'

with open(path, 'r', encoding='utf-8') as f:
    content = f.read()

old = '''            <!-- CSV Export -->
            <a href="/reports/export-csv{% if selected_exam_id %}?exam_id={{ selected_exam_id }}{% endif %}" \n               class="px-4 py-2 bg-emerald-600 hover:bg-emerald-700 text-white text-xs font-bold rounded-xl shadow-sm transition flex items-center space-x-1.5">\n                <i class="fa-solid fa-file-excel text-xs"></i>\n                <span>Export CSV Report</span>\n            </a>'''

new = '''            <!-- Export Dropdown (CSV / PDF / Word / Excel) -->
            <div class="relative inline-block">
                <button id="exportMenu" class="px-4 py-2 bg-emerald-600 hover:bg-emerald-700 text-white text-xs font-bold rounded-xl shadow-sm transition flex items-center space-x-1.5">
                    <i class="fa-solid fa-file-export text-xs"></i>
                    <span>Export</span>
                    <i class="fa-solid fa-chevron-down text-[10px] ml-1"></i>
                </button>
                <div id="exportDropdown" class="hidden absolute right-0 mt-2 w-32 bg-white border border-slate-200 rounded-xl shadow-lg py-1 z-50">
                    <a href="/reports/export?format=csv{% if selected_exam_id %}&exam_id={{ selected_exam_id }}{% endif %}{% if selected_section %}&section={{ selected_section }}{% endif %}{% if selected_result_status %}&result_status={{ selected_result_status }}{% endif %}"
                       class="block px-4 py-2 text-xs text-slate-700 hover:bg-slate-100">CSV</a>
                    <a href="/reports/export?format=pdf{% if selected_exam_id %}&exam_id={{ selected_exam_id }}{% endif %}{% if selected_section %}&section={{ selected_section }}{% endif %}{% if selected_result_status %}&result_status={{ selected_result_status }}{% endif %}"
                       class="block px-4 py-2 text-xs text-slate-700 hover:bg-slate-100">PDF</a>
                    <a href="/reports/export?format=docx{% if selected_exam_id %}&exam_id={{ selected_exam_id }}{% endif %}{% if selected_section %}&section={{ selected_section }}{% endif %}{% if selected_result_status %}&result_status={{ selected_result_status }}{% endif %}"
                       class="block px-4 py-2 text-xs text-slate-700 hover:bg-slate-100">Word</a>
                    <a href="/reports/export?format=xlsx{% if selected_exam_id %}&exam_id={{ selected_exam_id }}{% endif %}{% if selected_section %}&section={{ selected_section }}{% endif %}{% if selected_result_status %}&result_status={{ selected_result_status }}{% endif %}"
                       class="block px-4 py-2 text-xs text-slate-700 hover:bg-slate-100">Excel</a>
                </div>
            </div>'''

if old in content:
    content = content.replace(old, new, 1)
    with open(path, 'w', encoding='utf-8') as f:
        f.write(content)
    print('REPLACED reports.html template successfully')
else:
    print('OLD TEXT NOT FOUND')
    # Debug: find the Export CSV Report text
    idx = content.find('Export CSV Report')
    if idx >= 0:
        print(f'Found at index: {idx}')
        print(repr(content[idx-100:idx+100]))
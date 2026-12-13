#!/usr/bin/env python3

path = r'c:/Users/My/.gemini/antigravity/scratch/exam-system/app/templates/admin/audit_logs.html'

with open(path, 'r', encoding='utf-8') as f:
    lines = f.readlines()

# Replace lines 19-23 (0-indexed: 18-22) with the dropdown
old_start = 18  # 0-indexed line 19
old_end = 23    # 0-indexed line 23 (exclusive)

new_block = [
    '        <div class="relative inline-block">\n',
    '            <button id="exportMenu" class="px-4 py-2 bg-[#005184] hover:bg-[#003f68] text-white text-xs font-bold rounded-xl shadow-sm transition flex items-center space-x-1.5">\n',
    '                <i class="fa-solid fa-file-export text-xs"></i>\n',
    '                <span>Export</span>\n',
    '                <i class="fa-solid fa-chevron-down text-[10px] ml-1"></i>\n',
    '            </button>\n',
    '            <div id="exportDropdown" class="hidden absolute right-0 mt-2 w-32 bg-white border border-slate-200 rounded-xl shadow-lg py-1 z-50">\n',
    '                <a href="/admin/audit-logs/export?format=csv&role={{ selected_role }}&action={{ selected_action }}&q={{ search_query }}&date_from={{ date_from }}&date_to={{ date_to }}"\n',
    '                   class="block px-4 py-2 text-xs text-slate-700 hover:bg-slate-100">CSV</a>\n',
    '                <a href="/admin/audit-logs/export?format=pdf&role={{ selected_role }}&action={{ selected_action }}&q={{ search_query }}&date_from={{ date_from }}&date_to={{ date_to }}"\n',
    '                   class="block px-4 py-2 text-xs text-slate-700 hover:bg-slate-100">PDF</a>\n',
    '                <a href="/admin/audit-logs/export?format=docx&role={{ selected_role }}&action={{ selected_action }}&q={{ search_query }}&date_from={{ date_from }}&date_to={{ date_to }}"\n',
    '                   class="block px-4 py-2 text-xs text-slate-700 hover:bg-slate-100">Word</a>\n',
    '                <a href="/admin/audit-logs/export?format=xlsx&role={{ selected_role }}&action={{ selected_action }}&q={{ search_query }}&date_from={{ date_from }}&date_to={{ date_to }}"\n',
    '                   class="block px-4 py-2 text-xs text-slate-700 hover:bg-slate-100">Excel</a>\n',
    '            </div>\n',
    '        </div>\n',
]

new_lines = lines[:old_start] + new_block + lines[old_end:]

with open(path, 'w', encoding='utf-8') as f:
    f.writelines(new_lines)

print(f'Replaced lines {old_start+1}-{old_end} with dropdown button.')
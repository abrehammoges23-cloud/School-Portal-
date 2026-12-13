path = 'C:/Users/My/.gemini/antigravity/scratch/exam-system/app/templates/base.html'
content = open(path, encoding='utf-8').read()

# 1. Rename teacher hamburger button label from "Navigation Menu" to "Quick Access"
content = content.replace(
    '<span class="hidden sm:inline">Navigation Menu</span>',
    '<span class="hidden sm:inline">Quick Access</span>'
)

# 2. Rename teacher dropdown header label
content = content.replace(
    '                                    Teacher Navigation Menu\n                                </div>',
    '                                    Quick Access\n                                </div>'
)

# 3. Add About Us link to teacher dropdown (before the closing </div> of the pt-1 space-y-1 div)
about_link = '''                                    <a href="/admin/about" class="flex items-center space-x-3 px-3 py-2 rounded-xl text-xs font-bold text-slate-700 hover:bg-indigo-50 hover:text-indigo-700 transition">
                                        <span class="w-7 h-7 rounded-lg bg-indigo-100 text-indigo-700 flex items-center justify-center shrink-0"><i class="fa-solid fa-circle-info text-xs"></i></span>
                                        <div><div>About Us</div><div class="text-[10px] text-slate-400 font-normal">Developers &amp; Contact Info</div></div>
                                    </a>
                                </div>
                            </div>
                        </div>
                        {% endif %}'''

# Replace the closing sequence of teacher dropdown
old_teacher_end = '''                                </div>
                            </div>
                        </div>
                        {% endif %}'''

content = content.replace(old_teacher_end, about_link, 1)

# 4. Add Student Quick Access hamburger menu (insert after the TEACHER section's {% endif %})
student_quick_access = '''
                        {% elif user.role.value == 'STUDENT' %}
                        <!-- Student Quick Access Hamburger Menu -->
                        <div class="relative">
                            <button type="button" onclick="toggleStudentQuickMenu()" id="studentQuickMenuBtn"
                                    class="px-3 py-1.5 bg-slate-900 hover:bg-slate-800 text-white text-xs font-bold rounded-xl shadow transition flex items-center space-x-2 border border-indigo-700">
                                <i class="fa-solid fa-bars text-indigo-300"></i>
                                <span class="hidden sm:inline">Quick Access</span>
                                <i class="fa-solid fa-chevron-down text-[10px] text-slate-400"></i>
                            </button>
                            <div id="studentQuickDropdownMenu" class="hidden absolute right-0 mt-2 w-72 bg-white text-slate-800 rounded-2xl shadow-2xl border border-slate-200 z-50 p-2 space-y-1">
                                <div class="px-3 py-2 text-[11px] font-bold uppercase tracking-wider text-slate-400 border-b border-slate-100">
                                    Student Quick Access
                                </div>
                                <div class="pt-1 space-y-1">
                                    <a href="/student/dashboard#active-exams" class="flex items-center space-x-3 px-3 py-2 rounded-xl text-xs font-bold text-slate-700 hover:bg-indigo-50 hover:text-indigo-700 transition">
                                        <span class="w-7 h-7 rounded-lg bg-indigo-100 text-indigo-700 flex items-center justify-center shrink-0"><i class="fa-solid fa-pen-nib text-xs"></i></span>
                                        <div><div>My Exams</div><div class="text-[10px] text-slate-400 font-normal">Active exams scheduled for you</div></div>
                                    </a>
                                    <a href="/student/dashboard#completed-exams" class="flex items-center space-x-3 px-3 py-2 rounded-xl text-xs font-bold text-slate-700 hover:bg-emerald-50 hover:text-emerald-700 transition">
                                        <span class="w-7 h-7 rounded-lg bg-emerald-100 text-emerald-700 flex items-center justify-center shrink-0"><i class="fa-solid fa-check-double text-xs"></i></span>
                                        <div><div>My Exam Results</div><div class="text-[10px] text-slate-400 font-normal">Completed Exams &amp; Performance Slips</div></div>
                                    </a>
                                    <a href="/student/dashboard#library-books" class="flex items-center space-x-3 px-3 py-2 rounded-xl text-xs font-bold text-slate-700 hover:bg-blue-50 hover:text-blue-700 transition">
                                        <span class="w-7 h-7 rounded-lg bg-blue-100 text-blue-700 flex items-center justify-center shrink-0"><i class="fa-solid fa-book-bookmark text-xs"></i></span>
                                        <div><div>Course Library &amp; Study Textbooks</div><div class="text-[10px] text-slate-400 font-normal">Study materials by your teachers</div></div>
                                    </a>
                                </div>
                            </div>
                        </div>'''

# Replace the old "{% endif %}" that closes the TEACHER/ADMIN block to also add student block
# The about_link ends with {% endif %}, so we target that:
content = content.replace(
    "                        {% endif %}\n                        <a href=\"/auth/logout\"",
    student_quick_access + "\n                        {% endif %}\n                        <a href=\"/auth/logout\""
)

# 5. Add toggleStudentQuickMenu JS function
js_add = '''    function toggleStudentQuickMenu() {
        const dropdown = document.getElementById('studentQuickDropdownMenu');
        if (dropdown) dropdown.classList.toggle('hidden');
    }
    document.addEventListener('click', function(event) {
        const sBtn = document.getElementById('studentQuickMenuBtn');
        const sDropdown = document.getElementById('studentQuickDropdownMenu');
        if (sBtn && sDropdown && !sBtn.contains(event.target) && !sDropdown.contains(event.target)) {
            sDropdown.classList.add('hidden');
        }
    });'''

# Insert after the existing toggleTeacherNavMenu function close
content = content.replace(
    '    function toggleTeacherNavMenu() {\n        const dropdown = document.getElementById(\'teacherDropdownMenu\');\n        if (dropdown) dropdown.classList.toggle(\'hidden\');\n    }',
    '    function toggleTeacherNavMenu() {\n        const dropdown = document.getElementById(\'teacherDropdownMenu\');\n        if (dropdown) dropdown.classList.toggle(\'hidden\');\n    }\n' + js_add
)

open(path, 'w', encoding='utf-8').write(content)
print('base.html patched OK')

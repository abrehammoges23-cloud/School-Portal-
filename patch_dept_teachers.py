txt = open('app/routers/teacher.py', encoding='utf-8').read()
target = '"courses": courses,'
if target in txt and 'department_teachers' not in txt:
    txt = txt.replace(target, '"courses": courses,\n            "department_teachers": db.query(User).filter(User.role == RoleEnum.TEACHER, User.is_active == True).order_by(User.full_name.asc()).all(),', 1)
    open('app/routers/teacher.py', 'w', encoding='utf-8').write(txt)
    print('Added department_teachers')
import main
print('App imported OK')

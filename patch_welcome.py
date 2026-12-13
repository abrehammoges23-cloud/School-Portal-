for path in ['app/routers/student.py', 'app/routers/teacher.py', 'app/routers/admin.py']:
    txt = open(path, encoding='utf-8').read()
    target = '"user": user,'
    if target in txt and 'show_welcome_banner' not in txt:
        replacement = '"user": user,\n            "show_welcome_banner": (datetime.utcnow() - user.created_at).total_seconds() < 86400 if getattr(user, "created_at", None) else False,'
        txt = txt.replace(target, replacement, 1)
        open(path, 'w', encoding='utf-8').write(txt)
        print('Updated', path)

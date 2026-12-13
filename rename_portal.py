import os

replacements = [
    ("Examination Management Portal", "School Portal"),
    ("Exam Management Portal", "School Portal"),
    ("University Examination Portal", "School Portal"),
    ("University Examination Platform", "School Portal"),
    ("Exam Portal", "School Portal"),
]

targets = ["main.py", ".env", "app/email_service.py"]
for root, _, files in os.walk("app/templates"):
    for fn in files:
        if fn.endswith(".html"):
            targets.append(os.path.join(root, fn))

changed = []
for path in targets:
    if not os.path.exists(path):
        continue
    txt = open(path, encoding="utf-8").read()
    new_txt = txt
    for old, new in replacements:
        new_txt = new_txt.replace(old, new)
    if new_txt != txt:
        open(path, "w", encoding="utf-8").write(new_txt)
        changed.append(path)

print("Updated files:", len(changed))
for c in changed:
    print(" -", c)

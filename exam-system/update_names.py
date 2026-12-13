import re
import sqlite3

# Clean up seed_curriculum.py
with open('seed_curriculum.py', 'r', encoding='utf-8', errors='ignore') as f:
    text = f.read()

text = re.sub(r'\("ENV06", "[^"]*",', '("ENV06", "Environmental Science",', text)
text = re.sub(r'\("MOR06", "[^"]*",', '("MOR06", "Moral Education",', text)
text = re.sub(r'\("PVA06", "[^"]*",', '("PVA06", "Performing and Visual Arts (PVA)",', text)

with open('seed_curriculum.py', 'w', encoding='utf-8') as f:
    f.write(text)

print("seed_curriculum.py successfully updated with clean English names.")

# Also update the database directly
conn = sqlite3.connect('exam_system.db')
c = conn.cursor()
c.execute("UPDATE courses SET title = 'Environmental Science' WHERE code = 'ENV06'")
c.execute("UPDATE courses SET title = 'Moral Education' WHERE code = 'MOR06'")
c.execute("UPDATE courses SET title = 'Performing and Visual Arts (PVA)' WHERE code = 'PVA06'")
conn.commit()
conn.close()
print("Database courses updated.")

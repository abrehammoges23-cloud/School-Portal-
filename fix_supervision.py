path = 'C:/Users/My/.gemini/antigravity/scratch/exam-system/app/templates/supervision.html'
content = open(path, encoding='utf-8').read()

# Update thresholds from 6 to 7
content = content.replace('{% if total_alerts >= 6 %}', '{% if total_alerts >= 7 %}')
content = content.replace('/ 6 Alerts)', '/ 7 Alerts)')
content = content.replace("/ 6 Alert{{ 's' if total_alerts > 1 else '' }}", "/ 7 Alert{{ 's' if total_alerts > 1 else '' }}")
content = content.replace('Disqualified (6 Infractions)', 'Disqualified (7 Infractions)')

# Fix colspan
content = content.replace('colspan="7"', 'colspan="8"')

# Fix JavaScript thresholds
content = content.replace('totalViolations >= 6', 'totalViolations >= 7')
content = content.replace('total_violations >= 6', 'total_violations >= 7')
content = content.replace('exceeded 6 infractions', 'exceeded 7 infractions')
content = content.replace('exceeded 6 Infractions', 'exceeded 7 Infractions')
content = content.replace('AUTO-DISQUALIFIED: ', 'AUTO-DISQUALIFIED: ')
content = content.replace('(${totalViolations} Alerts)', '(${totalViolations} Alerts)')
# JS: update "/ 6 Alerts" strings in JS template literals
content = content.replace('${totalViolations} / 6 Alerts', '${totalViolations} / 7 Alerts')

open(path, 'w', encoding='utf-8').write(content)
print('supervision.html patched OK')

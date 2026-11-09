import csv
from collections import defaultdict

path = r'<LOCAL_REPO_PATH>'
with open(path, 'r', encoding='utf-8') as f:
    trades = list(csv.DictReader(f))

mtf_exits = defaultdict(int)
for t in trades:
    if t['engine'] == 'MTF_SWING_LONG':
        mtf_exits[t['exit_reason']] += 1

print("MTF Swing Long Exit Reasons:")
for r, c in mtf_exits.items():
    print(f"  {r}: {c}")

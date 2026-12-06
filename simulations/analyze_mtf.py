import csv
import sys
from collections import defaultdict
from pathlib import Path

path = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parent / "nse_v3_multi_regime_trades.csv"
with open(path, 'r', encoding='utf-8') as f:
    trades = list(csv.DictReader(f))

mtf_exits = defaultdict(int)
for t in trades:
    if t['engine'] == 'MTF_SWING_LONG':
        mtf_exits[t['exit_reason']] += 1

print("MTF Swing Long Exit Reasons:")
for r, c in mtf_exits.items():
    print(f"  {r}: {c}")

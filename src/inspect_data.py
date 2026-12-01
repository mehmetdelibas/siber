from pathlib import Path
import pandas as pd

data_dir = Path("data")
for csv_file in sorted(data_dir.rglob("*.csv")):
    df = pd.read_csv(csv_file, nrows=3, low_memory=False)
    print(f"\n=== {csv_file.name} ===")
    print("Kolonlar:", list(df.columns))
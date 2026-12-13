"""Edit the time window below, then run: python summarize_results.py"""
from collections import defaultdict
import csv
from pathlib import Path
import re
from statistics import mean, stdev

from plot_results import FILENAME, parse_runs

# Inclusive measurement folder start times: MMDD_HHMMSS. Edit these.
START_TIME = "1122_000000"
END_TIME = "1122_235959"
INPUT_DIR = Path(__file__).resolve().parent / "outputs"
CSV_FILE = INPUT_DIR / f"summary_{START_TIME}_{END_TIME}.csv"


def main():
    if not all(re.fullmatch(r"\d{4}_\d{6}", t) for t in [START_TIME, END_TIME]):
        raise ValueError("Use MMDD_HHMMSS for START_TIME and END_TIME")
    if START_TIME > END_TIME:
        raise ValueError("START_TIME must not be after END_TIME")

    results = defaultdict(list)
    for folder in sorted(INPUT_DIR.iterdir()):
        if not folder.is_dir() or not re.fullmatch(r"\d{4}_\d{6}", folder.name):
            continue
        if not START_TIME <= folder.name <= END_TIME:
            continue
        for path in sorted(folder.glob("*.txt")):
            setup = FILENAME.search(path.stem)
            if not setup:
                continue
            runs, warnings = parse_runs(path.read_text(encoding="utf-8-sig"))
            for warning in warnings:
                print(f"WARNING: {folder.name}/{path.name}: {warning}")
            if runs:
                key = (f"{setup['band'].lower()}_{setup['protocol'].lower()}_"
                       f"{setup['width']}MHz_{setup['direction'].lower()}")
                results[(folder.name, key)].extend(run.mean for run in runs)

    if not results:
        raise ValueError("No completed measurements found in this time window")
    with CSV_FILE.open("w", newline="", encoding="utf-8-sig") as output:
        writer = csv.writer(output)
        writer.writerow(["setup", "mean_throughput_Mbit_s", "std_Mbit_s", "timestamp"])
        for (timestamp, setup), values in sorted(results.items()):
            # Sample standard deviation across repetition means; blank for N=1.
            std = f"{stdev(values):.6f}" if len(values) > 1 else ""
            writer.writerow([setup, f"{mean(values):.6f}", std, timestamp])
    print(f"Saved {len(results)} rows to {CSV_FILE}")


if __name__ == "__main__":
    main()

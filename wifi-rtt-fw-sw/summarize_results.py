"""Generate table.tex with booktabs RTT statistics from completed repetitions."""
import argparse
from pathlib import Path
from results import load_result, select_files
from rtt import summary

ROOT = Path(__file__).resolve().parent


def make_table(files):
    rows = []
    for source in files:
        setup, record, runs = load_result(source)
        if record['status'] != 'complete':
            continue
        values = [value for run in runs if run.complete for value in run.samples]
        if not values:
            continue
        stats = summary(values)
        numbers = [f'{stats[key]:.3f}' for key in ('median_ms', 'p95_ms', 'p99_ms', 'max_ms')]
        config = f'{setup["band"].lower().removesuffix("g")} & {setup["protocol"]} & {setup["width"]}'
        rows.append(config + ' & ' + ' & '.join(numbers) + r' \\')
    if not rows:
        raise ValueError('No successful RTT measurements in selected window')
    return '\n'.join([
        '% Requires \\usepackage{booktabs}.',
        '% Only complete measurements; repetition samples pooled; nearest-rank P95/P99.',
        r'\begin{table}[htbp]', r'\centering',
        r'\caption{PC--ESP application RTT for successful measurements. RTT values are in milliseconds.}',
        r'\label{tab:esp-rtt}', r'\footnotesize',
        r'\begin{tabular}{rlrrrrr}', r'\toprule',
        r'Band (GHz) & PHY & Width (MHz) & Median & P95 & P99 & Max \\',
        r'\midrule', *rows, r'\bottomrule', r'\end{tabular}', r'\end{table}', ''
    ])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--timestamp', required=True, nargs='+', metavar='MMDD_HHMMSS')
    parser.add_argument('--input-dir', type=Path, default=ROOT / 'outputs')
    parser.add_argument('--output', type=Path, default=ROOT / 'table.tex')
    args = parser.parse_args(argv)
    try:
        text = make_table(select_files(args.input_dir, args.timestamp))
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text, encoding='utf-8')
    except (ValueError, OSError, KeyError) as exc:
        parser.error(str(exc))
    print(f'Saved {args.output}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

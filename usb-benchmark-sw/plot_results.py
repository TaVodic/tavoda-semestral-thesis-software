"""Plot USB benchmark JSON results using the Wi-Fi/TCP publication style."""
import argparse
import json
import math
from pathlib import Path
import re
import statistics
import sys

ROOT = Path(__file__).resolve().parent
COLORS = ['#0072B2', '#D55E00', '#009E73', '#CC79A7', '#E69F00', '#56B4E9']
STYLE = {'font.family': 'serif', 'font.serif': ['STIX Two Text', 'DejaVu Serif'],
         'font.size': 12, 'axes.titlesize': 14, 'axes.labelsize': 14,
         'legend.fontsize': 14, 'pdf.fonttype': 42, 'ps.fonttype': 42,
         'svg.fonttype': 'none', 'axes.spines.top': False, 'axes.spines.right': False}
STAMP = re.compile(r'^(\d{4}_\d{6})(?:_|$)')


def number(value, name, positive=False):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f'{name} must be a number')
    if not math.isfinite(value) or value < 0 or (positive and value == 0):
        raise ValueError(f'{name} must be finite and {"positive" if positive else "nonnegative"}')
    return value


def load_result(source):
    """Use completed test entries, including those retained in a failed bundle."""
    record = json.loads(Path(source).read_text(encoding='utf-8-sig'))
    if not isinstance(record, dict) or not isinstance(record.get('results'), list):
        raise ValueError('expected a USB benchmark object with a results list')
    groups = {test: [] for test in ('upload', 'download', 'latency')}
    warnings = []
    for row in record['results']:
        if not isinstance(row, dict) or row.get('test') not in groups:
            raise ValueError('unrecognized result entry')
        test = row['test']
        if row.get('status', 'complete') not in ('complete', 'completed'):
            warnings.append(f'{test}: skipped incomplete test entry')
            continue
        run = dict(row)
        run['repeat'] = number(row.get('repeat', 1), 'repeat', positive=True)
        if test == 'latency':
            samples = row.get('samples_ms', [])
            if not isinstance(samples, list):
                raise ValueError('samples_ms must be a list')
            if not samples:
                warnings.append('latency: no raw samples; cannot plot an RTT trace')
                continue
            for value in samples:
                number(value, 'RTT sample')
            if row.get('samples', len(samples)) != len(samples):
                raise ValueError('RTT sample count does not match samples_ms')
        else:
            number(row.get('seconds'), 'seconds', positive=True)
            number(row.get('Mbit_per_s'), 'Mbit_per_s')
            intervals = row.get('intervals', [])
            if not isinstance(intervals, list):
                raise ValueError('intervals must be a list')
            if not intervals and record.get('protocol') == 'S3B2':
                raise ValueError('S3B2 throughput result is missing interval data')
            previous = 0
            for interval in intervals:
                if not isinstance(interval, dict):
                    raise ValueError('invalid throughput interval')
                start = number(interval.get('start_s'), 'interval start')
                end = number(interval.get('end_s'), 'interval end', positive=True)
                number(interval.get('Mbit_per_s'), 'interval rate')
                if end <= start or start < previous - 1e-6:
                    raise ValueError('invalid or overlapping throughput intervals')
                if end > row['seconds'] + 1e-6:
                    raise ValueError('interval extends beyond the measured duration')
                previous = end
        groups[test].append(run)
    for test, runs in groups.items():
        if len({run['repeat'] for run in runs}) != len(runs):
            raise ValueError(f'{test}: duplicate repetition numbers')
        fields = ('payload_bytes', 'gap_ms', 'request_bytes', 'reply_bytes') if test == 'latency' else ('chunk_bytes', 'interval_basis')
        if len({tuple(run.get(key) for key in fields) for run in runs}) > 1:
            raise ValueError(f'{test}: different configurations in one file; separate them before plotting')
        runs.sort(key=lambda run: run['repeat'])
    return record, groups, warnings


def select_files(input_dir, timestamps):
    if len(timestamps) not in (1, 2) or not all(re.fullmatch(r'\d{4}_\d{6}', item) for item in timestamps):
        raise ValueError('--timestamp requires MMDD_HHMMSS or START END in that format')
    start, end = timestamps[0], timestamps[-1]
    if start > end:
        raise ValueError('timestamp START must not be after END')
    return sorted(path for path in Path(input_dir).glob('*.json')
                  if (match := STAMP.match(path.stem)) and start <= match[1] <= end)


def plot_intervals(intervals):
    """Merge the final sub-second bin without discarding bytes or drain time.

    A block completed just after a whole-second boundary can produce a very high
    rate in a millisecond-wide final bin. Weighting both bins by their actual
    durations preserves their transferred data and avoids presenting that host
    buffering artifact as a sustained link rate. Keep gaps and other bins intact.
    """
    rows = [dict(row) for row in intervals]
    if len(rows) >= 2:
        previous, tail = rows[-2:]
        duration = tail['end_s'] - tail['start_s']
        if duration < 1 - 1e-6 and abs(previous['end_s'] - tail['start_s']) < 1e-6:
            before = previous['end_s'] - previous['start_s']
            rate = (previous['Mbit_per_s'] * before + tail['Mbit_per_s'] * duration) / (before + duration)
            rows[-2:] = [{'start_s': previous['start_s'], 'end_s': tail['end_s'],
                          'Mbit_per_s': rate}]
    return rows


def plot_file(source, destination, formats, ylim=None):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from matplotlib.ticker import MaxNLocator

    source, destination = Path(source), Path(destination)
    record, groups, warnings = load_result(source)
    for warning in warnings:
        print(f'WARNING: {source.name}: {warning}', file=sys.stderr)
    outputs = []
    speed = record.get('speed', 'speed not recorded')
    protocol = record.get('protocol', 'protocol not recorded')
    incomplete = record.get('status', 'complete') != 'complete'
    for test, runs in groups.items():
        if not runs:
            continue
        with plt.rc_context(STYLE):
            fig, ax = plt.subplots(figsize=(7.2, 4.5), layout='constrained')
            try:
                if test == 'latency':
                    for index, run in enumerate(runs):
                        values = run['samples_ms']
                        ax.plot(range(1, len(values) + 1), values,
                                color=COLORS[index % len(COLORS)], linewidth=.5, alpha=.9,
                                linestyle=['-', '-.', ':'][index // len(COLORS) % 3],
                                label=f'RTT · Run {run["repeat"]}')
                    pooled = [value for run in runs for value in run['samples_ms']]
                    median = statistics.median(pooled)
                    ax.axhline(median, color='black', linestyle='--', linewidth=1,
                               label=f'Median: {median:.3f} ms')
                    ax.set_xlabel('Measured sample')
                    ax.set_ylabel('Time (ms)')
                    ax.set_xlim(1, max(2, max(len(run['samples_ms']) for run in runs)))
                    ax.xaxis.set_major_locator(MaxNLocator(nbins=8, integer=True))
                    title = 'USB CDC RTT'
                    details = f'{runs[0].get("payload_bytes", "unknown")} B payload'
                else:
                    mean = statistics.mean(run['Mbit_per_s'] for run in runs)
                    traces = [bool(run.get('intervals')) for run in runs]
                    if any(traces) and not all(traces):
                        raise ValueError('cannot combine throughput traces with summary-only runs')
                    if all(traces):
                        for index, run in enumerate(runs):
                            x, y, previous = [], [], None
                            for interval in plot_intervals(run['intervals']):
                                if previous is not None and interval['start_s'] > previous + 1e-6:
                                    x.append(float('nan'))
                                    y.append(float('nan'))
                                x.append(interval['end_s'])
                                y.append(interval['Mbit_per_s'])
                                previous = interval['end_s']
                            ax.plot(x, y, color=COLORS[index % len(COLORS)], linewidth=1.3,
                                    linestyle=['-', '-.', ':'][index // len(COLORS) % 3],
                                    marker='o', markersize=2.5, alpha=.9,
                                    label=f'Run {run["repeat"]}')
                        ax.set_xlabel('Elapsed time (s)')
                        ax.set_xlim(0, max(run['seconds'] for run in runs))
                        ax.xaxis.set_major_locator(MaxNLocator(nbins=8))
                    else:
                        # S3B1 reports only whole-run means. Do not invent time samples.
                        ax.bar(range(len(runs)), [run['Mbit_per_s'] for run in runs],
                               color=[COLORS[i % len(COLORS)] for i in range(len(runs))],
                               width=.6, label='Whole-run throughput')
                        ax.set_xticks(range(len(runs)), [str(run['repeat']) for run in runs])
                        ax.set_xlabel('Repetition (interval data unavailable)')
                    ax.axhline(mean, color='black', linestyle='--', linewidth=1,
                               label=f'Mean across runs: {mean:.2f} Mbit/s')
                    ax.set_ylabel('Throughput (Mbit/s)')
                    direction = 'PC → MCU' if test == 'upload' else 'MCU → PC'
                    title = f'{direction} USB CDC throughput'
                    details = f'{runs[0].get("chunk_bytes", "unknown")} B application chunk'
                suffix = '\nIncomplete bundle; completed tests shown' if incomplete else ''
                ax.set_title(f'{title}\n{speed} · {details}{suffix}', pad=12)
                if test == 'latency':
                    ax.set_ylim(bottom=0)
                elif ylim is not None:
                    # One manual Mbit/s range applies to both throughput figures.
                    ax.set_ylim(*ylim)
                else:
                    # Keep the shared 0–9 FS scale, but expand for HS or faster
                    # data. Include all rendered curves/bars and the mean line.
                    ax.set_ylim(0, max(9, ax.dataLim.ymax * 1.08))
                ax.grid(axis='y', color='0.88', linewidth=.6)
                ax.set_axisbelow(True)
                ax.legend(loc='upper center', bbox_to_anchor=(.5, -.18),
                          ncol=2, frameon=False)
                destination.mkdir(parents=True, exist_ok=True)
                for extension in formats:
                    output = destination / f'{source.stem}_{test}.{extension}'
                    fig.savefig(output, dpi=300, bbox_inches='tight', facecolor='white')
                    outputs.append(output)
            finally:
                plt.close(fig)
    return outputs


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('files', nargs='*', type=Path, help='One or more USB result JSON files')
    parser.add_argument('--timestamp', nargs='+', metavar='MMDD_HHMMSS',
                        help='Select one timestamp or an inclusive START END window')
    parser.add_argument('--input-dir', type=Path, default=ROOT / 'results')
    parser.add_argument('--output-dir', type=Path, default=ROOT / 'graphs')
    parser.add_argument('--formats', nargs='+', choices=['png', 'pdf', 'svg'], default=['png'])
    parser.add_argument('--ylim', nargs=2, type=float, metavar=('MIN', 'MAX'),
                        help='Shared throughput Y-axis limits in Mbit/s; RTT keeps automatic scaling')
    args = parser.parse_args(argv)
    if args.ylim is not None and (not all(math.isfinite(value) for value in args.ylim)
                                  or args.ylim[0] >= args.ylim[1]):
        parser.error('--ylim requires finite MIN MAX with MIN < MAX')
    if bool(args.files) == bool(args.timestamp):
        parser.error('provide JSON file paths OR --timestamp')
    try:
        files = sorted(set(args.files)) if args.files else select_files(args.input_dir, args.timestamp)
    except ValueError as exc:
        parser.error(str(exc))
    if not files:
        parser.error('no result JSON files found in the selected time window')
    failures = 0
    for source in files:
        try:
            outputs = plot_file(source, args.output_dir / source.stem, args.formats, ylim=args.ylim)
            if not outputs:
                raise ValueError('no completed test entries with plottable data')
            for output in outputs:
                print(f'Saved {output}')
        except ImportError:
            print('Install graph dependencies: python -m pip install -e ".[plots]"', file=sys.stderr)
            return 1
        except (ValueError, OSError, KeyError, TypeError) as exc:
            print(f'ERROR: {source}: {exc}', file=sys.stderr)
            failures += 1
    return int(bool(failures))


if __name__ == '__main__':
    raise SystemExit(main())

"""Create publication-style throughput figures from measure.py result files."""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parent
HEADER = re.compile(r'^=== Repetition (\d+)/(\d+) ===\s*$', re.MULTILINE)
FILENAME = re.compile(r'(?:^|_)(?P<band>2\.4g|5g)_(?P<protocol>n|ax)_(?P<width>20|40)MHz_(?P<direction>pc_to_esp|esp_to_pc)$', re.I)
ROW = re.compile(
    r'^\s*\[\s*(?P<stream>\d+|SUM)\]\s*'
    r'(?P<start>\d+(?:\.\d+)?)\s*-\s*(?P<end>\d+(?:\.\d+)?)\s+sec\s+'
    r'\S+\s+\S+\s+(?P<rate>\d+(?:\.\d+)?)\s+(?P<unit>[KMGT]?)bits/sec', re.I)


@dataclass
class Run:
    number: int
    intervals: list[tuple[float, float, float]]

    @property
    def mean(self):
        """Duration-weighted interval throughput in decimal Mbit/s."""
        return sum((end - start) * rate for start, end, rate in self.intervals) / sum(
            end - start for start, end, _ in self.intervals)


def parse_runs(text: str) -> tuple[list[Run], list[str]]:
    """Read repetitions, omitting failed runs and overlapping final summaries."""
    headers = list(HEADER.finditer(text))
    if not headers:
        raise ValueError('no repetition headings found')
    runs, warnings = [], []
    for index, header in enumerate(headers):
        number = int(header.group(1))
        body = text[header.end():headers[index + 1].start() if index + 1 < len(headers) else len(text)]
        status = re.search(r'^Status:\s*(\w+)', body, re.MULTILINE)
        if not status or status.group(1) != 'completed':
            warnings.append(f'run {number}: skipped incomplete or failed measurement')
            continue
        rows = []
        streams = set()
        for line in body.splitlines():
            match = ROW.match(line)
            if not match:
                continue
            start, end, rate = (float(match.group(key)) for key in ('start', 'end', 'rate'))
            if end <= start:
                continue
            streams.add(match.group('stream'))
            scale = {'': 1e-6, 'K': 1e-3, 'M': 1, 'G': 1e3, 'T': 1e6}[match.group('unit').upper()]
            rows.append((start, end, rate * scale))
        if len(streams) > 1:
            raise ValueError(f'run {number}: multiple streams are unsupported; refusing to double count')
        intervals = []
        for row in rows:
            # iperf appends a 0-to-total summary after its interval reports.
            if intervals and row[0] < intervals[-1][1] - 1e-6:
                if row[0] == intervals[0][0] and row[1] >= intervals[-1][1]:
                    continue
                raise ValueError(f'run {number}: unexpected overlapping intervals')
            intervals.append(row)
        if intervals:
            runs.append(Run(number, intervals))
        else:
            warnings.append(f'run {number}: no throughput intervals found')
    return runs, warnings


def parse_rssi(text: str) -> dict[tuple[str, int], float]:
    """Average ESP Station 0 RSSI samples inside each actual transfer window."""
    text = re.sub(r'\x1b\[[0-?]*[ -/]*[@-~]', '', text).replace('\x00', '')
    counts = {'pc_to_esp': 0, 'esp_to_pc': 0}
    averages = {}
    current = None
    connected = False
    samples = []
    last_end = 0.0
    for line in text.splitlines():
        mode = re.search(r'IPERF: mode=tcp-(server|client)\b', line)
        if mode:
            direction = 'pc_to_esp' if mode[1] == 'server' else 'esp_to_pc'
            counts[direction] += 1
            current = (direction, counts[direction])
            connected, samples, last_end = False, [], 0.0
        if 'DONE.IPERF_STOP' in line:
            current = None
        if current is None:
            continue
        if re.search(r'\[\s*\d+\]\s+local\s+.*\bconnected\b', line):
            connected = True
        if not connected:
            continue
        rssi = re.search(r'RSSI:\s*Station\s+0:\s*(-?\d+(?:\.\d+)?)\s*dBm', line)
        if rssi:
            samples.append(float(rssi[1]))
        row = ROW.match(line)
        if row:
            start, end = float(row['start']), float(row['end'])
            if start == 0 and last_end > 0 and start < last_end and end >= last_end:
                if samples:
                    averages[current] = sum(samples) / len(samples)
                current = None
            else:
                last_end = end
    return averages


def plot_file(source: Path, destination: Path, formats: list[str]) -> bool:
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from matplotlib.ticker import MaxNLocator

    settings = FILENAME.search(source.stem)
    if not settings:
        raise ValueError('filename does not match measure.py settings and direction')
    runs, warnings = parse_runs(source.read_text(encoding='utf-8-sig'))
    for warning in warnings:
        print(f'WARNING: {source.name}: {warning}', file=sys.stderr)
    if not runs:
        raise ValueError('no completed runs with throughput data')
    direction_key = settings['direction'].lower()
    log = source.with_name(source.stem.removesuffix(f'_{direction_key}') + '_serial.log')
    rssi_by_run = parse_rssi(log.read_text(encoding='utf-8-sig', errors='replace')) if log.exists() else {}
    mean = sum(run.mean for run in runs) / len(runs)
    colors = ['#0072B2', '#D55E00', '#009E73', '#CC79A7', '#E69F00', '#56B4E9']
    with plt.rc_context({'font.family': 'serif', 'font.serif': ['STIX Two Text', 'DejaVu Serif'],
                         'font.size': 12, 'axes.titlesize': 12, 'axes.labelsize': 12,
                         'legend.fontsize': 12, 'pdf.fonttype': 42, 'ps.fonttype': 42,
                         'svg.fonttype': 'none', 'axes.spines.top': False,
                         'axes.spines.right': False}):
        fig, ax = plt.subplots(figsize=(7.2, 4.5), layout='constrained')
        for index, run in enumerate(runs):
            x, y = [], []
            previous = None
            for start, end, rate in run.intervals:
                if previous is not None and start > previous + 1e-6:
                    x.append(float('nan'))
                    y.append(float('nan'))
                x.append(end)
                y.append(rate)
                previous = end
            rssi = rssi_by_run.get((direction_key, run.number))
            label = f'Run {run.number} (mean RSSI: {rssi:.1f} dBm)' if rssi is not None else f'Run {run.number} (RSSI: N/A)'
            if rssi is None:
                print(f'WARNING: {source.name}: run {run.number}: no RSSI samples for the transfer', file=sys.stderr)
            ax.plot(x, y, color=colors[index % len(colors)],
                    linestyle=['-', '-.', ':'][index // len(colors) % 3],
                    linewidth=1.3, marker='o', markersize=2.5, alpha=0.9, label=label)
        ax.axhline(mean, color='black', linestyle='--', linewidth=1,
                   label=f'Mean across runs: {mean:.2f} Mbit/s')
        band = settings['band'].lower().removesuffix('g')
        direction = 'PC → ESP' if settings['direction'].lower() == 'pc_to_esp' else 'ESP → PC'
        ax.set_title(f'{direction}\nIEEE 802.11{settings["protocol"].lower()} · {band} GHz · '
                     f'{settings["width"]} MHz', pad=12)
        ax.set_xlabel('Elapsed time (s)')
        ax.set_ylabel('Throughput (Mbit/s)')
        ax.set_xlim(0, max(run.intervals[-1][1] for run in runs))
        ax.set_ylim(bottom=0)
        ax.xaxis.set_major_locator(MaxNLocator(nbins=8))
        ax.grid(axis='y', color='0.88', linewidth=0.6)
        ax.set_axisbelow(True)
        ax.legend(loc='upper center', bbox_to_anchor=(0.5, -0.18),
                  ncol=min(2, len(runs) + 1), frameon=False)
        destination.mkdir(parents=True, exist_ok=True)
        for extension in formats:
            fig.savefig(destination / f'{source.stem}.{extension}', dpi=300,
                        bbox_inches='tight', facecolor='white')
        plt.close(fig)
    print(f'{source.name}: {len(runs)} runs, mean {mean:.2f} Mbit/s')
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--timestamp', required=True, nargs='+', metavar='MMDD_HHMMSS',
                        help='one folder timestamp, or an inclusive START END window')
    parser.add_argument('--input-dir', type=Path, default=ROOT / 'outputs')
    parser.add_argument('--output-dir', type=Path, default=ROOT / 'graphs')
    parser.add_argument('--formats', nargs='+', choices=['pdf', 'svg', 'png'], default=['png']) # 'pdf', 'svg', 'png'
    args = parser.parse_args()
    if len(args.timestamp) not in (1, 2):
        parser.error('--timestamp requires one timestamp or two timestamps: START END')
    if not all(re.fullmatch(r'\d{4}_\d{6}', stamp) for stamp in args.timestamp):
        parser.error('--timestamp must use MMDD_HHMMSS (e.g. 1121_194500)')
    start, end = args.timestamp[0], args.timestamp[-1]
    if start > end:
        parser.error('--timestamp START must not be after END')
    files = sorted(source
                   for folder in args.input_dir.glob('*')
                   if folder.is_dir() and re.fullmatch(r'\d{4}_\d{6}', folder.name)
                   and start <= folder.name <= end
                   for source in folder.glob('*.txt'))
    if not files:
        parser.error(f'no result text files found between {start} and {end} in {args.input_dir}')
    failures = 0
    for source in files:
        try:
            destination = args.output_dir / source.relative_to(args.input_dir).parent
            plot_file(source, destination, args.formats)
        except (ValueError, OSError) as exc:
            print(f'ERROR: {source.name}: {exc}', file=sys.stderr)
            failures += 1
    return 1 if failures else 0


if __name__ == '__main__':
    sys.exit(main())

"""Plot RTT repetitions using the iperf-automat publication style."""
import argparse
from pathlib import Path
import sys
from results import load_result, select_files

ROOT = Path(__file__).resolve().parent
COLORS = ['#0072B2', '#D55E00', '#009E73', '#CC79A7', '#E69F00', '#56B4E9']
STYLE = {'font.family': 'serif', 'font.serif': ['STIX Two Text', 'DejaVu Serif'],
         'font.size': 12, 'axes.titlesize': 12, 'axes.labelsize': 12,
         'legend.fontsize': 12, 'pdf.fonttype': 42, 'ps.fonttype': 42,
         'svg.fonttype': 'none', 'axes.spines.top': False, 'axes.spines.right': False}


def plot_file(source, destination, formats):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from matplotlib.ticker import MaxNLocator
    from rtt import summary

    setup, record, runs = load_result(source)
    plotted = [run for run in runs if run.samples]
    if not plotted:
        print(f'Skipping {Path(source).name}: no measured samples (incomplete setup/run)', file=sys.stderr)
        return False
    with plt.rc_context(STYLE):
        fig, ax = plt.subplots(figsize=(7.2, 4.5), layout='constrained')
        try:
            for index, run in enumerate(plotted):
                status = '' if run.complete else ' INCOMPLETE'
                median = summary(run.samples)['median_ms']
                ax.plot(range(1, len(run.samples) + 1), run.samples,
                        color=COLORS[index % len(COLORS)],
                        linestyle=['-', '-.', ':'][index // len(COLORS) % 3],
                        linewidth=0.5, marker='', alpha=.9,
                        label=f'RTT')
            pooled = [v for run in runs if run.complete for v in run.samples]
            if pooled:
                median = summary(pooled)['median_ms']
                ax.axhline(median, color='black', linestyle='--', linewidth=1,
                           label=f'Median: {median:.2f} ms')
            band = setup['band'].lower().removesuffix('g')
            incomplete = '\nIncomplete measurement' if record['status'] != 'complete' else ''
            ax.set_title(f'PC ↔ ESP TCP RTT\nIEEE 802.11{setup["protocol"]} · {band} GHz · '
                         f'{setup["width"]} MHz{incomplete}', pad=12)
            ax.set_xlabel('Measured sample')
            ax.set_ylabel('Time (ms)')
            ax.set_xlim(1, max(2, max(len(run.samples) for run in plotted)))
            ax.set_ylim(bottom=0)
            ax.xaxis.set_major_locator(MaxNLocator(nbins=8, integer=True))
            ax.grid(axis='y', color='0.88', linewidth=.6)
            ax.set_axisbelow(True)
            ax.legend(loc='upper center', bbox_to_anchor=(.5, -.18),
                      ncol=min(2, len(plotted) + bool(pooled)), frameon=False)
            destination = Path(destination)
            destination.mkdir(parents=True, exist_ok=True)
            for extension in formats:
                fig.savefig(destination / f'{Path(source).stem}.{extension}', dpi=300,
                            bbox_inches='tight', facecolor='white')
        finally:
            plt.close(fig)
    return True


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--timestamp', nargs='+', required=True, metavar='MMDD_HHMMSS')
    parser.add_argument('--input-dir', type=Path, default=ROOT / 'outputs')
    parser.add_argument('--output-dir', type=Path, default=ROOT / 'graphs')
    parser.add_argument('--formats', nargs='+', choices=['png', 'pdf', 'svg'], default=['png'])
    args = parser.parse_args(argv)
    try:
        files = select_files(args.input_dir, args.timestamp)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    if not files:
        parser.error('No RTT CSV files found in the selected time window')
    failures = 0
    for source in files:
        try:
            if plot_file(source, args.output_dir / source.parent.name, args.formats):
                print(f'Plotted {source.name}')
        except (ValueError, OSError, KeyError) as exc:
            print(f'ERROR: {source}: {exc}', file=sys.stderr)
            failures += 1
    return int(bool(failures))


if __name__ == '__main__':
    raise SystemExit(main())

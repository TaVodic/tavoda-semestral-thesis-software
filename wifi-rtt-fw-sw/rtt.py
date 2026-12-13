"""Persistent TCP echo RTT measurement; no plotting dependencies."""
import argparse
import csv
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import socket
import statistics
import time

ROOT = Path(__file__).resolve().parent


def measure(sock, message, timeout):
    start = time.perf_counter_ns()
    deadline = time.perf_counter() + timeout
    sock.settimeout(timeout)
    sock.sendall(message)
    reply = bytearray()
    while len(reply) < len(message):
        remaining = deadline - time.perf_counter()
        if remaining <= 0:
            raise TimeoutError("Exchange deadline exceeded")
        sock.settimeout(remaining)
        chunk = sock.recv(len(message) - len(reply))
        if not chunk:
            raise ConnectionError("Peer closed the connection")
        reply.extend(chunk)
    elapsed = (time.perf_counter_ns() - start) / 1_000_000
    if reply != message:
        raise ValueError("Echo does not match request")
    return elapsed


def summary(samples):
    if not samples:
        return {}
    ordered = sorted(samples)
    return {"median_ms": statistics.median(samples),
            "p95_ms": ordered[math.ceil(.95 * len(ordered)) - 1],
            "p99_ms": ordered[math.ceil(.99 * len(ordered)) - 1],
            "max_ms": max(samples)}


def result_path(base, extension):
    # with_suffix would truncate a prefix beginning with 2.4g.
    return Path(str(base) + extension)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', default='192.168.4.1')
    parser.add_argument('--port', type=int, default=3333)
    parser.add_argument('--size', type=int, default=64)
    parser.add_argument('--count', type=int, default=5000)
    parser.add_argument('--warmup', type=int, default=100)
    parser.add_argument('--gap-ms', type=float, default=10)
    parser.add_argument('--timeout', type=float, default=2)
    parser.add_argument('--repetitions', type=int, default=1)
    parser.add_argument('--label', default='')
    parser.add_argument('--notes', default='')
    parser.add_argument('--output-dir', type=Path, default=ROOT / 'outputs')
    parser.add_argument('--output-prefix', help='Basename without extension; existing files are never overwritten')
    args = parser.parse_args(argv)
    if not (args.size >= 4 and args.count > 0 and args.warmup >= 0 and args.repetitions > 0
            and args.count + args.warmup <= 2**32 and 1 <= args.port <= 65535
            and math.isfinite(args.gap_ms) and args.gap_ms >= 0
            and math.isfinite(args.timeout) and args.timeout > 0):
        parser.error('Require size >= 4, positive count/repetitions/timeout, warmup/gap >= 0 and valid port')
    if args.output_prefix and (Path(args.output_prefix).name != args.output_prefix
                               or any(c in args.output_prefix for c in '/\\:')):
        parser.error('--output-prefix must be a filename without a directory')
    args.output_dir.mkdir(parents=True, exist_ok=True)
    prefix = args.output_prefix or datetime.now().strftime('rtt_%m%d_%H%M%S_%f')
    base = args.output_dir / prefix
    for extension in ('.csv', '.json', '.txt'):
        if result_path(base, extension).exists():
            parser.error(f'Refusing to overwrite {result_path(base, extension)}')
    settings = {**vars(args), 'output_dir': str(args.output_dir)}
    record = {'settings': settings, 'started_utc': datetime.now(timezone.utc).isoformat(),
              'status': 'running', 'runs': [], 'percentile_method': 'nearest rank', 'tcp_nodelay': True}

    def save():
        result_path(base, '.json').write_text(json.dumps(record, indent=2) + '\n', encoding='utf-8')

    save()
    with result_path(base, '.csv').open('x', newline='', encoding='utf-8') as output, \
            result_path(base, '.txt').open('x', encoding='utf-8') as report:
        writer = csv.writer(output)
        writer.writerow(['repetition', 'sample', 'rtt_ms'])
        output.flush()
        for number in range(1, args.repetitions + 1):
            samples = []
            run = {'repetition': number, 'status': 'incomplete', 'error': None, 'warmup_completed': 0}
            record['runs'].append(run)
            save()
            phase = 'connect'
            print(f'[RTT] Repetition {number}/{args.repetitions}: connecting to {args.host}:{args.port}', flush=True)
            try:
                with socket.create_connection((args.host, args.port), timeout=args.timeout) as sock:
                    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    print(f'[RTT] Connected; warm-up {args.warmup} exchanges', flush=True)
                    last_progress = time.monotonic()
                    for i in range(args.warmup + args.count):
                        if i == args.warmup:
                            print(f'[RTT] Warm-up complete; measuring {args.count} exchanges', flush=True)
                        phase = 'warmup' if i < args.warmup else 'measurement'
                        message = i.to_bytes(4, 'big') + b'x' * (args.size - 4)
                        elapsed = measure(sock, message, args.timeout)
                        if i < args.warmup:
                            run['warmup_completed'] += 1
                        else:
                            samples.append(elapsed)
                            writer.writerow([number, len(samples), f'{elapsed:.9f}'])
                            output.flush()
                            if time.monotonic() - last_progress >= 5 or len(samples) == args.count:
                                print(f'[RTT] Repetition {number}: {len(samples)}/{args.count} measured exchanges', flush=True)
                                last_progress = time.monotonic()
                        if i + 1 < args.warmup + args.count:
                            time.sleep(args.gap_ms / 1000)
                run['status'] = 'complete'
            except (OSError, ValueError, KeyboardInterrupt) as exc:
                run['error'] = f'{type(exc).__name__}: {exc}'
            run.update(completed=len(samples), stopped_phase=phase, statistics=summary(samples))
            lines = [f'\n=== Repetition {number}/{args.repetitions} ===', f"Status: {run['status']}",
                     f'Completed: {len(samples)}/{args.count}',
                     *[f'{name}: {value:.6f}' for name, value in run['statistics'].items()]]
            if run['error']:
                lines.append(f"Error: {run['error']}")
            report.write('\n'.join(lines) + '\n')
            report.flush()
            print('\n'.join(lines), flush=True)
            save()
            if run['status'] != 'complete':
                break
    complete = len(record['runs']) == args.repetitions and all(r['status'] == 'complete' for r in record['runs'])
    record.update(status='complete' if complete else 'incomplete', finished_utc=datetime.now(timezone.utc).isoformat())
    save()
    print(f'Results: {base}.*')
    return 0 if complete else 1


if __name__ == '__main__':
    raise SystemExit(main())

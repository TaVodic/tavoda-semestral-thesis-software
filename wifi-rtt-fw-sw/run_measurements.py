"""Edit the shared settings, then run: python run_measurements.py."""
import argparse
from datetime import datetime
import json
import ipaddress
import math
from pathlib import Path
import shutil
import subprocess
import sys
import time
import tempfile
import threading

from esp_console import Console
from rtt import result_path

ROOT = Path(__file__).resolve().parent

# Shared by every configuration and repetition in this bundle.
REPETITIONS = 1
SIZE = 64
COUNT = 10000
WARMUP = 100
GAP_MS = 10
TIMEOUT = 2
COM_PORT = 'COM25'
BAUD = 115200
SSID = 'IDAC-RTT'
PASSWORD = 'idac-rtt-test'
INTERFACE = ''  # Auto-detect a single Windows wireless adapter.
ESP_IP = '192.168.4.1'
TCP_PORT = 3333
SETTLE_SECONDS = 0
GRAPHS = True
FORMATS = ['png']  # Also accepts pdf and svg.
NOTES = ''
OUTPUT_DIR = ROOT / 'outputs'
GRAPH_DIR = ROOT / 'graphs'

TESTS = [
    #('5G', 'n', 20),
    #('5G', 'n', 40),
    #('5G', 'ax', 20),
    ('2.4G', 'n', 20),
    ('2.4G', 'n', 40),
    ('2.4G', 'ax', 20),
]



def log(message):
    print(f'[{datetime.now():%H:%M:%S}] {message}', flush=True)


def run_wifi(command):
    # stdout remains machine-readable JSON; stderr is streamed live.
    with tempfile.TemporaryFile(mode='w+', encoding='utf-8') as output:
        process = subprocess.Popen(command, stdout=output, stderr=subprocess.PIPE,
                                   text=True, stdin=subprocess.DEVNULL)
        errors = []
        def read_errors():
            for line in process.stderr:
                errors.append(line)
                print(line, end='', flush=True)
        reader = threading.Thread(target=read_errors, daemon=True)
        reader.start()
        try:
            try:
                code = process.wait(timeout=90)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
                raise TimeoutError('Windows Wi-Fi helper timed out after 90 seconds')
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
            reader.join(timeout=5)
            process.stderr.close()
        output.seek(0)
        return subprocess.CompletedProcess(command, code, output.read(), ''.join(errors))


def rtt_command(band, protocol, width, folder):
    label = f'{band}_{protocol}_{width}'
    prefix = f'{band.lower()}_{protocol}_{width}MHz_rtt'
    return [sys.executable, str(ROOT / 'rtt.py'), '--host', ESP_IP, '--port', str(TCP_PORT),
            '--size', str(SIZE), '--count', str(COUNT), '--warmup', str(WARMUP),
            '--gap-ms', str(GAP_MS), '--timeout', str(TIMEOUT),
            '--repetitions', str(REPETITIONS), '--label', label, '--notes', NOTES,
            '--output-dir', str(folder), '--output-prefix', prefix]


def run(dry_run=False):
    allowed = {('5G', 'n', 20), ('5G', 'n', 40), ('5G', 'ax', 20),
               ('2.4G', 'n', 20), ('2.4G', 'n', 40), ('2.4G', 'ax', 20)}
    if not TESTS or len(set(TESTS)) != len(TESTS) or any(t not in allowed for t in TESTS):
        raise ValueError('TESTS must contain distinct supported profiles')
    if (not math.isfinite(GAP_MS) or not math.isfinite(TIMEOUT) or not math.isfinite(SETTLE_SECONDS)
            or COUNT + WARMUP > 2**32 or REPETITIONS < 1 or SIZE < 4 or COUNT < 1 or WARMUP < 0 or GAP_MS < 0
            or TIMEOUT <= 0 or SETTLE_SECONDS < 0 or not 1 <= TCP_PORT <= 65535):
        raise ValueError('Invalid shared measurement settings')
    stamp = datetime.now().strftime('%m%d_%H%M%S')
    folder = OUTPUT_DIR / stamp
    graph_command = [sys.executable, str(ROOT / 'plot_results.py'), '--timestamp', stamp,
                     '--input-dir', str(OUTPUT_DIR), '--output-dir', str(GRAPH_DIR), '--formats', *FORMATS]
    if dry_run:
        for band, protocol, width in TESTS:
            print(f'ESP > wifi {band}_{protocol}_{width}; verify AP READY and wifi status')
            print(f'Reconnect Windows Wi-Fi to {SSID!r}; settle {SETTLE_SECONDS} s')
            print(subprocess.list2cmdline(rtt_command(band, protocol, width, folder)))
        if GRAPHS:
            print(subprocess.list2cmdline(graph_command))
        return 0
    if sys.platform != 'win32':
        raise RuntimeError('Automatic Wi-Fi connection requires Windows')
    shell = shutil.which('powershell.exe') or shutil.which('pwsh')
    if not shell:
        raise RuntimeError('PowerShell is required')
    # Fail before changing ESP/network settings if required packages are missing.
    import serial  # noqa: F401
    if GRAPHS:
        import matplotlib  # noqa: F401
    folder.mkdir(parents=True, exist_ok=False)
    manifest = {'timestamp': stamp, 'status': 'running', 'tests': [],
                'settings': {'repetitions': REPETITIONS, 'size': SIZE, 'count': COUNT,
                             'warmup': WARMUP, 'gap_ms': GAP_MS, 'timeout': TIMEOUT,
                             'port': COM_PORT, 'ssid': SSID, 'esp_ip': ESP_IP,
                             'tcp_port': TCP_PORT, 'settle_seconds': SETTLE_SECONDS, 'notes': NOTES}}

    def save():
        (folder / 'bundle_manifest.json').write_text(json.dumps(manifest, indent=2) + '\n', encoding='utf-8')

    save()
    code = 0
    log(f'Bundle {stamp}: {len(TESTS)} configurations, {REPETITIONS} repetitions each')
    log(f'RTT settings: {SIZE} bytes, {WARMUP} warm-up, {COUNT} samples, gap {GAP_MS} ms, timeout {TIMEOUT} s')
    log(f'Results directory: {folder}')
    try:
        for band, protocol, width in TESTS:
            label = f'{band}_{protocol}_{width}'
            log(f'Configuration {len(manifest["tests"]) + 1}/{len(TESTS)}: {label}')
            prefix = f'{band.lower()}_{protocol}_{width}MHz'
            record = {'label': label, 'prefix': prefix, 'status': 'configuring'}
            manifest['tests'].append(record)
            save()
            console = None
            with (folder / f'{prefix}_serial.log').open('x', encoding='utf-8') as serial_log:
                try:
                    print(f'[Serial] Opening {COM_PORT} at {BAUD} baud', flush=True)
                    console = Console(COM_PORT, BAUD, serial_log)
                    console.synchronize()
                    address = console.select(label)
                    if address != ESP_IP:
                        raise RuntimeError(f'ESP reports {address}, expected ESP_IP={ESP_IP}')
                    command = [shell, '-NoProfile', '-NonInteractive', '-File', str(ROOT / 'connect_wifi.ps1'),
                               '-Ssid', SSID, '-Password', PASSWORD, '-EspAddress', ESP_IP]
                    if INTERFACE:
                        command += ['-InterfaceName', INTERFACE]
                    log(f'Connecting Windows Wi-Fi to {SSID!r}; waiting for association, DHCP and ESP reachability')
                    connected = run_wifi(command)
                    (folder / f'{prefix}_wifi.txt').write_text(connected.stdout + connected.stderr, encoding='utf-8')
                    if connected.returncode:
                        raise RuntimeError(f'Wi-Fi connection failed: {connected.stdout}\n{connected.stderr}')
                    record['wifi'] = json.loads(connected.stdout)
                    addresses = record['wifi']['Addresses']
                    if isinstance(addresses, dict):
                        addresses = [addresses]
                    if not any(ipaddress.ip_address(ESP_IP) in ipaddress.ip_network(
                            f"{entry['IPAddress']}/{entry['PrefixLength']}", strict=False) for entry in addresses):
                        raise RuntimeError('The connected Wi-Fi adapter has no IPv4 address on the ESP subnet')
                    log(f'{label}: Wi-Fi ready; settling for {SETTLE_SECONDS} s')
                    time.sleep(SETTLE_SECONDS)
                    record['status'] = 'measuring'
                    save()
                    log(f'Starting RTT collection for {label}')
                    result = subprocess.run(rtt_command(band, protocol, width, folder))
                    if result.returncode:
                        raise RuntimeError(f'RTT measurement stopped with exit code {result.returncode}')
                    if console.error:
                        raise RuntimeError(f'Serial reader failed: {console.error}')
                    record['status'] = 'complete'
                    log(f'Completed {label}')
                except BaseException as exc:
                    record.update(status='incomplete', error=f'{type(exc).__name__}: {exc}')
                    # Record a setup failure even when no RTT process was started.
                    base = folder / f'{prefix}_rtt'
                    if not result_path(base, '.csv').exists():
                        result_path(base, '.csv').write_text('repetition,sample,rtt_ms\n', encoding='utf-8')
                        result_path(base, '.json').write_text(json.dumps({
                            'status': 'incomplete', 'setup_error': record['error'], 'runs': [],
                            'settings': {'repetitions': REPETITIONS, 'count': COUNT}}, indent=2), encoding='utf-8')
                    raise
                finally:
                    if console:
                        console.close()
                    save()
        manifest['status'] = 'complete'
    except (Exception, KeyboardInterrupt) as exc:
        code = 130 if isinstance(exc, KeyboardInterrupt) else 1
        manifest.update(status='incomplete', error=f'{type(exc).__name__}: {exc}')
        print(f'Bundle stopped: {exc}', file=sys.stderr)
    finally:
        save()
        if GRAPHS:
            log('Generating RTT graphs...')
            plotted = subprocess.run(graph_command)
            if plotted.returncode and code == 0:
                code = 1
                manifest['graph_error'] = f'plot_results.py exited {plotted.returncode}'
                save()
    print(f'Results: {folder}\nGraphs: {GRAPH_DIR / stamp}', flush=True)
    return code


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dry-run', action='store_true', help='Show commands without serial/network/file changes')
    args = parser.parse_args(argv)
    return run(args.dry_run)


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (Exception, KeyboardInterrupt) as exc:
        print(f'ERROR: {exc}', file=sys.stderr)
        raise SystemExit(1)

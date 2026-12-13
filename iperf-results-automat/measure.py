"""Run repeated, bidirectional ESP-IDF iperf2 measurements from Windows."""
from __future__ import annotations

import argparse
from datetime import datetime
import ipaddress
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parent
ANSI_CSI = re.compile(r'\x1b\[[0-?]*[ -/]*[@-~]')
DEFAULT_PROMPT = r'(?:esp>|iperf>|[A-Za-z0-9_-]+>)\s*(?=$|[IWEVD] \(\d+\)|\[\s*(?:\d+|ID)\])'


def console_text(response):
    """Remove terminal instructions/padding without removing line boundaries."""
    response = ANSI_CSI.sub('', response)
    return re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]', '', response)


def positive(value):
    value = int(value)
    if value < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return value


def arguments():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--band', required=True, type=str.lower, choices=['5g', '2.4g'])
    p.add_argument('--protocol', required=True, type=str.lower, choices=['n', 'ax'])
    p.add_argument('--width', required=True, type=int, choices=[20, 40], help='MHz')
    p.add_argument('--repetitions', type=positive, default=1)
    p.add_argument('--time', type=positive, default=3, help='seconds per direction')
    p.add_argument('--port', default='COM25', help='ESP serial port')
    p.add_argument('--baud', type=positive, default=115200)
    p.add_argument('--esp-ip', type=ipaddress.IPv4Address, default=ipaddress.IPv4Address('192.168.4.1'))
    p.add_argument('--pc-ip', type=ipaddress.IPv4Address, help='override automatically detected PC Wi-Fi IPv4 address')
    p.add_argument('--ssid', default='ESP_D79099', help='open ESP AP network')
    p.add_argument('--interface', default='', help='Windows wireless interface name (default: auto-detect)')
    p.add_argument('--skip-wifi-connect', action='store_true', help='use existing Wi-Fi connection; requires --pc-ip')
    p.add_argument('--iperf', default=r'C:\Program Files\iperf\iperf.exe', help='iperf2 executable path or name')
    p.add_argument('--iperf-port', type=positive, default=5001)
    p.add_argument('--output-dir', type=Path, default=ROOT / 'outputs')
    p.add_argument('--graphs', action='store_true', help='run plot_results.py for this measurement after completion')
    p.add_argument('--setup-script', type=Path, action='append', default=[], help='PowerShell script run after ESP setup; repeatable')
    p.add_argument('--esp-command', action='append', default=[], help='extra ESP setup command; repeatable')
    p.add_argument('--prompt', default=DEFAULT_PROMPT, help='console prompt regex')
    p.add_argument('--command-timeout', type=positive, default=10)
    p.add_argument('--dry-run', action='store_true', help='print commands without serial, network, or file changes')
    a = p.parse_args()
    if a.skip_wifi_connect and not a.pc_ip:
        p.error('--skip-wifi-connect requires --pc-ip')
    if a.iperf_port > 65535:
        p.error('--iperf-port must be <= 65535')
    try:
        re.compile(a.prompt)
    except re.error as exc:
        p.error(f'invalid --prompt: {exc}')
    return a


class Console:
    def __init__(self, args, log):
        import serial
        self.serial = serial.Serial()
        self.serial.port, self.serial.baudrate = args.port, args.baud
        self.serial.timeout = 0.1
        self.serial.write_timeout = args.command_timeout
        self.serial.dtr = self.serial.rts = False
        self.serial.open()
        self.log = log
        self.buffer = ''
        self.lock = threading.Lock()
        self.write_lock = threading.Lock()
        self.stop = threading.Event()
        self.error = None
        self.last_received = time.monotonic()
        self.prompt = re.compile(args.prompt, re.MULTILINE)
        self.timeout = args.command_timeout
        self.thread = threading.Thread(target=self.read, daemon=True)
        self.thread.start()

    def read(self):
        query_tail = b''
        try:
            while not self.stop.is_set():
                data = self.serial.read(self.serial.in_waiting or 1)
                if data:
                    # ESP-IDF's linenoise console probes the terminal with DSR.
                    # Handle queries even when the serial read splits the escape sequence.
                    pending = query_tail + data
                    for _ in range(pending.count(b'\x1b[6n')):
                        self.write(b'\x1b[1;80R')
                    query_tail = pending[-3:]
                    text = data.decode('utf-8', errors='replace')
                    self.log.write(text)
                    self.log.flush()
                    with self.lock:
                        self.buffer += text
                        self.last_received = time.monotonic()
        except Exception as exc:
            self.error = exc

    def write(self, data):
        with self.write_lock:
            self.serial.write(data)

    def synchronize(self):
        print(f'Synchronizing ESP console on {self.serial.port}...', flush=True)
        # A previous serial session may have closed while linenoise was waiting
        # for a cursor report. In that state Enter alone is silently consumed.
        self.write(b'\x1b[1;1R')
        time.sleep(0.3)
        # Clear any partially entered line, including an unsolicited report on
        # a console that was already ready, before requesting a fresh prompt.
        self.write(b'\x15')
        # A ready/dumb console may interpret the recovery cursor reply as an
        # unknown command. This newline only synchronizes input: require a
        # fresh prompt, but do not validate discarded startup input as a command.
        self.command('', check=False)

    def command(self, command, check=True):
        print(f'ESP > {command}', flush=True)
        with self.lock:
            start = len(self.buffer)
        # linenoise uses LF as ENTER; CR handling depends on firmware UART setup.
        self.write((command + '\n').encode())
        end = time.monotonic() + self.timeout
        while time.monotonic() < end:
            if self.error:
                raise RuntimeError(f'Serial reader failed: {self.error}')
            with self.lock:
                response = self.buffer[start:]
            clean = console_text(response)
            if self.prompt.search(clean) and time.monotonic() - self.last_received >= 0.2:
                # This specific background warning is asynchronous and may
                # arrive during shutdown, startup, or the next command. It is
                # not a command result. Preserve it in the response/serial log.
                error_response = re.sub(
                    r'(?m)^[ \t\r]*(?:[A-Za-z0-9_-]+>[ \t]*)?W\s+\(\d+\)\s+'
                    r'RSSI:\s*Read failed:\s*ESP_ERR_WIFI_MODE\b[^\r\n]*', '', clean)
                if check and re.search(
                    r'(?im)(ESP_ERR_|^\s*E\s+\(\d+\)|'
                    r'^\s*(?:error|failed|invalid|unknown command|unrecognized|command not found)\b|'
                    r'DONE\.[^\r\n]*,\s*(?:FAIL|ERROR)\b)', error_response):
                    raise RuntimeError(f'ESP rejected {command!r}:\n{clean}')
                if (check and command.strip().startswith('wifi_mode ')
                        and 'DONE.SET_WIFI_MODE,OK' not in clean):
                    raise RuntimeError(f'ESP rejected {command!r}: no successful mode acknowledgment:\n{clean}')
                return clean
            time.sleep(0.05)
        detail = repr(console_text(response)[-500:]) if response else '(no serial data received)'
        raise TimeoutError(f'No ESP prompt after {command!r} on {self.serial.port}; '
                           f'last response: {detail}. Check --prompt, --baud, and the serial log')

    def close(self):
        self.stop.set()
        self.thread.join(timeout=2)
        self.serial.close()


def setup_commands(a):
    # The CLI accepts the human-readable 2.4G; ESP firmware calls it 2g.
    band = '2g' if a.band == '2.4g' else a.band
    return ['wifi_mode ap', f'wifi_band {band}',
            f'wifi_protocol --{band} {a.protocol} -i ap',
            f'wifi_bandwidth --{band} {a.width} -i ap', *a.esp_command,
            # Apply the new settings to a fresh AP instance. Existing
            # associations can otherwise retain stale state after n/ax changes.
            'wifi_mode null', 'wifi_mode ap']


def ps_command(shell, a, mode, output):
    command = [shell, '-NoProfile', '-NonInteractive', '-File', str(ROOT / 'run_iperf.ps1'),
               '-IperfPath', a.iperf, '-Mode', mode, '-Duration', str(a.time),
               '-Port', str(a.iperf_port), '-OutputFile', str(output), '-BindAddress', str(a.pc_ip)]
    if mode == 'client':
        command += ['-ServerAddress', str(a.esp_ip)]
    return command


def append_result(output, raw_output, repetition, total, status, error=None):
    """Preserve each iperf -o result in one file per direction, including failures."""
    with output.open('ab') as destination:
        destination.write(f'\n=== Repetition {repetition}/{total} ===\n'.encode('utf-8'))
        if raw_output.exists():
            with raw_output.open('rb') as source:
                shutil.copyfileobj(source, destination)
        destination.write(f'\nStatus: {status}\n'.encode('utf-8'))
        if error:
            destination.write(f'Error: {error}\n'.encode('utf-8'))


def has_final_report(output, duration):
    if not output.exists():
        return False
    text = output.read_text(encoding='utf-8', errors='replace')
    rows = re.findall(r'(?m)^\s*\[\s*\d+\]\s*(\d+(?:\.\d+)?)\s*-\s*'
                      r'(\d+(?:\.\d+)?)\s+sec\s+\S+\s+\S+\s+\S+\s+[KMGT]?bits/sec', text)
    # A cumulative row spanning the requested time follows the interval rows.
    # Two rows also distinguish the summary from a one-second interval test.
    return (len(rows) >= 2 and float(rows[-1][0]) <= 0.01
            and float(rows[-1][1]) >= duration - 0.25)


def stop_process(process):
    if process.poll() is None:
        result = subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'], capture_output=True, text=True)
        if result.returncode and process.poll() is None:
            raise RuntimeError(f'Unable to stop Windows iperf process: {result.stderr or result.stdout}')
        process.wait(timeout=10)


def wait_for_iperf(process, output, duration, server=False):
    deadline = time.monotonic() + duration + 30
    while time.monotonic() < deadline:
        try:
            code = process.wait(timeout=0.25)
        except subprocess.TimeoutExpired:
            if server and has_final_report(output, duration):
                # Some Windows iperf2 builds keep listening after the final
                # report, even with -t. Stop only our process tree at that point.
                stop_process(process)
                return 0
            continue
        if server and code == 0 and not has_final_report(output, duration):
            raise RuntimeError('Windows iperf server exited without a complete transfer report')
        return code
    role = 'server' if server else 'client'
    raise TimeoutError(f'Windows iperf {role} did not complete the {duration}-second test '
                       f'within {duration + 30} seconds; partial results were saved')


def run(a):
    shell = shutil.which('powershell.exe') or shutil.which('pwsh')
    if not shell:
        raise RuntimeError('PowerShell was not found')
    stamp = datetime.now().strftime('%m%d_%H%M%S')
    prefix = f'{a.band}_{a.protocol}_{a.width}MHz'
    run_dir = a.output_dir.resolve() / stamp
    graph_command = [sys.executable, str(ROOT / 'plot_results.py'),
                     '--timestamp', stamp, '--input-dir', str(run_dir.parent),
                     '--output-dir', str(ROOT / 'graphs')]
    if a.dry_run:
        for command in setup_commands(a):
            print('ESP >', command)
        for script in a.setup_script:
            print('PowerShell setup:', script.resolve())
        if not a.skip_wifi_connect:
            print(f'Connect open Wi-Fi {a.ssid!r} on {a.interface or "auto-detected adapter"}; detect PC IP')
        if not a.pc_ip:
            a.pc_ip = '<detected-PC-IP>'
        print('Wait 15 seconds for Wi-Fi to settle (no test traffic), once before repetition 1')
        for repetition in range(1, a.repetitions + 1):
            for direction, mode in [('pc_to_esp', 'client'), ('esp_to_pc', 'server')]:
                output = run_dir / f'{prefix}_{direction}.txt'
                print(f'Repetition {repetition}/{a.repetitions}: append iperf result to {output}')
                raw_output = run_dir / '.iperf_temporary' / 'iperf.txt'
                print(subprocess.list2cmdline(ps_command(shell, a, mode, raw_output)))
                print('ESP >', f'iperf -s -p {a.iperf_port} -t {a.time + 10}' if mode == 'client' else
                      f'iperf -c {a.pc_ip} -p {a.iperf_port} -t {a.time}')
        if a.graphs:
            print(subprocess.list2cmdline(graph_command))
        return
    executable = shutil.which(a.iperf)
    if not executable:
        raise RuntimeError(f'iperf2 executable not found: {a.iperf}')
    a.iperf = executable
    for script in a.setup_script:
        if not script.is_file():
            raise FileNotFoundError(script)
    # Never merge distinct invocations if they happen to start in the same second.
    run_dir.mkdir(parents=True, exist_ok=False)
    a.output_dir = run_dir
    metadata = a.output_dir / f'{prefix}_manifest.json'
    manifest = {'settings': {k: str(v) if isinstance(v, (Path, ipaddress.IPv4Address)) else v
                             for k, v in vars(a).items() if k != 'setup_script'},
                'setup_scripts': [str(p.resolve()) for p in a.setup_script], 'tests': [], 'status': 'running'}
    def save():
        metadata.write_text(json.dumps(manifest, indent=2), encoding='utf-8')
    save()
    console = None
    try:
        with (a.output_dir / f'{prefix}_serial.log').open('w', encoding='utf-8') as log:
            try:
                console = Console(a, log)
                console.synchronize()
                for command in setup_commands(a):
                    console.command(command)
                for script in a.setup_script:
                    subprocess.run([shell, '-NoProfile', '-NonInteractive', '-File', str(script.resolve())], check=True, timeout=120)
                if not a.skip_wifi_connect:
                    wifi_command = [shell, '-NoProfile', '-NonInteractive', '-File',
                        str(ROOT / 'connect_wifi.ps1'), '-Ssid', a.ssid, '-EspAddress', str(a.esp_ip)]
                    if a.interface:
                        wifi_command += ['-InterfaceName', a.interface]
                    connected = subprocess.run(wifi_command, capture_output=True, text=True, timeout=75)
                    check_wifi_result(connected)
                    candidates = json.loads(connected.stdout)
                    candidates = candidates if isinstance(candidates, list) else [candidates]
                    addresses = [entry['IPAddress'] for entry in candidates
                                 if a.esp_ip in ipaddress.ip_network(f"{entry['IPAddress']}/{entry['PrefixLength']}", strict=False)]
                    if not addresses:
                        raise RuntimeError('No PC Wi-Fi address on the ESP subnet; check DHCP or --esp-ip')
                    if not a.pc_ip:
                        a.pc_ip = ipaddress.IPv4Address(addresses[0])
                    elif str(a.pc_ip) not in addresses:
                        raise RuntimeError('--pc-ip does not match the connected Wi-Fi adapter')
                    print(f'Connected to {a.ssid}; PC address: {a.pc_ip}', flush=True)
                    manifest['settings']['pc_ip'] = str(a.pc_ip)
                    save()
                print('Waiting 15 seconds for Wi-Fi to settle before repetition 1 (no test traffic)...', flush=True)
                time.sleep(15)
                for repetition in range(1, a.repetitions + 1):
                    for direction, mode in [('pc_to_esp', 'client'), ('esp_to_pc', 'server')]:
                        output = a.output_dir / f'{prefix}_{direction}.txt'
                        record = {'repetition': repetition, 'direction': direction, 'output': str(output), 'status': 'running'}
                        manifest['tests'].append(record)
                        save()
                        print(f'Running {direction}, repetition {repetition}/{a.repetitions}', flush=True)
                        process = None
                        scratch = tempfile.TemporaryDirectory(prefix='.iperf_', dir=a.output_dir)
                        raw_output = Path(scratch.name) / 'iperf.txt'
                        try:
                            if mode == 'client':
                                console.command(f'iperf -s -p {a.iperf_port} -t {a.time + 10}')
                                time.sleep(1)
                            process = subprocess.Popen(ps_command(shell, a, mode, raw_output))
                            if mode == 'server':
                                time.sleep(2)
                                if process.poll() is not None:
                                    raise RuntimeError('Windows iperf server exited before ESP client started')
                                console.command(f'iperf -c {a.pc_ip} -p {a.iperf_port} -t {a.time}')
                            code = wait_for_iperf(process, raw_output, a.time, server=(mode == 'server'))
                            if code:
                                raise RuntimeError(f'Windows iperf exited with code {code}')
                            if not raw_output.exists() or not raw_output.stat().st_size:
                                raise RuntimeError(f'iperf produced no output for repetition {repetition} ({direction})')
                            if console.error:
                                raise RuntimeError(f'Serial reader failed: {console.error}')
                            record['status'] = 'completed'
                        except BaseException as exc:
                            record.update(status='failed', error=str(exc))
                            raise
                        finally:
                            if process is not None:
                                stop_process(process)
                            try:
                                append_result(output, raw_output, repetition, a.repetitions,
                                              record['status'], record.get('error'))
                            finally:
                                scratch.cleanup()
                                save()
                                console.command('iperf --abort', check=False)
                        time.sleep(1)
            finally:
                if console:
                    console.close()
        manifest['status'] = 'completed'
    except BaseException as exc:
        manifest.update(status='failed', error=str(exc))
        raise
    finally:
        save()
    print(f'Completed. Results: {a.output_dir}\nManifest: {metadata}')
    if a.graphs:
        print(f'Generating graphs for {stamp}...', flush=True)
        try:
            subprocess.run(graph_command, check=True)
        except subprocess.CalledProcessError as exc:
            raise RuntimeError(f'Measurements saved, but graph generation failed (exit code {exc.returncode}). '
                               'See plot_results.py output above.') from exc

def check_wifi_result(result):
    if result.returncode:
        detail = '\n'.join(part.strip() for part in (result.stdout, result.stderr) if part and part.strip())
        raise RuntimeError(f'Windows Wi-Fi connection failed:\n{detail or "No diagnostic output received"}')


if __name__ == '__main__':
    try:
        run(arguments())
    except KeyboardInterrupt:
        print('Measurement interrupted.', file=sys.stderr)
        sys.exit(130)
    except Exception as exc:
        print(f'ERROR: {exc}', file=sys.stderr)
        sys.exit(1)

"""Serial control for the RTT firmware's wifi <label> command."""
import re
import threading
import time

ANSI = re.compile(r'\x1b\[[0-?]*[ -/]*[@-~]')
# ESP-IDF logs can immediately follow a prompt on the same line.
PROMPT = r'(?:^|[\r\n])rtt>[ \t]*(?=$|[\r\n]|[IWEVD] \(\d+\))'


def clean(text):
    return re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]', '', ANSI.sub('', text))


class Console:
    def __init__(self, port, baud, log):
        import serial
        self.serial = serial.Serial()
        self.serial.port, self.serial.baudrate = port, baud
        self.serial.timeout, self.serial.write_timeout = .1, 5
        self.serial.dtr = self.serial.rts = False
        self.serial.open()
        self.log = log
        self.buffer = ''
        self.lock = threading.Lock()
        self.write_lock = threading.Lock()
        self.stop = threading.Event()
        self.error = None
        self.thread = threading.Thread(target=self.read, daemon=True)
        self.thread.start()

    def write(self, value):
        with self.write_lock:
            self.serial.write(value)

    def read(self):
        tail = b''
        try:
            while not self.stop.is_set():
                data = self.serial.read(self.serial.in_waiting or 1)
                if not data:
                    continue
                pending = tail + data
                for _ in range(pending.count(b'\x1b[6n')):
                    self.write(b'\x1b[1;80R')
                tail = pending[-3:]
                text = data.decode('utf-8', errors='replace')
                self.log.write(text)
                self.log.flush()
                with self.lock:
                    self.buffer += text
        except Exception as exc:
            self.error = exc

    def mark(self):
        with self.lock:
            return len(self.buffer)

    def wait(self, pattern, start, timeout=30):
        deadline = time.monotonic() + timeout
        response = ''
        while time.monotonic() < deadline:
            if self.error:
                raise RuntimeError(f'Serial reader failed: {self.error}')
            with self.lock:
                response = clean(self.buffer[start:])
            if re.search(r'(?im)(Rejected:|Could not save profile:|AP setup failed|abort\(\)|Guru Meditation)', response):
                raise RuntimeError(f'ESP configuration failed:\n{response[-2000:]}')
            match = re.search(pattern, response, re.MULTILINE)
            if match:
                return match
            time.sleep(.05)
        raise TimeoutError(f'ESP response timed out; last output: {response[-1500:]!r}')

    def synchronize(self):
        print('[Serial] Synchronizing console; waiting for rtt> prompt...', flush=True)
        self.write(b'\x1b[1;1R')
        time.sleep(.3)
        self.write(b'\x15')
        start = self.mark()
        self.write(b'\n')
        self.wait(PROMPT, start, 15)
        print('[Serial] Console ready', flush=True)

    def select(self, label):
        print(f'[Serial] ESP > wifi {label}', flush=True)
        start = self.mark()
        self.write(f'wifi {label}\n'.encode())
        self.wait(rf'Saved {re.escape(label)}\. Restarting;', start)
        print('[Serial] Profile saved; waiting for ESP reboot and AP READY...', flush=True)
        match = self.wait(rf'AP READY profile={re.escape(label)} SSID=\S+ IP=(\d+\.\d+\.\d+\.\d+)(?=[ \r\n])', start)
        print(f'[Serial] AP READY: {label}, IP {match[1]}', flush=True)
        self.wait(PROMPT, start)
        status_start = self.mark()
        self.write(b'wifi status\n')
        self.wait(rf'Profile: {re.escape(label)}; AP ready', status_start)
        print(f'[Serial] Verified profile {label}; AP ready', flush=True)
        return match[1]

    def close(self):
        self.stop.set()
        self.thread.join(timeout=2)
        self.serial.close()

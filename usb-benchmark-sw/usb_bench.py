"""Measure USB CDC payload throughput and application round-trip latency.

main() opens the COM port and selects tests. throughput() streams a known byte
pattern in one direction; latency() sends a payload and waits for its echo.
The helpers below implement the S3B2 binary protocol shared by both devices.
They only need a transport with read(), write(), and finite timeouts, allowing
the protocol to be reused with a future custom USB bulk transport.
"""
import argparse
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import platform
import statistics
import struct
import sys
import time

# Reading guide for a first pass through this file:
#   main()       -> choose the test and open the PC's COM port.
#   throughput() -> transfer many bytes and calculate bytes per second.
#   latency()    -> send a small request and measure time until its echo returns.
#   read_exact()/write_all() -> handle the stream one fragment at a time.
# "Upload" and "download" are named from the PC's point of view.
# Variables called port refer to the open pyserial connection. size/chunk/offset
# are byte counts. b"..." is raw bytes; "..." is Python text.
# Returned dictionaries package named results; raise reports a failed operation.

# Binary header layout: < = little-endian, 4s = four literal bytes,
# III = three unsigned 32-bit integers. Total size: 4 + 3*4 = 16 bytes.
# Request fields: magic, operation, duration_ms/payload_bytes, chunk_bytes/exchanges.
# Status fields: magic, operation, 64-bit completed byte count, 64-bit error count.
HEADER = struct.Struct("<4sIII")
STATUS = struct.Struct("<4sIQQ")  # READY/DONE: 64-bit payload/error counts.
LENGTH = struct.Struct("<I")        # Throughput frame payload length; zero ends stream.
MAX_DURATION_MS = 3_600_000
# Repeating 0..255 pattern. 17 repetitions cover a 4096-byte slice even when
# it starts at offset 255. Prepare once instead of generating bytes while timing.
PATTERN = bytes(range(256)) * 17


class ProtocolError(ValueError):
    """A framing failure with evidence retained in the JSON report."""
    def __init__(self, message, details):
        super().__init__(message)
        self.details = details


def pattern(offset, size):
    """Return up to 4096 expected bytes starting at an absolute payload offset."""
    # Modulo wraps the starting value: offset 258 starts with bytes 2, 3, 4, ...
    # sequence[start:end] is a slice: start is included, end is excluded.
    start = offset % 256
    end = start + size
    return PATTERN[start:end]


def read_exact(port, size):
    """Collect exactly size bytes, or fail when a read makes no progress."""
    # CDC is a byte stream: one write need not arrive as one matching read.
    # bytearray is mutable, so incoming fragments can be appended efficiently.
    result = bytearray()
    while len(result) < size:
        part = port.read(size - len(result))
        # Only ask for the missing bytes; len(result) counts what we have so far.
        if not part:
            # With our configured serial timeout, an empty read means a stall.
            raise TimeoutError(f"Read stalled after {len(result)}/{size} bytes; reset board before retrying")
        result.extend(part)
    # Return immutable bytes, convenient for comparing an echo with its request.
    return bytes(result)


def write_all(port, data):
    """Keep writing until the transport has accepted the entire buffer."""
    # A memoryview lets us advance through data without copying each remainder.
    # A successful write means the host driver accepted the bytes.
    view = memoryview(data)
    while view:
        n = port.write(view)
        if not n:
            raise TimeoutError("Write stalled; reset board before retrying")
        view = view[n:]
        # Drop the n bytes already accepted. An empty view ends the while loop.


def command(port, op, size, chunk):
    """Encode and send a command: 1 = upload, 2 = download, 3 = echo."""
    write_all(port, HEADER.pack(b"S3B2", op, size, chunk))


def response(port, op, size):
    """Check a READY (size=0) or DONE (size=payload length) response."""
    # unpack() converts the 24 wire bytes back into Python values.
    raw_status = read_exact(port, STATUS.size)
    magic, actual_op, count, errors = STATUS.unpack(raw_status)
    if (magic, actual_op, count) != (b"S3R2", op, size):
        # Compare all three values together so an old or unrelated reply is rejected.
        details = {"phase": "ready" if size == 0 else "done", "expected_operation": op,
                   "expected_count": size, "received_operation": actual_op,
                   "received_count": count, "received_errors": errors,
                   "status_hex": raw_status.hex()}
        raise ProtocolError(
            f"Unexpected device response ({raw_status.hex(' ')}); "
            f"expected operation {op}, count {size}, received operation {actual_op}, count {count}; "
            "reset board before retrying", details)
    if errors:
        raise ValueError(f"Device detected {errors} corrupt payload bytes")


class ThroughputIntervals:
    """Host observations in nominal one-second bins, including the final tail."""
    def __init__(self, start):
        self.start = start
        self.bins = []

    def add(self, count, now):
        index = int((now - self.start) / 1e9)
        while len(self.bins) <= index:
            self.bins.append(0)
        self.bins[index] += count

    def finish(self, elapsed):
        rows = []
        for index in range(max(len(self.bins), math.ceil(elapsed))):
            begin = float(index)
            end = min(begin + 1, elapsed)
            if end <= begin:
                continue
            count = self.bins[index] if index < len(self.bins) else 0
            rows.append({"start_s": begin, "end_s": end, "bytes": count,
                         "Mbit_per_s": count * 8 / (end - begin) / 1e6})
        return rows


def throughput(port, direction, duration_ms, chunk):
    """Stream until the sender deadline, then drain and verify the device count.

    Framing bytes and termination overhead are timed, but only payload bytes
    enter the throughput numerator. Download validation remains outside timing.
    """
    op = {"upload": 1, "download": 2}[direction]
    frames = [LENGTH.pack(chunk) + pattern(offset, chunk)
              for offset in range(0, math.lcm(chunk, 256), chunk)]
    received = [] if op == 2 else None
    command(port, op, duration_ms, chunk)
    response(port, op, 0)
    start = time.perf_counter_ns()
    deadline = start + duration_ms * 1_000_000
    intervals = ThroughputIntervals(start)
    total = 0
    blocks = 0
    write_all(port, b"G")
    if op == 1:
        while time.perf_counter_ns() < deadline:
            write_all(port, frames[blocks % len(frames)])
            total += chunk
            blocks += 1
            intervals.add(chunk, time.perf_counter_ns())
        write_all(port, LENGTH.pack(0))
    else:
        while True:
            raw_length = read_exact(port, LENGTH.size)
            length, = LENGTH.unpack(raw_length)
            if not length:
                break
            if length > chunk:
                details = {
                    "test": direction, "block": blocks + 1, "payload_offset": total,
                    "received_length": length, "header_hex": raw_length.hex(),
                    "maximum_length": chunk,
                    "elapsed_seconds": (time.perf_counter_ns() - start) / 1e9,
                }
                # Inspect retained payload only after the test has failed. This
                # distinguishes a duplicated tail from a shift inside a frame.
                details["recent_payloads"] = [
                    {"length": len(data), "head_hex": data[:16].hex(),
                     "tail_hex": data[-16:].hex()} for data in received[-3:]]
                offset = 0
                for data in received:
                    expected = pattern(offset, len(data))
                    if data != expected:
                        mismatch = next(i for i, pair in enumerate(zip(data, expected))
                                        if pair[0] != pair[1])
                        details["first_payload_mismatch_offset"] = offset + mismatch
                        break
                    offset += len(data)
                raise ProtocolError(
                    f"Invalid throughput block length {length} (header {raw_length.hex(' ')}), "
                    f"expected 1..{chunk}; block {blocks + 1}, payload offset {total} bytes; "
                    "reset board before retrying", details)
            payload = read_exact(port, length)
            received.append(payload)
            total += length
            blocks += 1
            intervals.add(length, time.perf_counter_ns())
    response(port, op, total)
    elapsed = (time.perf_counter_ns() - start) / 1e9
    if not total:
        raise ValueError("No payload transferred")
    if received is not None:
        offset = 0
        for payload in received:
            if payload != pattern(offset, len(payload)):
                raise ValueError(f"Download corruption near byte {offset}")
            offset += len(payload)
    return {
        "test": direction, "bytes": total, "chunk_bytes": chunk,
        "requested_seconds": duration_ms / 1000, "seconds": elapsed,
        "MB_per_s": total / elapsed / 1e6,
        "Mbit_per_s": total * 8 / elapsed / 1e6,
        "framing_bytes": blocks * 4 + 4,
        "interval_basis": "host_driver_accepted" if op == 1 else "host_received",
        "intervals": intervals.finish(elapsed),
    }


def percentile(values, percent):
    """Nearest-rank percentile, matching the Wi-Fi RTT analysis."""
    ordered = sorted(values)
    return ordered[max(0, math.ceil(percent / 100 * len(ordered)) - 1)]


def latency(port, size, samples, warmup, gap_ms=10):
    """Configure one echo session, then time payload-only request/reply pairs."""
    results = []
    exchanges = samples + warmup
    command(port, 3, size, exchanges)
    response(port, 3, 0)
    for index in range(exchanges):
        payload = pattern(index, size)
        start = time.perf_counter_ns()
        write_all(port, payload)
        actual = read_exact(port, size)
        elapsed = (time.perf_counter_ns() - start) / 1e6
        if actual != payload:
            raise ValueError("Echo payload mismatch")
        if index >= warmup:
            results.append(elapsed)
        # Match the Wi-Fi test: sleep after each complete reply, outside timing.
        if index + 1 < exchanges and gap_ms:
            time.sleep(gap_ms / 1000)
    response(port, 3, size * exchanges)
    return {
        "test": "latency", "payload_bytes": size,
        "request_bytes": size, "reply_bytes": size,
        "samples": samples, "warmup": warmup, "gap_ms": gap_ms,
        "percentile_method": "nearest rank",
        "min_ms": min(results), "median_ms": statistics.median(results),
        "mean_ms": statistics.mean(results),
        "p95_ms": percentile(results, 95), "p99_ms": percentile(results, 99),
        "max_ms": max(results), "samples_ms": results,
    }


def bounded(low, high):
    """Create an argparse converter that accepts only integers in this range."""
    # The inner function remembers low/high (a closure). argparse calls it for
    # each supplied value, e.g. bounded(1, 4096) validates --chunk.
    def convert(value):
        result = int(value)
        if not low <= result <= high:
            raise argparse.ArgumentTypeError(f"must be between {low} and {high}")
        return result
    return convert


def summarize(results):
    """Throughput SD is across run means; RTT percentiles pool complete runs."""
    summaries = []
    for test in ("upload", "download", "latency"):
        runs = [row for row in results if row["test"] == test]
        if not runs:
            continue
        if test == "latency":
            samples = [value for run in runs for value in run["samples_ms"]]
            summaries.append({"test": test, "repetitions": len(runs),
                              "samples": len(samples), "median_ms": statistics.median(samples),
                              "p95_ms": percentile(samples, 95), "p99_ms": percentile(samples, 99),
                              "max_ms": max(samples), "percentile_method": "nearest rank"})
        else:
            values = [run["Mbit_per_s"] for run in runs]
            summaries.append({"test": test, "repetitions": len(runs),
                              "mean_Mbit_per_s": statistics.mean(values),
                              "std_Mbit_per_s": statistics.stdev(values) if len(values) > 1 else None})
    return summaries


def main(argv=None):
    """Parse options, open the device, run tests, and save a report."""
    # argv=None means use the command-line arguments passed to this process.
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--list-ports", action="store_true")
    parser.add_argument("--port", help="CDC port, e.g. COM7 or /dev/ttyACM0")
    parser.add_argument("--speed", choices=("FS", "HS"), default="FS", help="USB speed label for the report (default: FS)")
    parser.add_argument("--test", choices=["all", "throughput", "upload", "download", "latency"], default="throughput")
    parser.add_argument("--duration", type=float, default=30, help="Throughput sender duration in seconds (0.001..3600; default: 30)")
    parser.add_argument("--chunk", type=bounded(1, 4096), default=4096) # configure throughput
    parser.add_argument("--payload", type=bounded(1, 4096), default=64) # latency
    parser.add_argument("--samples", type=bounded(1, 1000000), default=3000) # latency
    parser.add_argument("--warmup", type=bounded(0, 1000000), default=100) # latency
    parser.add_argument("--gap-ms", type=float, default=10, help="Pause after each RTT reply, outside timing")
    parser.add_argument("--rx-mode", choices=["single", "multi"], help="Record manually flashed receive configuration; does not change firmware")
    parser.add_argument("--repeat", type=bounded(1, 1000), default=3,
                        help="Throughput repetitions per direction (default: 3); RTT always runs once")
    parser.add_argument("--json", type=Path, help="Report path (default: results/MMDD_HHMMSS_<speed>.json)")
    args = parser.parse_args(argv)
    if not math.isfinite(args.duration) or not 0.001 <= args.duration <= MAX_DURATION_MS / 1000:
        parser.error("--duration must be finite and between 0.001 and 3600 seconds")
    duration_ms = round(args.duration * 1000)
    # Keep the requested pause below the ESP32's 10-second progress timeout.
    if not math.isfinite(args.gap_ms) or not 0 <= args.gap_ms <= 5000:
        parser.error("--gap-ms must be finite and between 0 and 5000")
    if args.speed == "FS" and args.test == "all":
        parser.error("Run FS throughput and latency separately, reflashing the receive mode between them")
    if args.speed == "FS" and args.test == "latency" and args.rx_mode == "multi":
        parser.error("FS latency requires single-packet reception; reflash firmware and use --rx-mode single")
    # Parsed options become attributes, e.g. args.port or args.samples.
    # Import here so protocol helpers/tests can be used without installing serial.
    try:
        import serial
        from serial.tools import list_ports
    except ImportError:
        parser.exit(2, "Install dependencies first: python -m pip install -e .\n")
    if args.list_ports:
        # Enumeration only: don't open ports or guess which hardware to use.
        for port in list_ports.comports():
            print(f"{port.device}: {port.description} [{port.hwid}]")
        return 0
    if not args.port:
        parser.error("--port is required unless using --list-ports")
    if args.json is None:
        timestamp = datetime.now().strftime("%m%d_%H%M%S")
        args.json = Path("results") / f"{timestamp}_{args.speed}.json"
    # Wall-clock time labels the run; perf_counter_ns() separately measures it.
    report = {
        "protocol": "S3B2",
        "transport": "CDC",
        "speed": args.speed,
        "utc": datetime.now(timezone.utc).isoformat(),
        "platform": platform.platform(),
        "python": platform.python_version(),
        "port": args.port,
        "settings": {**vars(args), "json": str(args.json), "duration_ms": duration_ms,
                     "repeat_scope": "throughput"},
        "percentile_method": "nearest rank",
        "status": "running", "error": None, "results": [],
        "summaries": [],
    }
    args.json.parent.mkdir(parents=True, exist_ok=True)

    def save():
        report["summaries"] = summarize(report["results"])
        temporary = args.json.with_suffix(args.json.suffix + ".tmp")
        temporary.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        temporary.replace(args.json)

    save()
    try:
        # Baud is CDC line coding only, not USB transfer speed. Open explicitly with DTR.
        # port=None delays opening until control-line settings are prepared.
        # Timeouts bound individual I/O calls, not the entire benchmark duration.
        # Disable flow control, including XON/XOFF, so payload bytes stay data.
        # The context manager (with) closes the port even if a test raises an error.
        with serial.Serial(port=None, baudrate=115200, timeout=5, write_timeout=5,
                           rtscts=False, dsrdtr=False, xonxoff=False) as port:
            port.dtr = True  # Tell firmware a host terminal is connected.
            port.rts = False
            port.port = args.port
            port.open()
            if args.test == "all":
                tests = ["upload", "download", "latency"]
            elif args.test == "throughput":
                tests = ["upload", "download"]
            else:
                tests = [args.test]
            # Repeat throughput pairs, then perform one RTT session at the end.
            schedule = [(test, repeat + 1) for repeat in range(args.repeat)
                        for test in tests if test != "latency"]
            if "latency" in tests:
                schedule.append(("latency", 1))
            for test, repeat in schedule:
                report["active_test"] = {"test": test, "repeat": repeat}
                if test == "latency":
                    result = latency(
                        port,
                        args.payload,
                        args.samples,
                        args.warmup,
                        args.gap_ms,
                    )
                else:
                    result = throughput(port, test, duration_ms, args.chunk)
                result["repeat"] = repeat
                # Throughput runs start at 1; the single RTT session is run 1.
                report["results"].append(result)
                save()
                # Console: compact summary. File: include every RTT sample.
                console_result = {}
                for name, value in result.items():
                    if name not in ("samples_ms", "intervals"):
                        console_result[name] = value

                console_json = json.dumps(console_result)
                print(console_json, flush=True)
        report["status"] = "complete"
        report.pop("active_test", None)
        save()
    except (OSError, ValueError, TimeoutError, serial.SerialException) as error:
        report["status"] = "failed"
        report["error"] = f"{type(error).__name__}: {error}"
        if isinstance(error, ProtocolError):
            report["error_details"] = error.details
        save()
        print(f"Benchmark failed: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        report["status"] = "interrupted"
        report["error"] = "KeyboardInterrupt; reset board before retrying"
        save()
        print("Aborted; reset the board before another run.", file=sys.stderr)
        return 130
    return 0


if __name__ == "__main__":
    # Run when invoked as a script, but not when imported by the unit tests.
    sys.exit(main())

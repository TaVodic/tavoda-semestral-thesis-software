# USB CDC benchmark

Measures application payload throughput and round-trip latency over USB CDC ACM
on ESP32-S3 Full-Speed and NUCLEO-H5E5 High-Speed. S3B2 requires the updated
host **and** firmware; S3B1 firmware and old `--bytes` commands are incompatible.
Historical result files are unchanged and retain their original methodology.

## Setup

Flash the benchmark firmware and connect the board's native USB port with a data
cable. On ESP32-S3 use USB-OTG on GPIO19 (D−) and GPIO20 (D+), not a UART bridge.
Close any serial monitor using the benchmark port.

- [ESP32 build, receive-mode selection, and flash commands](../firmware/README.md).
- [STM32 build instructions](../stm32-usb-hs/README.md).

From this directory, using Python 3.10 or newer:

Bash (MinGW / Git Bash on Windows):

```bash
python -m venv .venv
./.venv/Scripts/python.exe -m pip install -e .
./.venv/Scripts/usb-bench.exe --list-ports
```

Rerun the pip install command after an entry-point rename. You can also invoke
`./.venv/Scripts/python.exe usb_bench.py` with the same arguments in MinGW Bash.
COM port numbers below are examples; select the actual application port after
flashing. The CDC line coding of 115200 does not select the USB link speed.

## Comparable measurement profile

| Parameter | Default |
| --- | --- |
| Throughput | 30 seconds of sender activity per direction |
| Application chunk | 4096 payload bytes |
| RTT request / reply | 64 bytes / 64 bytes |
| RTT warm-ups / measured exchanges | 100 / 3000 in one run |
| RTT pause | 10 ms after each reply, outside timing |
| RTT statistics | Median, nearest-rank P95/P99, maximum; raw samples retained |
| Default test selection | `throughput` (upload followed by download) |
| Default throughput repetitions | 3 per direction; configurable with `--repeat` |

`--repeat` applies only to throughput. With HS `--test all --repeat 3`, the host
runs three upload/download pairs followed by one RTT session. Selecting
`--test latency` always runs RTT once, regardless of `--repeat`. The RTT sample
count remains configurable with `--samples`.

### ESP32 FS: two manually flashed receive configurations

Build and flash **multi-packet reception** for throughput. Then run:

MinGW Bash:

```bash
./.venv/Scripts/usb-bench.exe --port COM17 --speed FS --test throughput --duration 30 --repeat 3 --rx-mode multi
```

Next build and flash **single-packet reception** for RTT. Then run:

MinGW Bash:

```bash
./.venv/Scripts/usb-bench.exe --port COM17 --speed FS --test latency --payload 64 --warmup 100 --samples 3000 --gap-ms 10 --rx-mode single
```

`--rx-mode` records your manual selection; it cannot set or detect firmware
configuration. FS `--test all` is rejected because this workflow needs a reflash
between throughput and RTT. A 64-byte echo request can remain pending with a
larger receive request if no host ZLP terminates it. Keep the throughput chunk at
4096 for the comparison, and verify physical USB completion separately when
exploring other chunk sizes. Stream tests do not model USB packet boundaries.

### STM32 HS

Use the same commands with `--speed HS` and the STM32 application COM port
(currently COM18; COM21 is the ST-LINK UART).
The ESP32-specific receive build option does not apply to USBX. HS can also use
`--test all` when both tests use the same flashed configuration. Configure USBX
transmit ZLP behavior independently; the host does not change it.

```bash
./.venv/Scripts/usb-bench.exe --port COM18 --speed HS --test all --repeat 1
```

The STM32 firmware defaults to `BENCH_USB_CDC_SHORT_PACKETS=OFF`. Set it to ON
to opt into the
[Windows CDC receive workaround](../stm32-usb-hs/README.md#windows-cdc-receive-compatibility),
which preserves the protocol and integrity checks but reduces throughput. Record
this firmware build setting with measurements and keep it identical across
repetitions; `--speed HS` does not detect the packet policy.

### Results and timing

`--duration SECONDS` accepts 0.001–3600 seconds, rounded to milliseconds.
The sender controls duration: the host for upload, firmware for download.
After the deadline, a block already started is completed and all queued payload
is drained. Timing starts before GO and ends after DONE, so the actual `seconds`
may exceed `requested_seconds`. Throughput uses validated payload bytes divided
by this **actual** interval; GO, block framing, end marker, and DONE overhead are
included in time but excluded from payload byte counts. No per-block ACK is used.

Upload retains the existing on-device repeating-pattern validation during timing.
Download retains the existing validation after timing; the host keeps received
payload in RAM until completion. Memory consumption therefore grows with the
received payload and can be substantial for long HS runs. Echoes are compared
after their timer stops. The repeating byte pattern cannot detect rearrangement
of entire 256-byte periods; no integrity algorithm was changed.

Per-second throughput intervals use host observations: driver-accepted upload
bytes or received download bytes. They are not device-side arrival timestamps.
The final partial interval and empty drain intervals are retained. The final
device count verifies the total; interval fluctuations include host buffering.

`--gap-ms` accepts 0–5000 ms, below the ESP32's 10-second progress timeout.
RTT setup and final session status are outside timing. Each timed request and
reply contains only the selected payload. The 10 ms sleep is requested from the
OS, matching the Wi-Fi script; actual scheduling can extend that pause. The
reported RTT includes host software, OS/driver, USB, scheduling, and echo handling.
It is not one-way latency or USB packet latency. Warm-ups use the same pause.

Reports default to `results/MMDD_HHMMSS_FS.json` or `_HS.json`; use `--json PATH`
for an explicit destination. `--speed` is a label, not a negotiation command.
The JSON includes settings, raw RTT samples, throughput intervals, and summaries.
Throughput summaries use the arithmetic mean and sample standard deviation of
completed run means. RTT summaries pool samples from completed repetitions and
use nearest-rank percentiles, matching the Wi-Fi analysis.
Completed test results are saved immediately. On a later failure or interruption,
the report retains those results and records failure status; a partially completed
test is not included as a successful result. After an error, reset the board and
reopen its enumerated application port before retrying. Use `--help` for options.

A framing failure reports its raw header, received length, block number, and
payload offset in `error_details`. The JSON also identifies the active test and
repetition. Retained payload near the failure is inspected after the failed test
to help distinguish a shift within a payload from an error at a frame boundary.
The host does not silently discard bytes or attempt to continue a corrupted run.

## Graphs from JSON results

`plot_results.py` uses the same serif fonts, colours, 7.2 × 4.5 inch layout,
grid, external legend, and 300 dpi export as the Wi-Fi/TCP graph scripts.
It reads result files offline, without opening the COM port.

Install the optional graph dependencies, then plot a file from this directory
(MinGW / Git Bash):

```bash
./.venv/Scripts/python.exe -m pip install -e '.[plots]'
```
```bash
./.venv/Scripts/python.exe plot_results.py results/1130_194033_FS.json --formats pdf
```

You can pass several JSON paths, or use timestamp selection like the TCP scripts:

```bash
./.venv/Scripts/python.exe plot_results.py --timestamp 1128_194033
./.venv/Scripts/python.exe plot_results.py --timestamp 1128_000000 1128_235959 --formats png pdf svg
```

Timestamp selection searches `results/` for `MMDD_HHMMSS_*.json`. Use
`--input-dir` or `--output-dir` to change the directories. Older filenames are
supported when passed as explicit paths. Installing `.[plots]` also registers
`./.venv/Scripts/usb-bench-plot.exe` with the same arguments.

Set the same throughput Y-axis range for upload and download with `--ylim MIN MAX`
(in Mbit/s). RTT continues to use automatic scaling:

```bash
./.venv/Scripts/python.exe plot_results.py results/1129_114858_HS.json --ylim 0 40 --formats png pdf
```

Omit `--ylim` to use automatic throughput scaling. A manual range applies to both
directions in every selected file; data outside the chosen range are clipped.

Outputs go to `graphs/<JSON filename without extension>/`, with separate
`_upload`, `_download`, and `_latency` figures for tests present in the file.
Each repetition is a separate curve. Throughput uses elapsed seconds and Mbit/s,
with a dashed arithmetic mean of the whole-run throughputs. A final sub-second
interval is merged with the preceding contiguous interval using duration-weighted
rates, avoiding artificial peaks from millisecond-wide final bins. All payload
and drain time remain represented; the source intervals are unchanged. The
throughput axis starts at zero, retains a 9 Mbit/s upper limit for slower FS
results, and expands automatically to include faster curves and their mean.
RTT uses measured
sample number and milliseconds, with a dashed median pooled across repetitions.
Plots retain all outliers and exclude the already-discarded warm-ups.

For S3B1 files without interval data, throughput is shown as per-run average bars;
no time trace is fabricated. RTT requires raw `samples_ms`, not just summary
statistics. Failed/interrupted bundles can show completed test entries, with an
explicit incomplete-bundle annotation. Separate files are never pooled, preserving
their different firmware and measurement settings. Regeneration replaces existing
graphs with the same names; the source JSON is unchanged.

## S3B2 wire protocol

All integers are little-endian. CDC is a stream: reads/writes may split or
coalesce any message. One session at a time; no command pipelining.

Request: `<4sIII>` (16 bytes), magic `S3B2`, operation, argument, parameter.

| Operation | Argument | Parameter |
| --- | --- | --- |
| 1 upload | Duration in ms (1–3,600,000) | Maximum block payload (1–4096) |
| 2 download | Duration in ms (1–3,600,000) | Block payload (1–4096) |
| 3 echo session | Payload bytes (1–4096) | Total warm-up + measured exchanges (1–2,000,000) |

READY and DONE: `<4sIQQ>` (24 bytes), magic `S3R2`, operation, 64-bit payload byte
count, 64-bit mismatch count. READY counts are zero. DONE must match the host's
payload count with zero errors. Old firmware cannot be used with this protocol.

Throughput: request → READY → ASCII `G` → stream → DONE. Each stream record is a
32-bit payload length followed by that many bytes. Length zero ends the stream
and has no payload. Upload accepts records up to the requested block size;
download emits full-sized records. The repeating pattern continues across
records: payload byte at absolute offset `i` is `i % 256`. Frame headers are not
part of the pattern or payload count. A full frame is queued as one application
write; it does not imply a particular USB packet layout. The four-byte frame
prefix adds overhead compared with the historical S3B1 benchmark.

Echo: request → READY → exactly the configured number of raw payload/echo pairs
→ DONE. There is no per-exchange header. The device returns exactly each received
payload. DONE counts all echoed payload bytes, including warm-ups. An aborted
session requires reset/reconnect; there is no in-band resynchronization.

## Verification

```bash
./.venv/Scripts/python.exe -m unittest -v
```

Host tests use a fragmented independent protocol peer. If native GCC is available,
the suite also compiles the actual protocol engines from both firmware trees and
checks their wire output, bounds, corruption counts, and session ordering. These
tests do not replace flashing and physical USB tests in both receive modes.

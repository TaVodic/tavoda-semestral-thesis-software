# ESP32-C5 TCP application RTT

The ESP runs in AP-only mode with hardcoded profiles in main/wifi_profiles.c.
Build and flash the firmware once from an ESP-IDF v6.1 terminal:

    idf.py build
    idf.py -p COM25 flash monitor

Serial commands: wifi list, wifi 5G_n_40, wifi status.
Selection is saved in NVS and reboots the ESP without reflashing.
First boot defaults to 2.4G_n_20.
Supported labels: 5G_n_20, 5G_n_40, 5G_ax_20, 2.4G_n_20, 2.4G_n_40, 2.4G_ax_20.
ESP32-C5 supports ax at 20 MHz only; ax/40 is not a valid test.

## Automated measurement bundle

Install the packages, close the ESP-IDF serial monitor (so the COM port is free), and run:

    python -m pip install -r requirements.txt
    python run_measurements.py --dry-run
    python run_measurements.py

Edit the constants at the top of run_measurements.py. All six TESTS configurations
share one set of parameters per bundle:

| Setting | Default |
| --- | --- |
| Repetitions per configuration | 3 |
| Request/reply bytes | 64 each |
| Excluded warm-up exchanges per repetition | 100 |
| Measured exchanges per repetition | 5,000 |
| Pause after each reply | 10 ms |
| Connection/exchange timeout | 2 s |
| Wi-Fi settling time per configuration | 15 s |
| Serial port / baud | COM25 / 115200 |
| SSID / password | IDAC-RTT / idac-rtt-test |
| ESP address / TCP port | 192.168.4.1 / 3333 |
| Plot formats | PNG (PDF and SVG also available) |

The automation opens the existing primary serial console, normally the board's
USB-to-UART connector. It sends the label and waits for the saved acknowledgment,
reboot, matching AP READY message and matching wifi status.
It reconnects the Windows Wi-Fi adapter, checks its IPv4 address is on the ESP subnet,
waits for settling, then invokes rtt.py. Set INTERFACE if multiple wireless adapters exist.
The primary serial port must remain available across a reset. The firmware's secondary
native USB Serial/JTAG console is currently output-only.

Each repetition opens one persistent TCP connection and has its own warm-up.
The automation stops the bundle on configuration or RTT failure; it does not silently
retry or skip failures. Completed and partial results are retained.
No iperf traffic is generated. The notebook's Wi-Fi connection changes during a bundle.
The helper creates or updates a manual WPA2/AES Windows profile for the configured SSID.

## Output layout and naming

Like iperf-automat, filenames use lowercase band, protocol and MHz width.
One timestamp folder represents the entire RTT bundle:

    outputs/1122_194500/
        bundle_manifest.json
        5g_n_20MHz_rtt.csv
        5g_n_20MHz_rtt.json
        5g_n_20MHz_rtt.txt
        5g_n_20MHz_serial.log
        5g_n_20MHz_wifi.txt
        2.4g_ax_20MHz_rtt.csv
        ...
    graphs/1122_194500/
        5g_n_20MHz_rtt.png
        2.4g_ax_20MHz_rtt.png
        ...

CSV contains repetition,sample,rtt_ms. JSON records settings, repetition status,
warm-up progress, errors and median/P95/P99/maximum. TXT groups human-readable results
under repetition headings. Serial logs and Windows Wi-Fi state are separate per configuration.
Timestamp collisions and existing measurement filenames cause an error rather than
overwriting results. Verify actual negotiated mode/width; a profile enables capabilities,
and does not prove that the notebook used its highest enabled protocol.

rtt.py only collects results. It does not import Matplotlib or generate graphs.
It remains usable on its own:

    python rtt.py --host 192.168.4.1 --label 5G_n_20 --repetitions 3

Its label is metadata only; manual use requires selecting the ESP profile separately.
Standalone invocations receive unique filenames rather than configuration names.

## Separate Matplotlib graph generator

Automation calls plot_results.py after measurements, including incomplete bundles.
It uses the same serif fonts, font sizes, colors, 7.2 x 4.5 inch layout, grid, legend
placement and 300 dpi export as iperf-automat/plot_results.py.
The x-axis is measured sample and the y-axis is RTT in milliseconds. Each repetition
is a separate curve; incomplete curves are explicitly labeled.
The dashed reference is the median of samples pooled from complete repetitions.
Files with zero samples cannot produce a graph and are reported as such.

Regenerate a bundle or an inclusive timestamp window, without hardware:

    python plot_results.py --timestamp 1122_194500
    python plot_results.py --timestamp 1122_000000 1122_235959 --formats png pdf svg

Graphs go into graphs/<timestamp>/ by default, separate from measurement data.

## Booktabs LaTeX results table

    python summarize_results.py --timestamp 1122_194500
    python summarize_results.py --timestamp 1122_000000 1122_235959

This writes table.tex in the project directory. Add \usepackage{booktabs} to your
thesis preamble and include it with \input{table.tex}. Use --output to choose another
path. Regenerating the table replaces that file.

Only successful (complete) measurements appear in the table, with columns for
band, PHY, width, median, P95, P99 and maximum RTT. Samples are pooled across
completed repetitions of each successful measurement. Percentiles use nearest rank.
Incomplete configurations and setup failures are omitted; details remain in the
JSON records and bundle_manifest.json. Timestamp selection still uses --timestamp,
but timestamps are not printed in the table. Compare measurements only when their
recorded settings match.

## Interpretation and checks

Both timestamps use the PC's perf_counter_ns(): immediately before sending and after
receiving the complete reply. Validation, CSV writing and the approximate sleep are
outside the timed interval. TCP_NODELAY is enabled at both endpoints.
Both endpoints handle partial transfers.

Timeout, disconnect, invalid echo or Ctrl+C ends the run, preserves completed samples
and marks it incomplete. An abruptly killed process can leave a partial CSV and JSON
still marked running; do not treat it as complete. Missing or inconsistent metadata
is rejected by the graph/table scripts.

Keep placement and power settings consistent. Record topology, band/channel,
negotiated mode/width, CPU frequency and notebook power settings in NOTES.
This measures PC--ESP application RTT, including stacks, scheduling and echo handling.
The STM32--SDIO--ESP--Wi-Fi--Python path needs a later end-to-end test.

Offline software checks:

    python -m unittest -v test_automation.py

These exercise actual loopback TCP exchanges and subprocess collection/plotting,
partial results, serial acknowledgments, naming and LaTeX generation.
Serial hardware and Windows Wi-Fi association are mocked; hardware validation remains necessary.
The inherited test_pytest_tcp_server.py station/router tests do not apply to AP-only firmware.

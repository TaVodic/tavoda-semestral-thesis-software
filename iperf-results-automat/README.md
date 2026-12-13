# ESP32 iperf measurement

To export one CSV for a time window, edit `START_TIME` and `END_TIME` in
`summarize_results.py`, then run `python summarize_results.py`. Folder start
times are inclusive (`MMDD_HHMMSS`). The CSV goes into `outputs` and groups
completed repetition means by timestamp, setup, and direction. The fourth
column, `timestamp`, matches the folder under `graphs` for that measurement;
separate measurement folders stay as separate rows. Mean and sample standard
deviation are in Mbit/s; standard deviation is blank for a single repetition.

To run a sequence without command-line arguments, edit `TESTS` and the shared
settings at the top of `run_measurements.py`, then run
`python run_measurements.py`. It runs each row in order and stops on failure.

## Throughput graphs

Add `--graphs` to generate graphs automatically after a successful measurement:

```powershell
python measure.py --band 5G --protocol n --width 40 --repetitions 3 --time 60 --graphs
```

This runs `plot_results.py` with the current run's timestamp and input folder,
and saves figures in `graphs/MMDD_HHMMSS/` using its default formats. Without
`--graphs`, measurement results are saved without running the plotter.

Install the dependencies with `python -m pip install -r requirements.txt`, then run:

```powershell
python plot_results.py --timestamp 1121_194500
```

The required `--timestamp` accepts one timestamp or an inclusive start/end window:

```powershell
python plot_results.py --timestamp 1122_130000 1122_140000
```

This processes all measurement folders starting within that window, including
both endpoints. Graphs stay in `graphs/<timestamp>/` for each selected folder.
One timestamp still selects a single folder, so `measure.py --graphs` continues
to work unchanged.
Creates one figure per result text file there, saved under the same basename
in `graphs/1121_194500` as 300 dpi PNG by default. Vector PDF and editable SVG
are available with `--formats`. Each run
is a separate line connecting interval throughput values at their end times.
Each legend entry includes that repetition's average RSSI in dBm, calculated
as the arithmetic mean of ESP Station 0 samples from the matching serial log
between connection and final transfer summary. Setup and idle samples are
excluded; missing samples are labeled `RSSI: N/A`. Keep the serial log beside
the result files when plotting. Titles include the frequency band, IEEE standard, channel width,
and transmission direction parsed from the filename. Serif typography,
colorblind-friendly colors, a light grid, and labeled SI units suit thesis use.

The black dashed horizontal line is the arithmetic mean of the runs'
duration-weighted interval throughputs (each run has equal weight). Final
iperf summary rows are excluded to avoid double counting. Failed/incomplete
runs are skipped with a warning; missing data is never replaced with zero.
PDF is recommended for thesis inclusion.

```powershell
python plot_results.py --timestamp 1121_194500 --input-dir outputs --output-dir graphs --formats pdf png
```

Result `.txt` files provide throughput data; the matching serial log provides
RSSI. Manifests are ignored.

Runs TCP tests in both directions for every repetition. ESP setup uses the
requested `wifi_mode`, `wifi_band`, `wifi_protocol`, and `wifi_bandwidth` commands.
After configuration, it restarts the AP with `wifi_mode null` / `wifi_mode ap`
before Windows connects. This clears stale connection state when switching
protocols or channel widths between measurements.
The ESP firmware and radio must support the selected combination.

Install Python 3.10+ and **iperf2** for Windows (not iperf3), then:

```powershell
python -m pip install -r requirements.txt
python measure.py --band 5G --protocol n --width 40 --repetitions 3
```

The runner connects Windows to the open `ESP_D79099` AP and detects the PC IP.
It defaults to `C:\Program Files\iperf\iperf.exe` and detects the wireless adapter.
Use `--interface "WiFi"` to select an adapter explicitly (required when there
are multiple wireless adapters), or `--ssid` for
another open AP. An existing profile with that name is reused; otherwise a
manual Wi-Fi profile is saved for the current Windows user.
Connecting switches the selected adapter away from its current network.
The ESP firmware is expected to already advertise this SSID without encryption.
The connection helper waits for DHCP and a successful ping to the ESP.
After connection setup, the runner waits 30 seconds without generating test
traffic, once per configuration before repetition 1. It then runs PC to ESP
followed by ESP to PC as usual. This settling period also applies when using
`--skip-wifi-connect` with a manually prepared connection.
`--pc-ip` optionally overrides the detected address and is checked against it.
The defaults are COM25, 115200 baud, ESP address 192.168.4.1, TCP port 5001,
and 60 seconds **per direction**. Three repetitions therefore take about
six minutes plus setup time. Use `--time`, `--port`, `--baud`, `--esp-ip`,
`--iperf-port`, or `--iperf C:\tools\iperf.exe` to override them.

Optional PowerShell setup scripts run after ESP configuration and before the
automatic Wi-Fi connection:

```powershell
python measure.py --band 2.4G --protocol ax --width 20 --setup-script .\custom-setup.ps1
```

Setup scripts run in the caller's working directory, in the order supplied.
They should wait until association and the PC IP configuration are ready, and
exit with a nonzero code on failure. To manage the Wi-Fi connection yourself,
use `--skip-wifi-connect --pc-ip 192.168.4.2`.
Use repeated `--esp-command "..."` arguments for additional firmware-specific
AP configuration commands. Close other serial monitors before running.
Allow inbound iperf TCP traffic on the chosen interface/port in Windows Firewall.

All run files go into a start-time subfolder inside `outputs` beside `measure.py`
(override the parent with `--output-dir`). Folders use `MMDD_HHMMSS`, without a
year or fractions of a second, for example `outputs/1121_194500/`. Filenames
contain settings and direction without a timestamp. Each invocation produces
**two iperf result text files**:

- `*_pc_to_esp.txt`: Windows client, ESP server.
- `*_esp_to_pc.txt`: ESP client, Windows server.
- `*_serial.log`: complete ESP console output, including ESP results.
- `*_manifest.json`: parameters, per-test status, and any failure.

Each direction's text file contains all repetitions in order, separated by
`=== Repetition 1/3 ===` headings and their status. Previous invocations keep
their own files. Partial results from failed tests are also retained.
If a run folder already exists, the script stops rather than overwriting it.

Windows results are written by iperf's `-o` option to a temporary file inside
`outputs`, then appended to the direction's combined file. Temporary files
are removed after each test, so repetitions cannot overwrite earlier results.
The PowerShell wrapper uses
iperf2 compatibility mode (`-C`) for the Windows client. The ESP server has ten
extra seconds of lifetime for startup and shutdown; clients transmit for
`--time` seconds. The Windows server uses `-s -1` without its own timer;
Python controls its lifetime to avoid closing an active transfer early. The runner stops
the Windows server explicitly once its final report covers the requested
duration, even if iperf keeps listening. An incomplete report still fails.
The runner stops
ESP iperf between tests with `iperf --abort`, stops the Windows process tree on timeout
or interruption, and stops the run on errors. A completed status means the
command succeeded and produced a nonempty file; inspect the logs for throughput
and connection errors before accepting measurements.

Preview without hardware or pyserial:

```powershell
python measure.py --band 5G --protocol n --width 40 --dry-run
```

The default console prompt matcher accepts prompts such as `esp>` and `iperf>`.
Terminal escape sequences and null padding are ignored when matching prompts,
and ESP cursor-position queries are answered automatically. A prompt remains
valid if asynchronous ESP logging follows it. Timeout errors show the last
received text to help diagnose a different prompt or an incorrect baud rate.
On reconnect, the runner also recovers a console left waiting for a terminal
reply by a previous session, clears any partial input, and submits commands
with LF. It waits for console output to settle before accepting a prompt.
Use `--prompt 'your-prompt>\s*$'` if your firmware differs. ESP commands must
return a console prompt after starting iperf asynchronously. The Windows server
has a two-second startup allowance before starting the ESP client.

Command reference: [Espressif iperf example](https://github.com/espressif/esp-idf/tree/master/examples/wifi/iperf).

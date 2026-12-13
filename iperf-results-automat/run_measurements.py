"""Edit the settings below, then run: python run_measurements.py"""
from pathlib import Path
import subprocess
import sys

# Settings shared by all measurements.
REPETITIONS = 3
TIME_SECONDS = 30
COM_PORT = "COM25"
GRAPHS = True

# Each row is: (Wi-Fi band, protocol, channel width in MHz).
# Edit, add, remove, or comment out rows to choose your measurements.
TESTS = [
    ("5G", "n", 20),
    ("5G", "n", 40),
    ("5G", "ax", 20),
    ("2.4G", "n", 20),
    ("2.4G", "n", 40),
    ("2.4G", "ax", 20),
]

if __name__ == "__main__":
    for band, protocol, width in TESTS:
        command = [
            sys.executable, str(Path(__file__).with_name("measure.py")),
            "--band", band, "--protocol", protocol, "--width", str(width),
            "--repetitions", str(REPETITIONS), "--time", str(TIME_SECONDS),
            "--port", COM_PORT,
        ]
        if GRAPHS:
            command.append("--graphs")
        print(subprocess.list2cmdline(command), flush=True)
        subprocess.run(command, check=True)  # Stop if a measurement fails.

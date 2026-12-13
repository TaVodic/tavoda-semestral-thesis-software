"""Validate RTT artifacts shared by plots and LaTeX summaries."""
import csv
from dataclasses import dataclass
import json
import math
from pathlib import Path
import re

FILENAME = re.compile(r'^(?P<band>2\.4g|5g)_(?P<protocol>n|ax)_(?P<width>20|40)MHz_rtt$', re.I)
STAMP = re.compile(r'^\d{4}_\d{6}$')


@dataclass
class Run:
    number: int
    samples: list[float]
    complete: bool


def load_result(path):
    path = Path(path)
    setup = FILENAME.fullmatch(path.stem)
    if not setup:
        raise ValueError(f'Unrecognized RTT filename: {path.name}')
    record = json.loads(path.with_suffix('.json').read_text(encoding='utf-8-sig'))
    samples = {}
    with path.open(newline='', encoding='utf-8-sig') as file:
        for row in csv.DictReader(file):
            number, index, value = int(row['repetition']), int(row['sample']), float(row['rtt_ms'])
            values = samples.setdefault(number, [])
            if number < 1 or index != len(values) + 1 or value < 0 or not math.isfinite(value):
                raise ValueError(f'Invalid sample sequence/value in {path.name}')
            values.append(value)
    runs, seen = [], set()
    for run in record['runs']:
        number = run['repetition']
        if number in seen:
            raise ValueError('Duplicate repetition in JSON')
        seen.add(number)
        values = samples.get(number, [])
        if len(values) != run.get('completed', len(values)):
            raise ValueError(f'CSV/JSON sample count mismatch for repetition {number}')
        complete = run['status'] == 'complete'
        if complete and len(values) != record['settings']['count']:
            raise ValueError(f'Complete repetition {number} has wrong sample count')
        runs.append(Run(number, values, complete))
    if set(samples) - seen:
        raise ValueError('CSV contains repetitions missing from JSON')
    return setup.groupdict(), record, runs


def select_files(input_dir, timestamps):
    if len(timestamps) not in (1, 2) or not all(STAMP.fullmatch(t) for t in timestamps):
        raise ValueError('Use one MMDD_HHMMSS timestamp or an inclusive START END window')
    start, end = timestamps[0], timestamps[-1]
    if start > end:
        raise ValueError('START must not be after END')
    return sorted(path for folder in Path(input_dir).iterdir()
                  if folder.is_dir() and STAMP.fullmatch(folder.name) and start <= folder.name <= end
                  for path in folder.glob('*_rtt.csv'))

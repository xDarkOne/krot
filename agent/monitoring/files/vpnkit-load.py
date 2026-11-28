#!/usr/bin/env python3
"""Collect local cumulative counters; no network calls or service changes."""
import datetime as dt
import json
import os
from pathlib import Path
import subprocess

PROC = Path('/proc')
STATE = Path('/run/cascade-watch.state')
OUTPUT = Path('/var/lib/vpnkit-load')


def read(path):
    try:
        return path.read_text().strip()
    except OSError:
        return None


def cascade_path():
    state = read(STATE)
    if state:
        return state
    try:
        routes = subprocess.check_output(['ip', '-j', '-4', 'route', 'show', 'default', 'table', '200'],
                                         text=True, stderr=subprocess.DEVNULL, timeout=2)
        return next((route['dev'] for route in json.loads(routes) if route.get('dev')), None)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def snapshot():
    stat = read(PROC / 'stat') or ''
    cpu = next((line.split()[1:] for line in stat.splitlines() if line.startswith('cpu ')), [])
    mem = {}
    for line in (read(PROC / 'meminfo') or '').splitlines():
        key, _, value = line.partition(':')
        fields = value.split()
        if key in ('MemTotal', 'MemAvailable', 'SwapTotal', 'SwapFree') and fields:
            mem[key] = int(fields[0])
    interfaces = {}
    for line in (read(PROC / 'net/dev') or '').splitlines()[2:]:
        name, sep, values = line.partition(':')
        fields = values.split()
        if sep and len(fields) >= 16:
            interfaces[name.strip()] = {'rx_bytes': int(fields[0]), 'tx_bytes': int(fields[8])}
    def number(path):
        value = read(path)
        return int(value) if value and value.isdigit() else None
    return {'time': dt.datetime.now(dt.timezone.utc).isoformat(),
            'cpu_ticks': [int(n) for n in cpu], 'memory_kib': mem,
            'conntrack': {'count': number(PROC / 'sys/net/netfilter/nf_conntrack_count'),
                          'max': number(PROC / 'sys/net/netfilter/nf_conntrack_max')},
            'interfaces': interfaces, 'cascade': cascade_path()}


def main():
    OUTPUT.mkdir(mode=0o700, parents=True, exist_ok=True)
    today = dt.datetime.now(dt.timezone.utc).date()
    target = OUTPUT / (today.isoformat() + '.jsonl')
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, 'a') as f:
        f.write(json.dumps(snapshot(), ensure_ascii=False, separators=(',', ':')) + '\n')
    cutoff = today - dt.timedelta(days=14)
    for file in OUTPUT.glob('????-??-??.jsonl'):
        try:
            day = dt.date.fromisoformat(file.stem)
        except ValueError:
            continue
        if day < cutoff:
            file.unlink(missing_ok=True)


if __name__ == '__main__':
    main()

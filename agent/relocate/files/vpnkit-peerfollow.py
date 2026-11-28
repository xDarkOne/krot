#!/usr/bin/env python3
"""Follow a DNS move only after the AWG peer has authenticated."""
import argparse
import fcntl
import ipaddress
import json
from pathlib import Path
import re
import socket
import subprocess
import time

CONFIG = Path("/etc/vpnkit/peerfollow.json")
LOCK = Path("/run/vpnkit-awg-endpoint.lock")
SEEN = Path("/var/lib/vpnkit/peerfollow.seen")


def run(*args, timeout=10):
    return subprocess.run(args, text=True, capture_output=True, check=True, timeout=timeout).stdout.strip()


def peer_value(field, key):
    for line in run("awg", "show", "awg0", field).splitlines():
        peer, value = line.split()
        if peer == key:
            return value
    return ""


def new_address(cfg):
    try:
        candidates = {info[4][0] for info in socket.getaddrinfo(cfg["peer_dns"], 443, socket.AF_INET, socket.SOCK_STREAM)}
    except socket.gaierror:
        return None
    if len(candidates) != 1 or cfg["peer_ip"] in candidates:
        return None
    candidate = next(iter(candidates))
    return candidate if ipaddress.IPv4Address(candidate).is_global else None


def authenticated_trial(key, endpoint, address, tunnel_ip):
    _, separator, port = endpoint.rpartition(":")
    if not separator or not port.isdecimal():
        return False
    run("awg", "set", "awg0", "peer", key, "endpoint", f"{address}:{port}")
    verified = False
    try:
        for _ in range(6):
            try:
                run("ping", "-I", "awg0", "-q", "-c", "1", "-W", "2", tunnel_ip, timeout=4)
                if peer_value("endpoints", key) == f"{address}:{port}":
                    verified = True
                    return True
            except (OSError, subprocess.SubprocessError):
                pass
            time.sleep(2)
        return False
    finally:
        if not verified:
            run("awg", "set", "awg0", "peer", key, "endpoint", endpoint)


def follow(cfg, dry):
    candidate = new_address(cfg)
    if not candidate:
        if not dry:
            SEEN.unlink(missing_ok=True)
        return
    keys = run("awg", "show", "awg0", "peers").splitlines()
    if len(keys) != 1:
        return
    key = keys[0]
    endpoint = peer_value("endpoints", key)
    handshake = int(peer_value("latest-handshakes", key) or 0)
    elapsed = time.time() - handshake
    if not endpoint or endpoint == "(none)":
        return
    if cfg["role"] == "exit" and (endpoint.rpartition(":")[0] != candidate or elapsed > 180):
        return
    if dry:
        print(f'DNS {cfg["peer_dns"]}: {cfg["peer_ip"]} → {candidate}, требуется подтверждение AWG')
        return
    if cfg["role"] == "entry":
        if elapsed <= 90:
            marker = f'{cfg["peer_ip"]}>{candidate}'
            if not SEEN.is_file() or SEEN.read_text() != marker:
                SEEN.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                SEEN.write_text(marker)
                return
            code = run("curl", "-sS", "--noproxy", "*", "--max-time", "5", "-o", "/dev/null",
                       "-w", "%{http_code}", "--resolve", f'{cfg["peer_dns"]}:443:{candidate}',
                       f'https://{cfg["peer_dns"]}/')
            if code != "200":
                return
        if not authenticated_trial(key, endpoint, candidate, cfg["peer_tun"]):
            return
    try:
        print(run("/usr/local/sbin/vpnkit-reip", "--map", cfg["peer_ip"], candidate, "--apply", timeout=55), flush=True)
    except (OSError, subprocess.SubprocessError):
        if cfg["role"] == "entry":
            run("awg", "set", "awg0", "peer", key, "endpoint", endpoint)
        raise
    SEEN.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if Path("/etc/vpnkit/peerfollow.off").exists():
        return
    cfg = json.loads(CONFIG.read_text())
    if not re.fullmatch(r"[A-Za-z0-9.-]+", cfg["peer_dns"]):
        raise ValueError("некорректное имя соседа")
    if args.dry_run:
        follow(cfg, True)
        return
    with LOCK.open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        follow(cfg, False)


if __name__ == "__main__":
    main()

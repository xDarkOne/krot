#!/usr/bin/env python3
"""Change owner-managed Russian-domain and IPv4 rules on the entry node."""
import argparse
import fcntl
import ipaddress
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

CUSTOM = Path("/etc/vpnkit/custom-routes.json")
DNS = Path("/etc/dnsmasq.d/29-vpnkit-custom.conf")
LOCK = Path("/run/vpnkit-custom-routes.lock")
LABEL = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")


def parse(value):
    try:
        network = ipaddress.IPv4Network(value, strict=False)
        if network.prefixlen == 0:
            raise ValueError("выберите конкретную сеть")
        return "networks", str(network)
    except ipaddress.AddressValueError:
        domain = value.rstrip(".").encode("idna").decode("ascii").lower()
        if "." not in domain or len(domain) > 253 or not all(LABEL.fullmatch(label) for label in domain.split(".")):
            raise ValueError("укажите домен или IPv4-сеть")
        return "domains", domain


def load():
    return json.loads(CUSTOM.read_text()) if CUSTOM.is_file() else {"domains": [], "networks": []}


def publish(path, value, mode):
    if value is None:
        path.unlink(missing_ok=True)
        return
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
        try:
            os.fchmod(stream.fileno(), mode)
            stream.write(value)
            stream.close()
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)


def reconfigure():
    subprocess.run(["dnsmasq", "--test"], check=True, timeout=15)
    subprocess.run(["/usr/local/sbin/vpnkit-ru-nets.sh", "--cached"], check=True, timeout=20)
    subprocess.run(["systemctl", "restart", "dnsmasq"], check=True, timeout=25)
    if Path("/etc/vpnkit/xray.env").is_file():
        subprocess.run(["/usr/local/sbin/vpnkit-gen.py", "build"], check=True, timeout=90)


def set_route(action, argument):
    kind, item = parse(argument)
    entries = load()
    selected = set(entries[kind])
    if action == "add":
        selected.add(item)
    else:
        selected.discard(item)
    entries[kind] = sorted(selected)
    config = Path("/etc/vpnkit/split.conf").read_text().splitlines()
    resolver = next(line.partition("=")[2] for line in config if line.startswith("RU_RESOLVER="))
    ipaddress.IPv4Address(resolver)
    dns = "".join(f"server=/{name}/{resolver}\nnftset=/{name}/4#inet#vpnkit_split#ru_domains\n"
                  for name in entries["domains"]).encode()
    before = [(path, path.read_bytes() if path.is_file() else None) for path in (CUSTOM, DNS)]
    try:
        publish(CUSTOM, json.dumps(entries).encode(), 0o600)
        publish(DNS, dns, 0o644)
        reconfigure()
    except (OSError, subprocess.SubprocessError):
        for path, previous in before:
            publish(path, previous, 0o600 if path == CUSTOM else 0o644)
        reconfigure()
        raise
    return entries


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("list", "add", "del", "check"))
    parser.add_argument("value", nargs="?")
    args = parser.parse_args()
    if args.action == "list":
        print(json.dumps(load()))
        return
    if not args.value:
        parser.error("укажите домен или IPv4-сеть")
    try:
        if args.action == "check":
            kind, value = parse(args.value)
            print(json.dumps({"value": value, "custom": value in load()[kind]}))
            return
        with LOCK.open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            print(json.dumps(set_route(args.action, args.value)))
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(1, f"Правило маршрутизации не применено: {type(error).__name__}\n")


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Build and publish the entry and exit Gemini configuration."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

BASE = Path("/usr/local/lib/vpnkit/gemini")
SETTINGS = Path("/etc/vpnkit/gemini-settings.env")
ENTRY_CONFIG = Path("/etc/vpnkit/gemini-route.env")
EXIT_CONFIG = Path("/etc/vpnkit/gemini.json")
DNS_CONFIG = Path("/etc/dnsmasq.d/40-vpnkit-gemini.conf")
PRIVATE = ["0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16",
           "172.16.0.0/12", "192.168.0.0/16", "224.0.0.0/4", "::/128", "::1/128", "fc00::/7",
           "fe80::/10", "ff00::/8"]


def exit_config(settings, domains, ipv6):
    return {
        "log": {"loglevel": "warning", "access": "none"},
        "dns": {"servers": ["localhost"]},
        "inbounds": [{"listen": settings["BIND_IP"], "port": int(settings["SOCKS_PORT"]), "protocol": "socks",
                      "settings": {"auth": "noauth", "udp": False}}],
        "outbounds": [{"tag": "block", "protocol": "blackhole"},
                      {"tag": "gemini", "protocol": "freedom",
                       "settings": {"finalRules": [{"action": "block", "ip": PRIVATE}]},
                       "streamSettings": {"sockopt": {"domainStrategy": "UseIPv6v4" if ipv6 else "UseIPv4"}}}],
        "routing": {"domainStrategy": "AsIs", "rules": [
            {"domain": ["domain:" + domain for domain in domains], "network": "tcp", "port": "443", "outboundTag": "gemini"}
        ]},
    }


def render(settings, domains, ipv6):
    if settings["SIDE"] == "server":
        return {EXIT_CONFIG: json.dumps(exit_config(settings, domains, ipv6), indent=2).encode() + b"\n"}
    dns = "".join(f'address=/{domain}/{settings["LISTEN"]}\n' for domain in domains)
    env = {
        "GEMINI_SOCKS_ADDR": settings["BIND_IP"], "GEMINI_SOCKS_PORT": settings["SOCKS_PORT"],
        "GEMINI_LISTEN": settings["LISTEN"], "GEMINI_PORT": settings["PORT"], "GEMINI_DOMAINS": " ".join(domains),
    }
    return {ENTRY_CONFIG: "".join(f"{key}={value}\n" for key, value in env.items()).encode(), DNS_CONFIG: dns.encode()}


def publish(path, data):
    if data is None:
        path.unlink(missing_ok=True)
        return
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            os.fchmod(stream.fileno(), 0o644 if path == DNS_CONFIG else 0o600)
            stream.write(data)
            stream.close()
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def run(*argv, timeout=30):
    return subprocess.run(argv, check=True, timeout=timeout, text=True, stdout=subprocess.PIPE).stdout


def activate(server, initialize):
    if server:
        run(str(BASE / "xray"), "run", "-test", "-config", str(EXIT_CONFIG))
        if not initialize:
            run("systemctl", "restart", "vpnkit-gemini")
    else:
        run("dnsmasq", "--test")
        if not initialize:
            run("systemctl", "restart", "dnsmasq")
            run("/usr/local/sbin/vpnkit-gen.py", "build", timeout=90)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--initialize", action="store_true")
    args = parser.parse_args()
    settings = dict(line.split("=", 1) for line in SETTINGS.read_text().splitlines())
    command = ["/usr/bin/python3", str(BASE / "gemini-domains.py")]
    if args.initialize:
        command.append("--offline")
    domains = run(*command, timeout=60).splitlines()
    if not domains:
        raise ValueError("пустой список Gemini")
    server = settings["SIDE"] == "server"
    ipv6 = server and bool(run("ip", "-6", "route", "show", "default").strip())
    files = render(settings, domains, ipv6)
    previous = {path: path.read_bytes() if path.exists() else None for path in files}
    if files == previous:
        return
    try:
        for path, content in files.items():
            publish(path, content)
        activate(server, args.initialize)
    except (OSError, subprocess.SubprocessError):
        for path, content in previous.items():
            publish(path, content)
        if not args.initialize:
            activate(server, False)
        raise


if __name__ == "__main__":
    main()

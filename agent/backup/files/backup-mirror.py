#!/usr/bin/python3
"""Copy the peer's latest completed age archive over the authenticated AWG tunnel."""
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import shutil
import socket
import sys
import tempfile

PORT = 19459
LOCAL = Path("/var/backups/vpnkit")
MIRROR = Path("/var/backups/vpnkit-peer")


def read_line(stream):
    line = stream.readline(1024)
    if not line.endswith(b"\n"):
        raise ValueError("incomplete mirror header")
    return line.rstrip(b"\n")


def serve(conn, cfg):
    if conn.getpeername()[0] != cfg["peer_ip"]:
        return
    with conn.makefile("rwb", buffering=0) as stream:
        if not hmac.compare_digest(read_line(stream), cfg["key"].encode()):
            return
        for archive in sorted(LOCAL.glob(cfg["node"] + "-*.tar.gz.age"), reverse=True):
            try:
                digest = archive.with_suffix("").with_suffix("").with_suffix(".sha256").read_text().strip()
                file = archive.open("rb")
            except FileNotFoundError:
                continue
            with file:
                header = [archive.name, os.fstat(file.fileno()).st_size, digest]
                conn.sendall(json.dumps(header).encode() + b"\n")
                if stream.read(1) == b"Y":
                    with conn.makefile("wb") as output:
                        shutil.copyfileobj(file, output)
            return
        conn.sendall(b"null\n")


def receive(conn, cfg):
    conn.sendall(cfg["key"].encode() + b"\n")
    with conn.makefile("rb") as stream:
        header = json.loads(read_line(stream))
        if header is None:
            raise RuntimeError("peer has no completed archive")
        name, size, digest = header
        pattern = re.escape(cfg["peer"]) + r"-[0-9]{8}-[0-9]{6}\.tar\.gz\.age"
        if not re.fullmatch(pattern, name) or not re.fullmatch("[a-f0-9]{64}", digest) or size <= 0:
            raise ValueError("invalid archive metadata")
        MIRROR.mkdir(mode=0o700, parents=True, exist_ok=True)
        target = MIRROR / name
        if target.exists() and target.stat().st_size == size:
            with target.open("rb") as existing:
                if hash_stream(existing) == digest:
                    conn.sendall(b"N")
                    return
        if size > shutil.disk_usage(MIRROR).free:
            raise OSError("insufficient space for peer backup")
        conn.sendall(b"Y")
        with tempfile.NamedTemporaryFile(dir=MIRROR, delete=False) as temp:
            tmp = Path(temp.name)
            try:
                computed = hashlib.sha256()
                remaining = size
                while remaining:
                    block = stream.read(min(remaining, 1024 * 1024))
                    if not block:
                        raise ValueError("incomplete archive")
                    remaining -= len(block)
                    computed.update(block)
                    temp.write(block)
                if computed.hexdigest() != digest:
                    raise ValueError("peer archive sha256 mismatch")
                temp.flush()
                os.fsync(temp.fileno())
                os.replace(tmp, target)
            finally:
                tmp.unlink(missing_ok=True)
        archives = sorted(MIRROR.glob(cfg["peer"] + "-*.tar.gz.age"), reverse=True)
        for old in archives[cfg["keep"]:]:
            old.unlink()


def hash_stream(stream):
    digest = hashlib.sha256()
    for block in iter(lambda: stream.read(1024 * 1024), b""):
        digest.update(block)
    return digest.hexdigest()


if __name__ == "__main__":
    cfg = json.loads(Path("/etc/vpnkit/backup-mirror.json").read_text())
    if sys.argv[1] == "serve":
        with socket.socket(fileno=0) as conn:
            conn.settimeout(60)
            serve(conn, cfg)
    else:
        with socket.socket() as conn:
            conn.settimeout(60)
            conn.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, b"awg0\0")
            conn.bind((cfg["local_ip"], 0))
            conn.connect((cfg["peer_ip"], PORT))
            receive(conn, cfg)

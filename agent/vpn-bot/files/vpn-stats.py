#!/usr/bin/env python3
"""Сборщик статистики трафика AmneziaWG и входов Xray (таймер раз в 5 минут).

Счётчики `awg show` обнуляются при перезапуске интерфейса, поэтому копится разница:
снимаем показания, вычитаем предыдущие, кладём приращение в SQLite.
Имя клиента берётся из строки `# name:` перед [Peer] — так их пишет Крот.
База: /var/lib/vpnkit/stats.db (только стандартная библиотека).
"""
import glob
import json
import os
import shlex
import sqlite3
import ssl
import subprocess
import time
import urllib.request

DB = "/var/lib/vpnkit/stats.db"
CONFS = sorted(glob.glob("/etc/amnezia/amneziawg/*.conf"))
KEEP_DAYS = 90
XRAY_API = "127.0.0.1:10085"
XRAY_PROTOCOLS = {"xh-in": "xhttp", "enc-in": "pq", "hy2-in": "hy2", "hy2v-in": "hy2"}
CSQTT_ENV = "/etc/csqtt/csqtt.env"
CSQTT_UNIT = "/etc/systemd/system/csqtt.service"
CSQTT_CERT = "/etc/csqtt/web_cert.pem"


def run(args):
    try:
        p = subprocess.run(args, capture_output=True, text=True, timeout=20)
        return p.returncode, p.stdout.strip()
    except Exception:
        return 1, ""


def peer_names():
    names = {}
    for path in CONFS:
        name = None
        for line in open(path):
            s = line.strip()
            if s.startswith("# name:"):
                name = s.split(":", 1)[1].strip()
            elif s.startswith("PublicKey") and name:
                names[s.split("=", 1)[1].strip()] = name
                name = None
    return names


def collect_xray(db, now):
    def invocation():
        rc, value = run(["systemctl", "show", "xray.service", "--property=InvocationID", "--value"])
        return value if rc == 0 and value and value.strip("0") else None

    instance = invocation()
    if instance is None:
        return
    rc, out = run(["/usr/local/bin/xray", "api", "statsquery", f"--server={XRAY_API}"])
    if rc or invocation() != instance:
        return
    try:
        counters = {item["name"]: int(item.get("value", 0)) for item in json.loads(out).get("stat", [])}
    except (ValueError, TypeError, KeyError, AttributeError):
        return
    for tag, protocol in XRAY_PROTOCOLS.items():
        prefix = f"inbound>>>{tag}>>>traffic>>>"
        rx = counters.get(prefix + "uplink")
        tx = counters.get(prefix + "downlink")
        if rx is None or tx is None or min(rx, tx) < 0:
            continue
        old = db.execute("SELECT instance,rx,tx FROM last_xray WHERE metric=?", (tag,)).fetchone()
        prx, ptx = old[1:] if old and old[0] == instance else (0, 0)
        drx = rx - prx if rx >= prx else rx
        dtx = tx - ptx if tx >= ptx else tx
        if drx or dtx:
            db.execute("INSERT INTO protocol_traffic(ts,protocol,rx,tx) VALUES(?,?,?,?)", (now, protocol, drx, dtx))
        db.execute("INSERT INTO last_xray(metric,instance,rx,tx) VALUES(?,?,?,?) "
                   "ON CONFLICT(metric) DO UPDATE SET instance=excluded.instance,rx=excluded.rx,tx=excluded.tx",
                   (tag, instance, rx, tx))

    names = {key.split(">>>")[1] for key in counters if key.startswith("user>>>") and key.count(">>>") == 3}
    for name in names:
        metric = "user>>>" + name
        rx = counters.get(metric + ">>>traffic>>>uplink", 0)
        tx = counters.get(metric + ">>>traffic>>>downlink", 0)
        if min(rx, tx) < 0:
            continue
        previous = db.execute("SELECT instance,rx,tx FROM last_xray WHERE metric=?", (metric,)).fetchone()
        old_rx, old_tx = previous[1:] if previous and previous[0] == instance else (0, 0)
        delta_rx, delta_tx = rx - old_rx if rx >= old_rx else rx, tx - old_tx if tx >= old_tx else tx
        if delta_rx or delta_tx:
            db.execute("INSERT INTO profile_traffic VALUES (?,?,?,?)", (now, name, delta_rx, delta_tx))
        db.execute("INSERT INTO last_xray VALUES(?,?,?,?) ON CONFLICT(metric) DO UPDATE SET "
                   "instance=excluded.instance,rx=excluded.rx,tx=excluded.tx", (metric, instance, rx, tx))


def csqtt_config():
    """Read the local CSQTT API credentials without trusting arbitrary units."""
    with open(CSQTT_ENV, encoding="utf-8") as file:
        entries = dict(line.strip().split("=", 1) for line in file if line.startswith("CSQTT_MAIN_PASSWORD="))
    key = entries["CSQTT_MAIN_PASSWORD"].strip().strip("\"'")
    with open(CSQTT_UNIT, encoding="utf-8") as file:
        lines = [line.strip()[len("ExecStart="):] for line in file if line.startswith("ExecStart=")]
    if len(lines) != 1:
        raise ValueError("unit")
    args = shlex.split(lines[0])
    if not args or args[0] != "/usr/local/bin/csqtt" or args.count("--web-port") != 1:
        raise ValueError("unit")
    port = int(args[args.index("--web-port") + 1])
    if not key or not 1 <= port <= 65535:
        raise ValueError("config")
    return key, port


def csqtt_name(value):
    """A display-safe, unambiguous client label for the shared traffic table."""
    if not isinstance(value, str):
        return None
    value = " ".join(value.split())
    return f"CSQTT · {value[:48]}" if value else None


def collect_csqtt(db, now):
    """Accumulate CSQTT's monotonic client counters in the normal traffic schema."""
    try:
        key, port = csqtt_config()
        request = urllib.request.Request(f"https://127.0.0.1:{port}/api/clients", headers={"X-API-Key": key})
        context = ssl.create_default_context(cafile=CSQTT_CERT)
        with urllib.request.urlopen(request, timeout=15, context=context) as response:
            clients = json.loads(response.read())
    except (OSError, ValueError, KeyError, IndexError, json.JSONDecodeError, ssl.SSLError):
        return
    if not isinstance(clients, list):
        return
    previous = {row[0]: (row[1], row[2]) for row in db.execute("SELECT peer,rx,tx FROM last_peer")}
    for client in clients:
        if not isinstance(client, dict) or client.get("password") == key or client.get("name") == "Владелец":
            continue
        name = csqtt_name(client.get("name"))
        if not name:
            continue
        try:
            up, down = int(client.get("up") or 0), int(client.get("down") or 0)
        except (TypeError, ValueError):
            continue
        if up < 0 or down < 0:
            continue
        peer = "csq:" + name
        old_up, old_down = previous.get(peer, (up, down))
        delta_up = up - old_up if up >= old_up else up
        delta_down = down - old_down if down >= old_down else down
        if delta_up or delta_down:
            db.execute("INSERT INTO traffic(ts,peer,rx,tx) VALUES(?,?,?,?)", (now, name, delta_up, delta_down))
        db.execute("INSERT INTO last_peer(peer,rx,tx) VALUES(?,?,?) ON CONFLICT(peer) DO UPDATE SET rx=?,tx=?",
                   (peer, up, down, up, down))


def main():
    os.makedirs(os.path.dirname(DB), exist_ok=True)
    db = sqlite3.connect(DB)
    db.executescript("""
    CREATE TABLE IF NOT EXISTS traffic (ts INTEGER NOT NULL, peer TEXT NOT NULL, rx INTEGER NOT NULL, tx INTEGER NOT NULL);
    CREATE INDEX IF NOT EXISTS traffic_ts ON traffic(ts);
    CREATE TABLE IF NOT EXISTS last_peer (peer TEXT PRIMARY KEY, rx INTEGER NOT NULL, tx INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS protocol_traffic (ts INTEGER NOT NULL, protocol TEXT NOT NULL, rx INTEGER NOT NULL, tx INTEGER NOT NULL);
    CREATE INDEX IF NOT EXISTS protocol_traffic_ts ON protocol_traffic(ts);
    CREATE TABLE IF NOT EXISTS last_xray (metric TEXT PRIMARY KEY, instance TEXT NOT NULL, rx INTEGER NOT NULL, tx INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS profile_traffic (ts INTEGER NOT NULL, name TEXT NOT NULL, rx INTEGER NOT NULL, tx INTEGER NOT NULL);
    CREATE INDEX IF NOT EXISTS profile_traffic_name_ts ON profile_traffic(name,ts);
    """)
    names = peer_names()
    prev = {r[0]: (r[1], r[2]) for r in db.execute("SELECT peer,rx,tx FROM last_peer")}
    now = int(time.time())
    for path in CONFS:
        iface = os.path.basename(path)[:-5]
        rc, out = run(["awg", "show", iface, "dump"])
        if rc:
            continue
        for line in out.splitlines()[1:]:  # первая строка — сам интерфейс
            f = line.split("\t")
            if len(f) < 8:
                continue
            pub, rx, tx = f[0], int(f[5] or 0), int(f[6] or 0)
            if pub not in names:  # служебные пиры (каскад) не считаем
                continue
            prx, ptx = prev.get(pub, (0, 0))
            drx = rx - prx if rx >= prx else rx  # счётчик сбросился — берём как есть
            dtx = tx - ptx if tx >= ptx else tx
            if drx or dtx:
                db.execute("INSERT INTO traffic(ts,peer,rx,tx) VALUES(?,?,?,?)", (now, names[pub], drx, dtx))
            db.execute("INSERT INTO last_peer(peer,rx,tx) VALUES(?,?,?) ON CONFLICT(peer) DO UPDATE SET rx=?,tx=?",
                       (pub, rx, tx, rx, tx))
    db.execute("DELETE FROM traffic WHERE ts < ?", (now - KEEP_DAYS * 86400,))
    collect_csqtt(db, now)
    collect_xray(db, now)
    db.execute("DELETE FROM protocol_traffic WHERE ts < ?", (now - KEEP_DAYS * 86400,))
    db.execute("DELETE FROM profile_traffic WHERE ts < ?", (now - KEEP_DAYS * 86400,))
    db.commit()
    db.close()


if __name__ == "__main__":
    main()

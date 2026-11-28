#!/usr/bin/env python3
"""Telegram-бот администратора узла Крот: состояние, клиенты подписки, трафик.

Токен и получатели — те же, что у оповещений мониторинга (/etc/vpnkit/alert.env: TG_TOKEN, TG_CHATS).
Отвечает только тем, чьи chat id перечислены в TG_CHATS. Клиентами подписки управляет через
vpnkit-gen.py (реестр /etc/vpnkit/users.json, тот же, что у команд пульта `krot clients sub …`).
При наличии client-awg бот также может выпускать комбинированные подписки с локальным профилем AWG.
"""
import datetime
import glob
import hashlib
import io
import ipaddress
import json
import os
import re
import shutil
import shlex
import ssl
import sqlite3
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections import defaultdict
from contextlib import closing


ENV = "/etc/vpnkit/alert.env"
GEN = "/usr/local/sbin/vpnkit-gen.py"
STATS_DB = "/var/lib/vpnkit/stats.db"
PANEL_DB = "/var/lib/vpnkit/panel.db"
LIMITS = "/usr/local/sbin/vpnkit-client-limits"
USERS = "/etc/vpnkit/users.json"
AUTOUPDATE = "/usr/local/sbin/autoupdate"
ROUTES = "/usr/local/sbin/vpnkit-routes"
ROLLBACK_COMPONENTS = {"xray", "singbox", "aivpn"}
ROUTE_DOMAIN = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$", re.I)
AIVPN = "/usr/local/bin/aivpn-server"
AIVPN_CONFIG = "/etc/aivpn/server.json"
CSQTT_ENV = "/etc/csqtt/csqtt.env"
CSQTT_UNIT = "/etc/systemd/system/csqtt.service"
CSQTT_CERT = "/etc/csqtt/web_cert.pem"
AIVPN_ID = re.compile(r"[a-f0-9]{16}")
FONT_DIR = "/usr/share/fonts/truetype/dejavu"
NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,32}$")
UNITS = ["xray.service", "sing-box.service", "nginx.service", "dnsmasq.service", "warp-ru.service",
         "telemt.service", "mtproxyl-telemt.service", "vpnkit-panel.service",
         "aivpn-server.service", "csqtt.service", "vk-turn-proxy.service",
         "traffic-guard.timer", "vpnkit-watch.timer", "vpnkit-backup.timer"]
PERIODS = {1: "Сутки", 7: "Неделя", 30: "Месяц"}
PROTOCOLS = {
    "awg": ("AmneziaWG", "#5699f5"),
    "xhttp": ("VLESS XHTTP", "#46c6a4"),
    "pq": ("VLESS PQ", "#f1ad49"),
    "hy2": ("Hysteria2", "#e66a9e"),
}
BACKGROUND, WHITE, MUTED, PANEL = "#16212b", "#f0f5fa", "#a2b4c6", "#22313f"
HEALTH = {
    "active": ("Работает", "#68d5b3"),
    "inactive": ("Остановлен", "#ff9caa"),
    "partial": ("Частично", "#f1ad49"),
    "missing": ("Не установлен", MUTED),
    "unknown": ("Нет данных", "#f1ad49"),
}


def load_env():
    cfg = {}
    with open(ENV) as stream:
        for line in stream:
            k, _, v = line.strip().partition("=")
            if k:
                cfg[k] = v.strip().strip('"')
    return cfg["TG_TOKEN"], {int(x) for x in cfg["TG_CHATS"].split()}


TOKEN, ADMINS = load_env()


def api(method, png=None, **params):
    fields = {k: json.dumps(v) if isinstance(v, (dict, list)) else v for k, v in params.items()}
    headers = {}
    if png is None:
        data = urllib.parse.urlencode(fields).encode()
    else:
        boundary = uuid.uuid4().hex
        parts = [f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'.encode()
                 for key, value in fields.items()]
        parts += [f'--{boundary}\r\nContent-Disposition: form-data; name="snapshot"; filename="dashboard.png"\r\n'
                  'Content-Type: image/png\r\n\r\n'.encode(), png, f'\r\n--{boundary}--\r\n'.encode()]
        data = b"".join(parts)
        headers["Content-Type"] = f"multipart/form-data; boundary={boundary}"
    req = urllib.request.Request(f"https://api.telegram.org/bot{TOKEN}/{method}", data=data, headers=headers)
    with urllib.request.urlopen(req, timeout=70) as r:
        return json.load(r)


def run(cmd, timeout=30):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return p.returncode, (p.stdout + p.stderr).strip()
    except Exception as e:
        return 1, str(e)


def unit_states():
    _, out = run(["systemctl", "show", "--property=Id,LoadState,ActiveState", *UNITS])
    states = dict.fromkeys(UNITS, "unknown")
    for block in out.split("\n\n"):
        fields = dict(line.split("=", 1) for line in block.splitlines() if "=" in line)
        name, load, active = fields.get("Id"), fields.get("LoadState"), fields.get("ActiveState")
        if name not in states:
            continue
        if load == "not-found":
            states[name] = "missing"
        elif active == "active":
            states[name] = "active"
        elif active in {"inactive", "failed"}:
            states[name] = "inactive"
    return states


def status_snapshot():
    with open("/proc/loadavg") as file:
        load = file.read().split()[0]
    with open("/proc/meminfo") as file:
        mem = {line.split(":")[0]: int(line.split()[1]) for line in file}
    with open("/proc/uptime") as file:
        uptime = int(float(file.read().split()[0]) // 60)
    disk = shutil.disk_usage("/")
    used = (mem["MemTotal"] - mem["MemAvailable"]) // 1024
    metrics = [(f"{uptime // 1440} д {uptime // 60 % 24} ч" if uptime >= 1440
                else f"{uptime // 60} ч {uptime % 60} мин", "Время работы"),
               (load, "Нагрузка за 1 минуту"), (f"{used} / {mem['MemTotal'] // 1024} МБ", "Память"),
               (f"{disk.used * 100 // disk.total}%", "Диск")]
    services = unit_states()
    interfaces = {}
    now = int(time.time())
    for path in sorted(glob.glob("/etc/amnezia/amneziawg/*.conf")):
        name = os.path.basename(path)[:-5]
        client = name not in {"awg0", "awgw"}
        if not client:
            try:
                with open(path) as config:
                    client = config.readline().startswith("# vpnkit client-awg ")
            except OSError:
                pass
        rc, out = run(["awg", "show", name, "latest-handshakes"])
        times = [line.split("\t")[-1] for line in out.splitlines()]
        recent = sum(stamp.isdecimal() and 0 <= now - int(stamp) <= 180 for stamp in times) if rc == 0 else 0
        interfaces[name] = ("active" if rc == 0 else "inactive", recent, client)
    return metrics, services, interfaces


def protocol_states(services, interfaces):
    awg = {state for state, _, client in interfaces.values() if client}
    awg_state = "partial" if len(awg) > 1 else next(iter(awg), "missing")
    xray, nginx, sing_box = (services[name] for name in ("xray.service", "nginx.service", "sing-box.service"))

    def with_dependency(primary, dependency):
        if primary != "active" or dependency == "active":
            return primary
        return "unknown" if dependency == "unknown" else "inactive"

    proxy = [services[name] for name in ("mtproxyl-telemt.service", "telemt.service")]
    proxy_state = next((state for state in ("active", "inactive", "unknown") if state in proxy), "missing")
    return [
        (*PROTOCOLS["awg"], awg_state),
        (*PROTOCOLS["xhttp"], with_dependency(xray, nginx)),
        (*PROTOCOLS["pq"], xray),
        (*PROTOCOLS["hy2"], with_dependency(sing_box, xray)),
        ("Прокси Telegram", "#5ac5ed", proxy_state),
    ]


def status_text(metrics, services, interfaces):
    lines = [f"{label}: {value}" for value, label in metrics]
    lines += ["", "Службы"]
    lines += [f"{name.removesuffix('.service')}: {HEALTH[state][0]}"
              for name, state in services.items() if state != "missing"]
    if interfaces:
        lines += ["", "Интерфейсы AmneziaWG"]
        for name, (state, recent, _) in interfaces.items():
            handshakes = f" · пиров с рукопожатием за 3 мин: {recent}" if state == "active" else ""
            lines.append(f"{name}: {HEALTH[state][0]}{handshakes}")
    return "\n".join(lines)


def sub_names():
    rc, out = run([GEN, "list"])
    return out.split() if rc == 0 else []


def awg_peers():
    res = {}
    for c in sorted(glob.glob("/etc/amnezia/amneziawg/*.conf")):
        name = None
        for line in open(c):
            s = line.strip()
            if s.startswith("# name:"):
                name = s.split(":", 1)[1].strip()
            elif s.startswith("PublicKey") and name:
                res.setdefault(name, []).append(os.path.basename(c)[:-5])
                name = None
    return res


def fmt_bytes(n):
    for u in ("Б", "КБ", "МБ", "ГБ", "ТБ"):
        if n < 1024 or u == "ТБ":
            return f"{n:.0f} {u}" if u == "Б" else f"{n:.1f} {u}"
        n /= 1024


def traffic(days, now=None):
    now = time.time() if now is None else now
    today = datetime.datetime.fromtimestamp(now).date()
    if days == 1:
        keys = list(range(int(now) // 3600 - 23, int(now) // 3600 + 1))
        labels = [datetime.datetime.fromtimestamp(key * 3600).strftime("%H:%M") for key in keys]
        cutoff = keys[0] * 3600
        bucket = "ts / 3600"
    else:
        dates = [today - datetime.timedelta(days=offset) for offset in range(days - 1, -1, -1)]
        keys = [day.isoformat() for day in dates]
        labels = [day.strftime("%d.%m") for day in dates]
        cutoff = int(datetime.datetime.combine(dates[0], datetime.time()).timestamp())
        bucket = "date(ts, 'unixepoch', 'localtime')"
    bins = {key: defaultdict(int) for key in keys}
    peers = defaultdict(lambda: [0, 0])
    if os.path.isfile(STATS_DB):
        with closing(sqlite3.connect(f"file:{STATS_DB}?mode=ro", uri=True)) as db:
            rows = db.execute(f"SELECT {bucket}, peer, SUM(rx), SUM(tx) FROM traffic "
                              "WHERE ts BETWEEN ? AND ? GROUP BY 1, peer", (cutoff, int(now)))
            for key, peer, rx, tx in rows:
                bins[key]["awg"] += rx + tx
                peers[peer][0] += rx
                peers[peer][1] += tx
            # После обновления бот может открыть старую базу до первого запуска сборщика.
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='protocol_traffic'").fetchone():
                rows = db.execute(f"SELECT {bucket}, protocol, SUM(rx + tx) FROM protocol_traffic "
                                  "WHERE ts BETWEEN ? AND ? GROUP BY 1, protocol", (cutoff, int(now)))
                for key, protocol, total in rows:
                    if protocol in PROTOCOLS and protocol != "awg":
                        bins[key][protocol] += total
    return labels, list(bins.values()), peers


def stats_text(days):
    _, _, peers = traffic(days)
    lines = [f"AmneziaWG · {PERIODS[days]}"]
    if not peers:
        return lines[0] + "\nЗа этот период трафика нет."
    rows = sorted(peers.items(), key=lambda item: (-sum(item[1]), item[0]))
    for peer, (rx, tx) in rows[:25]:
        lines.append(f"{peer[:48]}: ↓ {fmt_bytes(tx)}  ↑ {fmt_bytes(rx)}")
    if len(rows) > 25:
        lines.append(f"Показано 25 из {len(rows)}")
    lines.append(f"Всего: {fmt_bytes(sum(sum(values) for values in peers.values()))}")
    return "\n".join(lines)


def dashboard_canvas(height):
    from PIL import Image, ImageDraw, ImageFont

    image = Image.new("RGB", (760, height), BACKGROUND)
    draw = ImageDraw.Draw(image)

    def text(x, y, value, size, color=WHITE, bold=False, anchor="lt"):
        suffix = "-Bold" if bold else ""
        font = ImageFont.truetype(f"{FONT_DIR}/DejaVuSans{suffix}.ttf", size)
        draw.text((x, y), value, fill=color, font=font, anchor=anchor)

    def box(x, y, width, height, color=PANEL, radius=18):
        draw.rounded_rectangle((x, y, x + width, y + height), radius, fill=color)

    return image, draw, text, box


def as_png(image):
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def status_card(metrics, protocols):
    image, draw, text, box = dashboard_canvas(600)
    text(28, 28, "Крот · Состояние", 36, bold=True)
    for index, (value, label) in enumerate(metrics):
        x, y = 28 + (index % 2) * 359, 86 + (index // 2) * 103
        box(x, y, 345, 90)
        text(x + 20, y + 14, value, 32, bold=True)
        text(x + 20, y + 56, label, 20, MUTED)
    text(28, 312, "ПРОТОКОЛЫ И ПРОКСИ", 21, MUTED, True)
    box(28, 350, 704, 222)
    for index, (label, color, state) in enumerate(protocols):
        y = 350 + index * 44
        if index:
            draw.line((47, y, 713, y), fill="#344451")
        box(48, y + 16, 12, 12, color, 4)
        text(73, y + 22, label, 22, anchor="lm")
        message, state_color = HEALTH[state]
        text(711, y + 22, message, 20, state_color, anchor="rm")
    return as_png(image)


def traffic_card(days, labels, bins, active, registered):
    image, draw, text, box = dashboard_canvas(654)
    selected = "#356a9e"
    totals = {protocol: sum(values.get(protocol, 0) for values in bins) for protocol in PROTOCOLS}
    text(28, 28, "Крот · Трафик", 36, bold=True)
    for index, (period, label) in enumerate(PERIODS.items()):
        x = 28 + 238 * index
        box(x, 86, 228, 48, selected if days == period else PANEL, 13)
        text(x + 114, 110, label, 23, anchor="mm")
    box(28, 154, 345, 103)
    box(387, 154, 345, 103)
    text(48, 174, fmt_bytes(sum(totals.values())), 37, bold=True)
    text(48, 223, "Трафик за период", 20, MUTED)
    text(407, 174, f"{active} из {registered}", 37, bold=True)
    text(407, 223, "Профили AWG с трафиком", 20, MUTED)
    text(28, 287, "ТРАФИК ПО ЧАСАМ" if days == 1 else "ТРАФИК ПО ДНЯМ", 21, MUTED, True)
    box(28, 325, 704, 225)
    left, right, baseline = 52, 708, 508
    step = (right - left) / len(bins)
    peak = max((sum(values.values()) for values in bins), default=0)
    if peak:
        for y in (371, 438, baseline):
            draw.line((left, y, right, y), fill="#344451", width=1)
        for index, values in enumerate(bins):
            total = sum(values.values())
            if not total:
                continue
            width = min(58, step * 0.74)
            x = left + (index + 0.5) * step - width / 2
            scale = max(2, round(total * 153 / peak)) / total
            cumulative, bottom = 0, 0
            for protocol, (_, color) in PROTOCOLS.items():
                cumulative += values.get(protocol, 0)
                top = round(cumulative * scale)
                if top > bottom:
                    box(x, baseline - top, width, top - bottom, color, min(5, (top - bottom) // 2))
                bottom = top
    else:
        text(380, 421, "За этот период трафика нет", 24, MUTED, anchor="mm")
    for i in sorted({round(i * (len(labels) - 1) / 4) for i in range(5)}):
        x = max(58, min(702, left + (i + 0.5) * step))
        text(x, 524, labels[i], 16, MUTED, anchor="mt")
    for index, (protocol, (label, color)) in enumerate(PROTOCOLS.items()):
        x, y = 28 + (index % 2) * 359, 575 + (index // 2) * 37
        box(x, y, 15, 15, color, 4)
        text(x + 27, y - 4, f"{label}  {fmt_bytes(totals[protocol])}", 21)
    return as_png(image)


def card_text(name):
    rc, out = run([GEN, "show", name])
    if rc:
        return out, None
    c = json.loads(out)
    lines = [f"Клиент {name}"]
    owner, device = profile_meta(name)
    if owner:
        lines.append(f"Владелец: {owner}")
    if device:
        lines.append(f"Устройство: {device}")
    if c.get("awg_managed"):
        limit = awg_limit(name)
        if limit:
            lines.append(f"Лимит AWG: ↓ {limit['down']:g} / ↑ {limit['up']:g} Мбит/с (0 — без ограничения)")
    if c.get("disabled"):
        lines += ["", "⛔ Профиль отключён: ссылки и доступ отозваны."]
        if c.get("awg_external"):
            lines.append("Внешний профиль AmneziaWG управляется вне Крота и не отключается здесь.")
        return "\n".join(lines), c
    if c.get("compat_url"):
        lines += ["", "Единая подписка INCY с AmneziaWG:", c["sub_url"],
                  "", "Подписка без AWG:", c["compat_url"]]
    elif c.get("sub_url"):
        lines += ["", "Подписка (Happ, v2rayNG, Hiddify):", c["sub_url"]]
    if c.get("amnezia_url"):
        lines += ["", "Профиль AmneziaVPN:", c["amnezia_url"]]
    if c.get("incy_url"):
        lines += ["", "Открыть в INCY:", c["incy_url"]]
    for k, v in (c.get("routing") or {}).items():
        lines.append(f"Маршруты {k}: {v}")
    return "\n".join(lines), c


def profile_meta(name):
    """Optional panel metadata; absence of the panel database is normal."""
    try:
        profile = json.load(open(USERS))["clients"][name]["uuid"]
        with closing(sqlite3.connect(f"file:{PANEL_DB}?mode=ro", uri=True, timeout=2)) as db:
            row = db.execute("SELECT owner,device FROM profile_meta WHERE profile=?", (profile,)).fetchone()
    except (OSError, KeyError, ValueError, TypeError, sqlite3.Error):
        return "", ""
    return row if row else ("", "")


def awg_limit(name):
    try:
        rc, raw = run([LIMITS, "show", name], timeout=30)
        value = json.loads(raw)
        if rc == 0 and value.get("name") == name and all(type(value.get(k)) in (int, float) and value[k] >= 0 for k in ("down", "up")):
            return value
    except (OSError, ValueError, TypeError):
        pass
    return None


def button(text, callback, style=None):
    return {"text": text, "callback_data": callback, **({"style": style} if style else {})}


def menu(section=None, days=7):
    nav = [button("👥 Клиенты", "clients", "primary" if section == "clients" else None),
           button("📊 Трафик", "st:7", "primary" if section == "traffic" else None),
           button("⚙ Состояние", "status", "primary" if section == "status" else None)]
    rows = []
    if section == "traffic":
        rows = [[button(label, f"st:{period}", "primary" if days == period else None)
                 for period, label in PERIODS.items()],
                [button("↻ Обновить", f"st:{days}"), button("Профили AWG", f"sd:{days}")]]
    elif section == "status":
        rows = [[button("↻ Обновить", "status"), button("Подробности", "status:details")],
                [button("Обновления", "updates"), button("Маршруты", "routes")]]
        if os.access("/usr/local/sbin/vpnkit-versions", os.X_OK):
            rows.append([button("Версии компонентов", "status:versions")])
    return {"inline_keyboard": rows + [nav]}


def update_status():
    rc, raw = run([AUTOUPDATE, "status", "--json"], timeout=30)
    if rc:
        return None
    try:
        status = json.loads(raw)
        if not isinstance(status.get("paused"), bool) or not isinstance(status.get("versions"), dict):
            return None
        return status
    except (TypeError, ValueError):
        return None


def update_text(status):
    lines = ["Автообновления: " + ("приостановлены" if status["paused"] else "включены")]
    versions = status.get("versions", {})
    for name, data in sorted(versions.items()):
        if isinstance(data, dict) and isinstance(data.get("installed"), str):
            lines.append(f"{name}: {data['installed']}")
    if status.get("trial"):
        lines.append("Пробная загрузка ядра ожидает проверки.")
    events = status.get("events", [])
    if events and isinstance(events[-1], dict):
        message = events[-1].get("text") or events[-1].get("message") or events[-1].get("event")
        if isinstance(message, str):
            lines.append("Последнее: " + message[:180])
    return "\n".join(lines)


def route_value(value):
    value = value.strip().rstrip(".")
    try:
        network = ipaddress.IPv4Network(value, strict=False)
        if network.prefixlen == 0:
            raise ValueError
        return str(network)
    except ipaddress.AddressValueError:
        domain = value.encode("idna").decode("ascii").lower()
        if not ROUTE_DOMAIN.fullmatch(domain) or len(domain) > 253:
            raise ValueError("route")
        return domain


def routes_view():
    rc, raw = run([ROUTES, "list"], timeout=30)
    try:
        data = json.loads(raw)
        domains, networks = data["domains"], data["networks"]
        if rc or not all(isinstance(values, list) and all(isinstance(v, str) for v in values)
                         for values in (domains, networks)):
            raise ValueError
    except (TypeError, ValueError, KeyError):
        return "Пользовательские маршруты недоступны."
    body = ["Пользовательские маршруты"]
    if domains: body.append("Домены: " + ", ".join(domains))
    if networks: body.append("Сети: " + ", ".join(networks))
    if len(body) == 1: body.append("Нет правил.")
    return "\n".join(body)[:3800]


def clients_view():
    names, peers = sub_names(), awg_peers()
    rows = [[{"text": n, "callback_data": f"c:{n}"}] for n in names]
    rows.append([button("➕ Новый клиент подписки", "add", "success")])
    if os.path.isfile(AIVPN_CONFIG) and os.access(AIVPN, os.X_OK):
        rows.append([button("AIVPN", "ai:menu")])
    if os.path.isfile(CSQTT_ENV) and os.path.isfile(CSQTT_UNIT):
        rows.append([button("CSQTT", "cs:menu")])
    text = f"Клиенты подписки: {len(names)}\nПрофили AmneziaWG: {len(peers)}"
    if peers:
        text += "\n" + ", ".join(sorted(peers))
    return text, {"inline_keyboard": rows + menu("clients")["inline_keyboard"]}


def send(chat, text, kb=None):
    p = {"chat_id": chat, "text": text, "disable_web_page_preview": True}
    if chat > 0 and kb and "inline_keyboard" in kb:
        try:
            with open("/etc/vpnkit/panel.url") as file:
                panel = file.read().strip()
        except FileNotFoundError:
            panel = ""
        if panel.startswith("https://"):
            kb = {"inline_keyboard": [*kb["inline_keyboard"],
                                      [{"text": "Панель", "web_app": {"url": panel}}]]}
    if kb:
        p["reply_markup"] = kb
    api("sendMessage", **p)


def send_dashboard(chat, png, caption, keyboard, message):
    if message and message.get("photo"):
        try:
            api("editMessageMedia", png=png, chat_id=chat, message_id=message["message_id"],
                media={"type": "photo", "media": "attach://snapshot", "caption": caption}, reply_markup=keyboard)
            return
        except urllib.error.HTTPError as error:
            if error.code != 400:
                raise
            if b"message is not modified" in error.read():
                return
    api("sendPhoto", png=png, chat_id=chat, photo="attach://snapshot", caption=caption, reply_markup=keyboard)


def show_traffic(chat, days, message=None):
    try:
        labels, bins, peers = traffic(days)
        registered = awg_peers().keys()
        active = len(registered & peers.keys())
        png = traffic_card(days, labels, bins, active, len(registered))
    except (sqlite3.Error, OSError, ImportError):
        send(chat, "Не удалось загрузить статистику трафика.", menu("traffic", days))
        return
    totals = {protocol: sum(values.get(protocol, 0) for values in bins) for protocol in PROTOCOLS}
    caption = (f"Трафик · {PERIODS[days]}\n"
               f"Всего: {fmt_bytes(sum(totals.values()))} · Профили AWG: {active} из {len(registered)}\n"
               + "\n".join(f"{label}: {fmt_bytes(totals[key])}" for key, (label, _) in PROTOCOLS.items()))
    send_dashboard(chat, png, caption, menu("traffic", days), message)


def show_status(chat, message=None, details=False):
    keyboard = menu("status")
    try:
        metrics, services, interfaces = status_snapshot()
    except (OSError, ValueError, KeyError):
        send(chat, "Не удалось прочитать состояние узла.", keyboard)
        return
    if details:
        send(chat, status_text(metrics, services, interfaces), keyboard)
        return
    protocols = protocol_states(services, interfaces)
    try:
        png = status_card(metrics, protocols)
    except (OSError, ImportError):
        send(chat, status_text(metrics, services, interfaces), keyboard)
        return
    caption = "\n".join(["Состояние служб на узле", *(f"{label}: {value}" for value, label in metrics),
                         *(f"{label}: {HEALTH[state][0]}" for label, _, state in protocols)])
    send_dashboard(chat, png, caption, keyboard, message)


def aivpn_command(action, value=None):
    if action not in ("list-clients", "add-client", "show-client", "remove-client"):
        raise ValueError("action")
    if not os.path.isfile(AIVPN_CONFIG) or not os.access(AIVPN, os.X_OK):
        return 1, "AIVPN не установлен."
    if action == "add-client" and (not isinstance(value, str) or not NAME_RE.fullmatch(value)):
        return 1, "Неверное имя клиента."
    if action in ("show-client", "remove-client") and (not isinstance(value, str) or not AIVPN_ID.fullmatch(value)):
        return 1, "Неверный ID клиента."
    cmd = [AIVPN, "--config", AIVPN_CONFIG, "--" + action]
    if value is not None:
        cmd.append(value)
    return run(cmd, timeout=30)


def aivpn_menu():
    return {"inline_keyboard": [[button("Список", "ai:list"), button("Создать", "ai:add")],
                                [button("Показать ключ", "ai:show"), button("Отозвать", "ai:remove")],
                                [button("← Клиенты", "clients")]]}


def aivpn_result(chat, action, value=None):
    rc, out = aivpn_command(action, value)
    if rc:
        send(chat, "Команда AIVPN не выполнена. Проверьте наличие клиента и состояние модуля.", aivpn_menu())
    elif action in ("add-client", "show-client"):
        key = next((line.strip() for line in out.splitlines() if line.strip().startswith("aivpn://")), None)
        if key:
            send(chat, f"AIVPN · {value}\n{key}", aivpn_menu())
        else:
            send(chat, "Команда выполнена, но ссылка не получена. Проверьте настройки AIVPN; клиент мог быть создан.", aivpn_menu())
    elif action == "list-clients":
        send(chat, (out[:3500] + "\nСписок сокращён." if len(out) > 3500 else out) or "Клиентов нет.", aivpn_menu())
    else:
        send(chat, "Клиент AIVPN отозван.", aivpn_menu())


def csqtt_config():
    with open(CSQTT_ENV) as file:
        entries = dict(line.strip().split("=", 1) for line in file if line.startswith("CSQTT_MAIN_PASSWORD="))
    key = entries["CSQTT_MAIN_PASSWORD"].strip().strip("\"'")
    with open(CSQTT_UNIT) as file:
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


def csqtt_call(method, path, body=None):
    key, port = csqtt_config()
    request = urllib.request.Request(f"https://127.0.0.1:{port}" + path, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"X-API-Key": key, "Content-Type": "application/json"})
    context = ssl.create_default_context(cafile=CSQTT_CERT)
    with urllib.request.urlopen(request, timeout=15, context=context) as response:
        if response.headers.get("X-CSQTT-Reload-Error"):
            raise ValueError("reload")
        raw = response.read()
        return json.loads(raw) if raw else {}


def csqtt_clients():
    key, _ = csqtt_config()
    data = csqtt_call("GET", "/api/clients")
    if not isinstance(data, list):
        raise ValueError("clients")
    return [c for c in data if isinstance(c, dict) and isinstance(c.get("password"), str)
            and c["password"] and c["password"] != key and c.get("name") != "Владелец"]


def csqtt_id(client):
    return hashlib.sha256(client["password"].encode()).hexdigest()[:20]


def csqtt_menu():
    return {"inline_keyboard": [[button("Список клиентов", "cs:list"), button("Создать", "cs:add")],
                                [button("← Клиенты", "clients")]]}


def csqtt_view(chat, ident):
    matches = [c for c in csqtt_clients() if csqtt_id(c) == ident]
    if len(matches) != 1:
        raise ValueError("client")
    c = matches[0]
    link = c.get("link") or "Ссылка недоступна"
    send(chat, f"CSQTT · {c.get('name', '')}\n{link}", {"inline_keyboard": [
        [button("Отключить" if c.get("active") else "Включить", f"cs:toggle:{ident}"),
         button("Сбросить привязку", f"cs:unbind:{ident}")],
        [button("Удалить", f"cs:delete:{ident}", "danger"), button("← CSQTT", "cs:menu")]]})


def csqtt_action(chat, data):
    try:
        if data == "cs:menu":
            send(chat, "Клиенты CSQTT", csqtt_menu())
        elif data == "cs:list":
            clients = csqtt_clients()
            rows = [[button(str(c.get("name") or "Без имени")[:40], "cs:view:" + csqtt_id(c))]
                    for c in clients[:50]]
            send(chat, "Клиенты CSQTT" + (" (показаны первые 50)" if len(clients) > 50 else ""),
                 {"inline_keyboard": rows + csqtt_menu()["inline_keyboard"]})
        elif data == "cs:add":
            send(chat, "Имя нового клиента CSQTT:", {"force_reply": True})
        else:
            parts = data.split(":")
            if len(parts) != 3 or not re.fullmatch(r"[a-f0-9]{20}", parts[2]):
                raise ValueError("action")
            action, ident = parts[1:]
            if action == "view":
                csqtt_view(chat, ident)
            elif action == "delete":
                send(chat, "Удалить клиента CSQTT?", {"inline_keyboard": [[
                    button("Да, удалить", f"cs:confirm:{ident}", "danger"), button("Отмена", f"cs:view:{ident}")]]})
            elif action in ("toggle", "unbind", "confirm"):
                matches = [c for c in csqtt_clients() if csqtt_id(c) == ident]
                if len(matches) != 1:
                    raise ValueError("client")
                client_ref = urllib.parse.quote(matches[0]["password"], safe="")
                suffix = "" if action == "confirm" else "/" + action
                csqtt_call("DELETE" if action == "confirm" else "POST", "/api/clients/" + client_ref + suffix)
                if action == "confirm":
                    send(chat, "Клиент CSQTT удалён.", csqtt_menu())
                else:
                    csqtt_view(chat, ident)
            else:
                raise ValueError("action")
    except (OSError, ValueError, KeyError, TypeError, IndexError, urllib.error.URLError):
        send(chat, "Результат команды CSQTT не подтверждён. Проверьте состояние модуля и список клиентов.", csqtt_menu())


def on_callback(cb):
    chat = cb["message"]["chat"]["id"]
    data = cb["data"]
    api("answerCallbackQuery", callback_query_id=cb["id"])
    if data == "main":
        send(chat, "Крот: что показать?", menu())
    elif data == "status":
        show_status(chat, cb["message"])
    elif data == "status:details":
        show_status(chat, details=True)
    elif data == "status:versions":
        rc, out = run(["/usr/local/sbin/vpnkit-versions"])
        send(chat, out[:3800] if rc == 0 and out else "Не удалось получить версии компонентов.", menu("status"))
    elif data == "updates":
        status = update_status()
        if not status:
            send(chat, "Статус автообновлений недоступен.", menu("status"))
            return
        toggle = "resume" if status["paused"] else "pause"
        send(chat, update_text(status), {"inline_keyboard": [
            [button("Возобновить" if status["paused"] else "Приостановить", f"up:{toggle}")],
            [button("Откат Xray", "ur:xray", "danger"), button("Откат sing-box", "ur:singbox", "danger")],
            [button("Откат AIVPN", "ur:aivpn", "danger")], [button("← Состояние", "status")]]})
    elif data.startswith("up:"):
        action = data[3:]
        if action not in {"pause", "resume"}:
            return
        rc, _ = run([AUTOUPDATE, action], timeout=30)
        status = update_status()
        send(chat, update_text(status) if rc == 0 and status else "Команда автообновлений не подтверждена.", menu("status"))
    elif data.startswith("ur:"):
        component = data[3:]
        if component not in ROLLBACK_COMPONENTS:
            return
        send(chat, f"Откатить {component}? Будет восстановлена предыдущая версия и перезапущены её службы.",
             {"inline_keyboard": [[button("Да, выполнить откат", f"UR:{component}", "danger"),
                                    button("Отмена", "updates")]]})
    elif data.startswith("UR:"):
        component = data[3:]
        if component not in ROLLBACK_COMPONENTS:
            return
        # A transient systemd scope isolates the maintenance work from the bot service.
        rc, out = run(["systemd-run", "--quiet", "--wait", "--collect", f"--unit=vpnkit-rollback-{component}",
                       AUTOUPDATE, "rollback", component], timeout=240)
        send(chat, (f"Откат {component} выполнен." if rc == 0 else
                    f"Откат {component} не подтверждён: {out[:300]}"), menu("status"))
    elif data == "routes":
        send(chat, routes_view(), {"inline_keyboard": [
            [button("Добавить", "rt:add"), button("Удалить", "rt:del")], [button("← Состояние", "status")]]})
    elif data in {"rt:add", "rt:del"}:
        prompt = "Правило маршрута для добавления (домен или IPv4-сеть):" if data == "rt:add" else "Правило маршрута для удаления (домен или IPv4-сеть):"
        send(chat, prompt, {"force_reply": True})
    elif data == "clients":
        send(chat, *clients_view())
    elif data in {f"st:{period}" for period in PERIODS}:
        show_traffic(chat, int(data[3:]), cb["message"])
    elif data in {f"sd:{period}" for period in PERIODS}:
        days = int(data[3:])
        send(chat, stats_text(days), menu("traffic", days))
    elif data.startswith("cs:"):
        if chat <= 0 or cb["from"]["id"] != chat:
            send(chat, "Управление CSQTT доступно в личном чате.")
            return
        csqtt_action(chat, data)
    elif data.startswith("ai:"):
        if chat <= 0 or cb["from"]["id"] != chat:
            send(chat, "Управление AIVPN доступно в личном чате.")
            return
        if data == "ai:menu":
            send(chat, "Клиенты AIVPN. Для просмотра и отзыва используйте ID из списка.", aivpn_menu())
        elif data == "ai:list":
            aivpn_result(chat, "list-clients")
        elif data in ("ai:add", "ai:show", "ai:remove"):
            prompts = {"ai:add": "Имя нового клиента AIVPN:", "ai:show": "ID клиента AIVPN для показа:",
                       "ai:remove": "ID клиента AIVPN для отзыва:"}
            send(chat, prompts[data], {"force_reply": True})
        elif data.startswith("ai:confirm:"):
            aivpn_result(chat, "remove-client", data[len("ai:confirm:"):])
    elif data == "add":
        if os.path.isfile("/etc/vpnkit/client-awg.env"):
            send(chat, "Какую подписку создать?", {"inline_keyboard": [
                [button("Подписка", "add:standard"), button("Подписка + AWG", "add:awg")],
                [button("Отмена", "clients")]]})
        else:
            send(chat, "Имя нового клиента (латиница, цифры, . _ -):", {"force_reply": True})
    elif data in ("add:standard", "add:awg"):
        if data == "add:awg" and not os.path.isfile("/etc/vpnkit/client-awg.env"):
            send(chat, "Модуль клиентского AWG не установлен.", menu("clients"))
            return
        prompt = "Имя нового клиента с AWG" if data == "add:awg" else "Имя нового клиента"
        send(chat, prompt + " (латиница, цифры, . _ -):", {"force_reply": True})
    elif data.startswith("c:"):
        name = data[2:]
        text, card = card_text(name)
        rows = [[button("▶️ Включить" if card and card.get("disabled") else "⏸ Отключить", f"v:{name}"),
                 button("🗑 Удалить", f"d:{name}", "danger")], [button("← Клиенты", "clients")]]
        if os.path.isfile("/etc/vpnkit/mtproxy.env"):
            rows.insert(0, [button("Прокси Telegram", f"tg:{name}")])
        send(chat, text, {"inline_keyboard": rows})
    elif data.startswith("v:"):
        name = data[2:]
        if not NAME_RE.fullmatch(name):
            return
        text, card = card_text(name)
        if card is None:
            send(chat, text, menu("clients"))
            return
        action = "enable" if card.get("disabled") else "disable"
        rc, out = run([GEN, action, name], timeout=150)
        if rc:
            send(chat, "Не удалось изменить состояние профиля. Проверьте состояние модулей.", menu("clients"))
            return
        text, _ = card_text(name)
        send(chat, text, {"inline_keyboard": [[button("← Клиент", f"c:{name}")]]})
    elif data.startswith("tg:"):
        if chat <= 0 or cb["from"]["id"] != chat:
            send(chat, "Управление прокси доступно в личном чате.")
            return
        name = data[3:]
        if not NAME_RE.fullmatch(name):
            return
        rc, out = run([GEN, "tg-show", name])
        if rc:
            send(chat, f"Прокси для {name} не найден или модуль недоступен.", {"inline_keyboard": [
                [button("Создать прокси", f"ta:{name}"), button("← Клиент", f"c:{name}")]]})
        else:
            try:
                link = json.loads(out)["https"]
            except (ValueError, KeyError, TypeError):
                send(chat, "Не удалось прочитать ссылку прокси.", menu("clients"))
                return
            send(chat, f"Прокси Telegram · {name}\n{link}", {"inline_keyboard": [
                [button("Удалить прокси", f"td:{name}", "danger"), button("← Клиент", f"c:{name}")]]})
    elif data.startswith(("ta:", "td:", "tD:")):
        if chat <= 0 or cb["from"]["id"] != chat:
            send(chat, "Управление прокси доступно в личном чате.")
            return
        name = data[3:]
        if not NAME_RE.fullmatch(name) or not os.path.isfile("/etc/vpnkit/mtproxy.env"):
            send(chat, "Неверное имя или модуль прокси недоступен.", menu("clients"))
            return
        if data.startswith("td:"):
            send(chat, f"Удалить прокси Telegram для {name}?", {"inline_keyboard": [[
                button("Да, удалить", f"tD:{name}", "danger"), button("Отмена", f"tg:{name}")]]})
            return
        rc, out = run([GEN, "tg-add" if data.startswith("ta:") else "tg-del", name], timeout=120)
        if rc:
            send(chat, "Команда прокси не выполнена. Проверьте состояние модуля и имя клиента.", menu("clients"))
        elif data.startswith("ta:"):
            try:
                link = json.loads(out)["https"]
            except (ValueError, KeyError, TypeError):
                send(chat, "Прокси создан, но ссылка не получена. Откройте его карточку.", menu("clients"))
                return
            send(chat, f"Прокси Telegram · {name}\n{link}", menu("clients"))
        else:
            send(chat, "Прокси Telegram удалён.", menu("clients"))
    elif data.startswith("d:"):
        name = data[2:]
        send(chat, f"Удалить клиента {name}? Его подписка перестанет работать.",
             {"inline_keyboard": [[button("Да, удалить", f"D:{name}", "danger"),
                                   button("Отмена", "clients")]]})
    elif data.startswith("D:"):
        rc, out = run([GEN, "del", data[2:]], timeout=120)
        send(chat, out, menu())


def on_message(m):
    chat = m["chat"]["id"]
    text = (m.get("text") or "").strip()
    reply = (m.get("reply_to_message") or {}).get("text", "")
    if reply in ("Правило маршрута для добавления (домен или IPv4-сеть):", "Правило маршрута для удаления (домен или IPv4-сеть):"):
        try:
            value = route_value(text)
        except (UnicodeError, ValueError):
            send(chat, "Укажите домен или IPv4-сеть (не 0.0.0.0/0).", menu("status"))
            return
        action = "add" if reply.startswith("Правило маршрута для добавления") else "del"
        rc, _ = run([ROUTES, action, value], timeout=120)
        send(chat, routes_view() if rc == 0 else "Правило маршрутизации не применено.", menu("status"))
        return
    if reply == "Имя нового клиента CSQTT:":
        if chat <= 0 or m.get("from", {}).get("id") != chat:
            return
        if not NAME_RE.fullmatch(text):
            send(chat, "Имя: латиница, цифры, . _ -, до 32 знаков.", csqtt_menu())
            return
        try:
            result = csqtt_call("POST", "/api/clients", {"name": text, "days": 0, "hash": "", "workers": 0})
            link = result.get("link")
            if result.get("reload_error") or not link:
                send(chat, "Клиент мог быть создан, но выдача не подтверждена. Проверьте список CSQTT.", csqtt_menu())
            else:
                send(chat, f"CSQTT · {text}\n{link}", csqtt_menu())
        except (OSError, ValueError, KeyError, TypeError, IndexError, urllib.error.URLError):
            send(chat, "Создание CSQTT не подтверждено. Проверьте список клиентов и состояние модуля.", csqtt_menu())
    elif reply in ("Имя нового клиента AIVPN:", "ID клиента AIVPN для показа:", "ID клиента AIVPN для отзыва:"):
        if chat <= 0 or m.get("from", {}).get("id") != chat:
            return
        if reply == "Имя нового клиента AIVPN:":
            aivpn_result(chat, "add-client", text)
        elif not AIVPN_ID.fullmatch(text):
            send(chat, "Укажите ID из списка: 16 строчных шестнадцатеричных символов.", aivpn_menu())
        elif reply == "ID клиента AIVPN для показа:":
            aivpn_result(chat, "show-client", text)
        else:
            send(chat, f"Отозвать клиента AIVPN {text}?", {"inline_keyboard": [[
                button("Да, отозвать", f"ai:confirm:{text}", "danger"), button("Отмена", "ai:menu")]]})
    elif reply.startswith("Имя нового клиента"):
        if not NAME_RE.match(text):
            send(chat, "Имя: латиница, цифры, . _ -, до 32 знаков.", menu())
            return
        action = "add-local-awg" if reply.startswith("Имя нового клиента с AWG (") else "add"
        rc, out = run([GEN, action, text], timeout=150)
        if rc:
            send(chat, out, menu())
        else:
            card, _ = card_text(text)
            send(chat, "Готово.\n\n" + card, menu())
    elif text.startswith("/status"):
        show_status(chat)
    elif text.startswith("/clients"):
        send(chat, *clients_view())
    elif text.startswith("/stats"):
        show_traffic(chat, 7)
    else:
        send(chat, "Крот: что показать?", menu())


def main():
    try:
        api("setMyCommands", commands=[{"command": "menu", "description": "Меню"},
                                       {"command": "status", "description": "Состояние узла"},
                                       {"command": "clients", "description": "Клиенты"},
                                       {"command": "stats", "description": "График трафика"}])
    except Exception:
        pass
    offset = 0
    while True:
        try:
            r = api("getUpdates", offset=offset, timeout=50, allowed_updates=["message", "callback_query"])
        except Exception:
            time.sleep(10)
            continue
        for u in r.get("result", []):
            offset = u["update_id"] + 1
            try:
                cb, m = u.get("callback_query"), u.get("message")
                if cb and private_admin(cb.get("message", {}), cb.get("from", {})):
                    on_callback(cb)
                elif m and private_admin(m, m.get("from", {})):
                    on_message(m)
            except Exception as e:
                print("ошибка обработки:", type(e).__name__, flush=True)


def private_admin(message, sender):
    chat = message.get("chat", {})
    return chat.get("type") == "private" and chat.get("id") == sender.get("id") and sender.get("id") in ADMINS


if __name__ == "__main__":
    main()

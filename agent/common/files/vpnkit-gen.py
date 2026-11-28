#!/usr/bin/env python3
"""vpnkit-gen — конфиги xray и sing-box (hysteria2) и подписки из одного реестра клиентов.

Реестр: /etc/vpnkit/users.json (schema 2):
  {"schema": 2, "vlessenc": {"decryption", "encryption"}, "clients": {имя: {uuid, token, hy2, created}}}
Настройки модулей (пишет пульт): /etc/vpnkit/{nginx,xray,hy2,sub,mtproxy}.env — есть файл, значит модуль стоит.
Ещё он единственный владелец /etc/nginx/stream.d/vpnkit-443.conf: куда идёт TCP/443, зависит от
того, стоит ли MTProxy, — пишут его не модули, а генератор по факту.

Команды:
  build            собрать всё; службы перезапускаются, только если их конфиг изменился
  add <имя>        новый клиент → JSON со ссылками
  del <имя>        удалить клиента (его подписка перестаёт отвечать)
  show <имя>       JSON со ссылками клиента
  disable|enable <имя>  временно отозвать или вернуть клиентский доступ
  amnezia-publish <имя>   опубликовать профиль vpn:// из stdin
  add-amnezia <имя>       создать подписку с профилем vpn:// из stdin
  amnezia-unpublish <имя> убрать ссылку на профиль
  list             имена клиентов
  tg-add|tg-del|tg-show <имя>, tg-list   то же для пользователей MTProxy (telemt)
MTProxy бывает двух видов (mtproxy.env, BACKEND): telemt, который ставит сам vpnkit, или
MTProxyL (BACKEND=mtproxyl, вид по умолчанию) — тогда пользователи живут в MTProxyL
(`mtproxyl secret …`), его конфиг telemt генератор не трогает, а tg-* лишь переводят команды.
Списки для маршрутизации берутся у split-routing (та же правда, что у клиентов AWG):
  сети — /var/lib/vpnkit/ru-nets.txt, зоны — server=/…/ из /etc/dnsmasq.d/10-vpnkit-split.conf.
"""
import base64
import datetime
import json
import ipaddress
import fcntl
import os
import re
import secrets
import subprocess
import sys
import uuid
import tempfile
import zlib
from pathlib import Path
from urllib.parse import quote

ETC = "/etc/vpnkit"
USERS = ETC + "/users.json"
XRAY_BIN = "/usr/local/bin/xray"
XRAY_CONF = "/usr/local/etc/xray/config.json"
SB_CONF = "/etc/sing-box/config.json"
RU_NETS = "/var/lib/vpnkit/ru-nets.txt"
SPLIT_CONF = "/etc/dnsmasq.d/10-vpnkit-split.conf"
WARP_DIR = "/etc/warp-ru"
NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,32}$")
PRIVATE = ["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8", "169.254.0.0/16", "100.64.0.0/10"]

# Разбор имени из TLS/QUIC: доменные правила работают и для клиентов, что резолвят сами.
# googlevideo и gvt1 исключены: в ссылках на видео зашит адрес узла, свой резолв даёт 403 (P-18).
SNIFFING = {"enabled": True, "destOverride": ["tls", "quic"], "metadataOnly": False,
            "routeOnly": False, "domainsExcluded": ["googlevideo.com", "gvt1.com"]}


def env(name):
    path = f"{ETC}/{name}.env"
    if not os.path.exists(path):
        return None
    out = {}
    for line in open(path):
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip().strip('"')
    return out


def load_users():
    if not os.path.exists(USERS):   # первым модулем может оказаться и mtproxy, и xray
        os.makedirs(ETC, mode=0o700, exist_ok=True)
        save_users({"schema": 2, "clients": {}, "mtproto": {}})
    with open(USERS) as f:
        u = json.load(f)
    if u.get("schema") != 2:
        sys.exit(f"{USERS}: ожидалась schema 2")
    u.setdefault("clients", {})
    u.setdefault("mtproto", {})
    return u


def save_users(u):
    tmp = USERS + ".new"
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        json.dump(u, f, ensure_ascii=False, indent=1)
    os.replace(tmp, USERS)


def write_if_changed(path, data, mode, test=None, group=None):
    """Записать атомарно, если содержимое другое; test(путь) проверяет до замены. → изменился ли."""
    if os.path.exists(path) and open(path).read() == data:
        return False
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".new.json"   # xray определяет формат по расширению
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        f.write(data)
    if group:
        import grp
        os.chown(tmp, 0, grp.getgrnam(group).gr_gid)
    os.chmod(tmp, mode)
    if test:
        r = subprocess.run(test(tmp), capture_output=True, text=True)
        if r.returncode != 0:
            os.unlink(tmp)
            sys.exit(f"{path}: новая версия отвергнута проверкой:\n{r.stdout}{r.stderr}")
    os.replace(tmp, path)
    return True


def ru_lists():
    nets, zones = [], []
    try:
        nets = [l.strip() for l in open(RU_NETS) if l.strip()]
    except OSError:
        pass
    for config in (SPLIT_CONF, "/etc/dnsmasq.d/20-vpnkit-v2fly.conf", "/etc/dnsmasq.d/29-vpnkit-custom.conf"):
        try:
            with open(config) as stream:
                for line in stream:
                    if match := re.match(r"^server=/([^/]+)/", line):
                        zones.append(match.group(1))
        except OSError:
            pass
    custom = Path(ETC) / "custom-routes.json"
    if custom.is_file():
        nets.extend(json.loads(custom.read_text()).get("networks", []))
    return nets, sorted(set(zones))


def hy2_client_port(h):
    return int(h["HY2_VLESS_PORT"]) if h and h.get("HY2_PER_CLIENT") == "1" else None


def xray_config(u, x, h=None):
    cascade = x.get("CASCADE") == "1"
    clients = [{"id": c["uuid"], "email": n} for n, c in sorted(u["clients"].items()) if not c.get("disabled")]
    nets, zones = ru_lists()
    if cascade and len(nets) < 5000:
        sys.exit(f"{RU_NETS}: {len(nets)} сетей — без списка российский трафик ушёл бы в каскад; нужен split-routing")
    rules = [
        {"protocol": ["bittorrent"], "outboundTag": "block"},
    ]
    if os.path.exists("/usr/local/share/xray/geosite.dat"):
        rules.append({"domain": ["geosite:category-ads-all"], "outboundTag": "block"})
    # свои DNS-запросы xray к dnsmasq на петле — до запрета частных сетей (P-16)
    rules.append({"ip": ["127.0.0.1/32"], "port": 53, "outboundTag": "direct"})
    # клиентам нечего делать во внутренних сетях узла: панели, socks, соседние службы (P-17)
    rules.append({"ip": PRIVATE, "outboundTag": "block"})
    socks_domains = x.get("EXIT_SOCKS_DOMAINS", "").split() if cascade else []
    gemini_domains = x.get("GEMINI_DOMAINS", "").split() if cascade else []
    gemini_entry = bool(gemini_domains and x.get("GEMINI_SOCKS_ADDR"))
    socks_outbound = []
    if gemini_entry:
        rules.extend([
            {"domain": ["domain:" + d for d in gemini_domains], "network": "udp", "outboundTag": "block"},
            {"domain": ["domain:" + d for d in gemini_domains], "port": "443", "outboundTag": "gemini"},
            {"inboundTag": ["gem-dns-in"], "outboundTag": "block"},
        ])
        socks_outbound.append({"tag": "gemini", "protocol": "socks", "settings": {"servers": [{
            "address": x["GEMINI_SOCKS_ADDR"], "port": int(x.get("GEMINI_SOCKS_PORT", "10866"))}]}})
    if socks_domains:
        rules.append({"domain": ["domain:" + domain for domain in socks_domains], "outboundTag": "exit-socks"})
        socks_outbound.append({"tag": "exit-socks", "protocol": "socks", "settings": {"servers": [{
            "address": x["EXIT_SOCKS_ADDR"], "port": int(x["EXIT_SOCKS_PORT"]),
            "users": [{"user": "krot-socks", "pass": x["EXIT_SOCKS_PASSWORD"]}],
        }]}})
    # модуль warp-ru: российское выходит через Cloudflare WARP (outbound с меткой 4), а сайты из
    # bypass-domains, не открывающиеся с адресов Cloudflare, — напрямую
    warp = cascade and os.path.exists(WARP_DIR + "/account.json")
    ru_out = "ru-exit" if warp else "direct"
    if warp:
        try:
            bypass = [l.split("#")[0].strip() for l in open(WARP_DIR + "/bypass-domains")]
        except OSError:
            bypass = []
        bypass = [d for d in bypass if d]
        if bypass:
            rules.append({"domain": bypass, "outboundTag": "direct"})
    if cascade:
        if zones:
            rules.append({"domain": ["domain:" + z for z in zones], "outboundTag": ru_out})
        rules.append({"ip": nets, "outboundTag": ru_out})
    dnsmasq = subprocess.run(["systemctl", "is-active", "--quiet", "dnsmasq"]).returncode == 0
    out_cascade = {"tag": "cascade", "protocol": "freedom", "settings": {"domainStrategy": "UseIPv4"},
                   "streamSettings": {"sockopt": {"mark": 3}}}
    out_direct = {"tag": "direct", "protocol": "freedom", "settings": {"domainStrategy": "UseIPv4"}}
    out_ru = {"tag": "ru-exit", "protocol": "freedom", "settings": {"domainStrategy": "UseIPv4"},
              "streamSettings": {"sockopt": {"mark": 4}}}
    hy2_personal = hy2_client_port(h)
    hy2_inbounds = [{
        "tag": "hy2v-in", "protocol": "vless", "listen": "127.0.0.1", "port": hy2_personal,
        "settings": {"clients": clients, "decryption": "none"}, "sniffing": SNIFFING,
    }] if hy2_personal else []
    gemini_inbounds = []
    if gemini_entry:
        gemini_inbounds.append({"tag": "gem-dns-in", "listen": x.get("GEMINI_LISTEN", "10.9.255.1"),
            "port": int(x.get("GEMINI_PORT", "10867")), "protocol": "dokodemo-door",
            "settings": {"address": "127.0.0.1", "port": 443, "network": "tcp"},
            "sniffing": {"enabled": True, "destOverride": ["tls"], "metadataOnly": False, "routeOnly": False}})
    return {
        "log": {"loglevel": "warning"},
        "api": {"tag": "krot-stats", "listen": "127.0.0.1:10085", "services": ["StatsService"]},
        "stats": {},
        "policy": {"system": {"statsInboundUplink": True, "statsInboundDownlink": True},
                   "levels": {"0": {"statsUserUplink": True, "statsUserDownlink": True}}},
        # dnsmasq узла уже делит DNS (российские зоны → российский резолвер) — одна правда с AWG
        "dns": {"servers": ["127.0.0.1"] if dnsmasq else ["1.1.1.1", "8.8.8.8"], "queryStrategy": "UseIPv4"},
        "inbounds": [
            {"tag": "xh-in", "listen": "127.0.0.1", "port": int(x["XH_PORT"]), "protocol": "vless",
             "settings": {"clients": clients, "decryption": "none"},
             "streamSettings": {"network": "xhttp", "security": "none", "xhttpSettings": {"path": x["XH_PATH"]},
                                "sockopt": {"trustedXForwardedFor": ["X-Forwarded-For"]}},
             "sniffing": SNIFFING},
            {"tag": "enc-in", "listen": "0.0.0.0", "port": int(x["ENC_PORT"]), "protocol": "vless",
             "settings": {"clients": clients, "decryption": u["vlessenc"]["decryption"]},
             "streamSettings": {"network": "xhttp", "security": "none", "xhttpSettings": {"path": x["ENC_PATH"]}},
             "sniffing": SNIFFING},
            # петлевой SOCKS: сюда sing-box сдаёт hysteria2 — маршрутизация одна на всех
            {"tag": "hy2-in", "listen": "127.0.0.1", "port": int(x["SOCKS_PORT"]), "protocol": "socks",
             "settings": {"auth": "noauth", "udp": True}, "sniffing": SNIFFING},
        ] + hy2_inbounds + gemini_inbounds,
        # первый outbound — по умолчанию: на entry всё не российское уходит в каскад
        "outbounds": ([out_cascade, out_direct] if cascade else [out_direct]) + ([out_ru] if warp else []) +
                     socks_outbound +
                     [{"tag": "block", "protocol": "blackhole"}],
        # AsIs: домены ловятся доменными правилами, адреса — адресными, без резолва на каждое соединение
        "routing": {"domainStrategy": "AsIs", "rules": rules},
    }


def singbox_config(u, x, h):
    name = h["TUNNEL_NAME"]
    live = f"/etc/letsencrypt/live/{name}"
    outbounds = [{"type": "socks", "tag": "to-xray", "server": "127.0.0.1",
                  "server_port": int(x["SOCKS_PORT"]), "version": "5"}]
    access = hy2_client_port(h)
    rules = []
    if access:
        for name, client in sorted(u["clients"].items()):
            if client.get("disabled"):
                continue
            tag = "hy2-user-" + name
            outbounds.append({"type": "vless", "tag": tag, "server": "127.0.0.1",
                              "server_port": access, "uuid": client["uuid"], "packet_encoding": "xudp"})
            rules.append({"auth_user": [name], "outbound": tag})
    config = {
        "log": {"level": "warn", "timestamp": True},
        "inbounds": [{
            "type": "hysteria2", "tag": "hy2-in", "listen": "::", "listen_port": int(h["HY2_PORT"]),
            "users": [{"name": n, "password": c["hy2"]} for n, c in sorted(u["clients"].items()) if not c.get("disabled")],
            # непрошенный запрос получает настоящую витрину, а не отказ
            "masquerade": "https://127.0.0.1:8444",
            "tls": {"enabled": True, "server_name": name,
                    "certificate_path": live + "/fullchain.pem", "key_path": live + "/privkey.pem"},
        }],
        "outbounds": outbounds,
    }
    if access:
        config["route"] = {"rules": rules, "final": "to-xray"}
    return config


def links(name, c, u, x, h):
    label = quote(f"{name} · {x.get('LABEL', '')}".strip(" ·"))
    host = x["TUNNEL_NAME"]
    out = []
    if h:
        out.append(f"hysteria2://{quote(c['hy2'], safe='')}@{host}:{h['HY2_PORT']}/?sni={host}#{label}")
    # fp=ios — ClientHello влезает в один сегмент мобильной сети (P-51)
    q = {"type": "xhttp", "security": "tls", "sni": host, "fp": "ios",
         "path": quote(x["XH_PATH"], safe=""), "encryption": "none"}
    out.append(f"vless://{c['uuid']}@{host}:{x['XHTTP_PORT']}?" + "&".join(f"{k}={v}" for k, v in q.items())
               + f"#{label}%20XHTTP")
    q = {"type": "xhttp", "security": "none", "path": quote(x["ENC_PATH"], safe=""),
         "encryption": quote(u["vlessenc"]["encryption"], safe="")}
    out.append(f"vless://{c['uuid']}@{host}:{x['ENC_PORT']}?" + "&".join(f"{k}={v}" for k, v in q.items())
               + f"#{label}%20PQ")
    return out


def amnezia_share_link(name, profile):
    """Convert Krot's exported vpn:// profile to INCY's mixed-feed entry."""
    link = profile["link"]
    if not re.fullmatch(r"vpn://[A-Za-z0-9_-]{1,16377}", link):
        return None
    try:
        payload = link[6:]
        packet = base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))
        size = int.from_bytes(packet[:4], "big")
        if not 0 < size <= 65536:
            return None
        decoder = zlib.decompressobj()
        raw = decoder.decompress(packet[4:], size + 1)
        if len(raw) != size or not decoder.eof or decoder.unused_data:
            return None
        for container in json.loads(raw)["containers"]:
            if container.get("container") != "amnezia-awg2":
                continue
            conf = json.loads(container["awg"]["last_config"])["config"]
            if isinstance(conf, str) and "[Interface]" in conf and "[Peer]" in conf:
                encoded = base64.urlsafe_b64encode(conf.encode()).decode().rstrip("=")
                return f"amneziawg://{encoded}#{quote(name + ' · AmneziaWG', safe='')}"
    except (ValueError, TypeError, KeyError, AttributeError, zlib.error):
        pass
    return None


def incy_import(url):
    import_url = base64.urlsafe_b64encode(url.encode()).decode().rstrip("=")
    return "incy://import/" + import_url


def publish_incy_redirects(registry, sub):
    links = []
    for client in registry["clients"].values():
        if client.get("disabled"):
            continue
        profile = client.get("amnezia") or {}
        for token in {client["token"], profile.get("feed_token")} - {None}:
            if re.fullmatch(r"[a-f0-9]{32}", token) and (Path(sub["OUTDIR"]) / token).is_file():
                links.append((token, incy_import(f"https://{sub['SUB_NAME']}/u/{token}")))
    directory = Path(sub["OUTDIR"]).parent / "go"
    directory.mkdir(mode=0o755, parents=True, exist_ok=True)
    os.chmod(directory, 0o755)
    want = set()
    for token, link in links:
        write_if_changed(str(directory / token), link + "\n", 0o640, group="www-data")
        want.add(token)
    for file in directory.iterdir():
        if re.fullmatch(r"[a-f0-9]{32}", file.name) and file.name not in want:
            file.unlink()


def subs(u, x, h, s):
    outdir = s["OUTDIR"]
    os.makedirs(outdir, exist_ok=True)
    # права — явно, а не через umask: генератор зовут и под umask 077 (восстановление),
    # и тогда nginx (www-data) не прочтёт подписку — 403 вместо 200
    os.chmod(outdir, 0o755)
    os.chmod(os.path.dirname(outdir), 0o755)
    combined = {}
    changed = False
    for name, c in u["clients"].items():
        if c.get("disabled"):
            continue
        profile = c.get("amnezia")
        if not profile:
            continue
        awg = amnezia_share_link(name, profile)
        if awg:
            if not profile.get("feed_token"):
                profile["feed_token"] = secrets.token_hex(16)
                changed = True
            combined[name] = awg
    if changed:
        save_users(u)
    want = set()
    for n, c in sorted(u["clients"].items()):
        if c.get("disabled"):
            continue
        proxy_links = links(n, c, u, x, h)
        body = base64.b64encode("\n".join(proxy_links).encode()).decode()
        path = os.path.join(outdir, c["token"])
        if not os.path.exists(path) or open(path).read() != body:
            with open(os.open(path + ".new", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644), "w") as f:
                f.write(body)
            os.replace(path + ".new", path)
        os.chmod(path, 0o644)
        want.add(c["token"])
        profile = c.get("amnezia")
        if profile:
            filename = profile["token"] + ".vpnuri"
            write_if_changed(os.path.join(outdir, filename), profile["link"] + "\n", 0o640, group="www-data")
            want.add(filename)
        if n in combined:
            feed_id = profile["feed_token"]
            unified = base64.b64encode("\n".join(proxy_links + [combined[n]]).encode()).decode()
            write_if_changed(os.path.join(outdir, feed_id), unified, 0o640, group="www-data")
            want.add(feed_id)
    # подписки удалённых клиентов не должны отвечать; в каталоге только наши файлы
    gone = 0
    for f in set(os.listdir(outdir)) - want:
        os.unlink(os.path.join(outdir, f))
        gone += 1
    publish_incy_redirects(u, s)
    return sum(not c.get("disabled") for c in u["clients"].values()), gone


STREAM_CONF = "/etc/nginx/stream.d/vpnkit-443.conf"
TELEMT_CONF = "/etc/telemt/telemt.toml"
TELEMT_STATIC = "/var/lib/vpnkit/telemt.static.sha256"


def stream_conf(m, n=None):
    """TCP/443 на entry. Без MTProxy — всё на витрину 127.0.0.1:8444 (где живёт и XHTTP:443);
    с MTProxy — default идёт в telemt (PROXY protocol несёт адрес клиента), WEB_DOMAIN — в WEB Proxy,
    а TUNNEL_NAME (при XHTTP_PORT=443) — на петлевой 127.0.0.1:4444 (ssl proxy_protocol)."""
    routes = ""
    if m:
        target, pp = f"127.0.0.1:{m['LISTEN_PORT']}", "    proxy_protocol on;\n"
        note = "default — в telemt (MTProxy); чужих он отдаёт витрине 127.0.0.1:8444"
        if m.get("BACKEND") == "mtproxyl" and m.get("WEB_DOMAIN"):
            routes += f"    {m['WEB_DOMAIN']} 127.0.0.1:{m.get('WEB_TLS_PORT', '15444')};\n"
            note += f"; {m['WEB_DOMAIN']} — WEB Proxy"
        tn = (n or {}).get("TUNNEL_NAME", "")
        xp = (n or {}).get("XHTTP_PORT", "")
        if tn and xp == "443" and tn != m.get("WEB_DOMAIN", "") and tn != m.get("TLS_DOMAIN", ""):
            routes += f"    {tn} 127.0.0.1:4444;\n"
            note += f"; {tn} — XHTTP:443"
    else:
        target, pp, note = "127.0.0.1:8444", "", "всё — на витрину 127.0.0.1:8444"
    return (f"# vpnkit: TCP/443 по имени из ClientHello. Пишет vpnkit-gen.py — руками не править.\n"
            f"# Сейчас {note}.\n"
            f"map $ssl_preread_server_name $vpnkit_443 {{\n{routes}    default {target};\n}}\n"
            f"server {{\n    listen 443;\n    ssl_preread on;\n    proxy_pass $vpnkit_443;\n{pp}"
            f"    proxy_connect_timeout 10s;\n}}\n")


def apply_stream(m):
    n = env("nginx")
    if not n or n.get("STREAM") != "1":
        return ""
    data = stream_conf(m, n)
    if os.path.exists(STREAM_CONF) and open(STREAM_CONF).read() == data:
        return ""
    old = open(STREAM_CONF).read() if os.path.exists(STREAM_CONF) else None
    with open(STREAM_CONF, "w") as f:
        f.write(data)
    os.chmod(STREAM_CONF, 0o644)
    r = subprocess.run(["nginx", "-t", "-q"], capture_output=True, text=True)
    if r.returncode != 0:
        if old is None:
            os.unlink(STREAM_CONF)
        else:
            with open(STREAM_CONF, "w") as f:
                f.write(old)
        sys.exit(f"nginx -t после смены 443 не прошёл, вернул как было:\n{r.stderr}")
    subprocess.run(["systemctl", "reload", "nginx"], check=True)
    return "443 → " + ("telemt" if m else "витрина")


def telemt_config(u, m):
    """Конфиг своего telemt (без WEB Proxy). Возвращает (статическая часть, пользователи)."""
    static = f'''# vpnkit mtproxy: конфиг telemt. Пишет vpnkit-gen.py — руками не править.
[general]
prefer_ipv6 = false
tg_connect = 30
fast_mode = true
use_middle_proxy = true
log_level = "normal"

[general.modes]
classic = false
secure = false
tls = true

[general.links]
public_host = "{m['PUBLIC_HOST']}"
public_port = 443

# наружу telemt не слушает: TCP/443 держит nginx stream и передаёт сюда с PROXY protocol
[server]
port = {m['LISTEN_PORT']}
listen_addr_ipv4 = "127.0.0.1"
listen_addr_ipv6 = "::1"
proxy_protocol = true
proxy_protocol_trusted_cidrs = ["127.0.0.1/32"]
metrics_listen = "127.0.0.1:{m['METRICS_PORT']}"
metrics_whitelist = ["127.0.0.1/32", "::1/128"]

[[server.listeners]]
ip = "127.0.0.1"
port = {m['LISTEN_PORT']}
transport = "mtproxy"
proxy_protocol = true

[server.api]
enabled = true
listen = "127.0.0.1:{m['API_PORT']}"
whitelist = ["127.0.0.1/32", "::1/128"]

[timeouts]
client_handshake = 90
client_keepalive = 120
client_ack = 90

# не-Telegram клиент (сканер, браузер) получает настоящую витрину с её сертификатом
[censorship]
mask_host = "127.0.0.1"
tls_domain = "{m['TLS_DOMAIN']}"
unknown_sni_action = "mask"
mask = true
mask_port = 8444
fake_cert_len = 912
mask_proxy_protocol = 0

[access]
replay_check_len = 65536
replay_window_secs = 1800
ignore_time_skew = false

[[upstreams]]
type = "direct"
weight = 10
'''
    # пользователи меняются на лету (hot-reload telemt) — без перезапуска и обрыва соединений
    users = "\n[access.users]\n" + "".join(f'"{n}" = "{s}"\n' for n, s in sorted(u["mtproto"].items()))
    return static, users


def mtproxyl(*args):
    """Команда MTProxyL. Он печатает с цветами — снимаем их."""
    r = subprocess.run(["/opt/mtproxyl/mtproxyl.sh", *args], capture_output=True, text=True,
                       stdin=subprocess.DEVNULL, env={**os.environ, "TERM": "dumb"})
    ansi = re.compile(r"\x1b\[[0-9;]*m")
    out = ansi.sub("", r.stdout)
    if r.returncode != 0:
        why = ansi.sub("", r.stderr or out).strip()[-300:]
        sys.exit("mtproxyl " + " ".join(args) + ": " + why)
    return out


def mtproxyl_users():
    return {x["label"]: x for x in json.loads(mtproxyl("secret", "list", "--json") or "[]")}


def mtproxyl_link(name):
    """tg://proxy и tg://webproxy пользователя → то же, что tg_link у своего telemt (+ web)."""
    out = {"name": name}
    for line in mtproxyl("secret", "link", name).splitlines():
        line = line.strip()
        if line.startswith("tg://proxy?") and "tg" not in out:
            out["tg"] = line
            out["https"] = "https://t.me/proxy?" + line.split("?", 1)[1]
        elif line.startswith("tg://webproxy?"):
            out["web"] = line
    if "tg" not in out and "web" not in out:
        sys.exit(f"mtproxyl не выдал ссылок для {name}")
    return out


def apply_telemt(u, m):
    import hashlib
    # без пользователей telemt подставил бы общеизвестный нулевой секрет — служебный держим всегда
    if "_probe" not in u["mtproto"]:
        u["mtproto"]["_probe"] = secrets.token_hex(16)
        save_users(u)
    static, users = telemt_config(u, m)
    h = hashlib.sha256(static.encode()).hexdigest()
    changed = write_if_changed(TELEMT_CONF, static + users, 0o640, group="telemt")
    old = open(TELEMT_STATIC).read().strip() if os.path.exists(TELEMT_STATIC) else ""
    note = ""
    if h != old:
        note = restart_if("telemt", True)
        with open(TELEMT_STATIC, "w") as f:
            f.write(h + "\n")
    elif changed:
        note = ", пользователи перечитаны на лету"
    n = sum(1 for k in u["mtproto"] if not k.startswith("_"))
    return f"telemt: {n} пользователей{note}"


def tg_link(name, u, m):
    domain_hex = m["TLS_DOMAIN"].encode().hex()
    secret = "ee" + u["mtproto"][name] + domain_hex
    q = f"server={m['PUBLIC_HOST']}&port=443&secret={secret}"
    return {"name": name, "tg": f"tg://proxy?{q}", "https": f"https://t.me/proxy?{q}"}


ROUTING_SRC = "https://raw.githubusercontent.com/hydraponique/roscomvpn-routing/main/{}/DEFAULT.JSON"
ROUTING_CACHE = "/var/lib/vpnkit/routing"
ROUTING_NGINX_DIR = "/etc/nginx/vpnkit.d"


def publish_routing_nginx(files):
    """Атомарно заменить связанные nginx-файлы и вернуть оба при ошибке проверки."""
    old = {path: open(path).read() if os.path.exists(path) else None for path in files}
    changed = [path for path, data in files.items() if old[path] != data]
    if not changed:
        return False
    try:
        for path in changed:
            write_if_changed(path, files[path], 0o644)
        check = subprocess.run(["nginx", "-t", "-q"], capture_output=True, text=True)
        if check.returncode == 0:
            subprocess.run(["systemctl", "reload", "nginx"], check=False)
            return True
        raise ValueError(check.stderr)
    except Exception as e:
        for path in changed:
            if old[path] is None:
                Path(path).unlink(missing_ok=True)
            else:
                write_if_changed(path, old[path], 0o644)
        sys.exit(f"nginx отверг правила маршрутизации, вернул как было:\n{e}")


def routing(s):
    """Готовые правила маршрутизации для Happ (/h) и INCY (/i): клиентское приложение само
    пускает российское напрямую с адреса пользователя (Госуслуги видят абонента, а не дата-центр).
    Список ведёт сообщество (roscomvpn-routing); у нас — копия, чтобы ссылка не зависела от
    чужого домена. Источник опрашивается не чаще раза в 20 часов, иначе — кэш."""
    import base64 as b64
    import time
    import urllib.request
    os.makedirs(ROUTING_CACHE, exist_ok=True)
    out, notes = [], []
    incy_link = None
    enabled = s.get("ROUTING", "1") == "1"
    for app, path in (("happ", "h"), ("incy", "i")):
        cache = f"{ROUTING_CACHE}/{app}.json"
        conf = None
        if enabled and (not os.path.exists(cache) or time.time() - os.path.getmtime(cache) > 20 * 3600):
            try:
                req = urllib.request.Request(ROUTING_SRC.format(app.upper()), headers={"User-Agent": "vpnkit"})
                with urllib.request.urlopen(req, timeout=30) as r:
                    conf = json.loads(r.read().decode())
                if not conf.get("DirectSites") or not conf.get("BlockSites"):
                    raise ValueError("в ответе нет маршрутных списков")
                write_if_changed(cache, json.dumps(conf, ensure_ascii=False), 0o644)
            except Exception as e:
                conf = None
                notes.append(f"{app}: источник недоступен ({e})")
        if enabled and conf is None:
            if not os.path.exists(cache):
                notes.append(f"{app}: нет и кэша — ссылка /{path} не раздаётся")
                continue
            conf = json.load(open(cache))
        if not enabled:
            continue
        conf["Name"] = s.get("ROUTING_NAME") or "VPN"
        conf["LastUpdated"] = str(int(os.path.getmtime(cache)))
        body = json.dumps(conf, ensure_ascii=False, separators=(",", ":"))
        link = f"{app}://routing/onadd/" + b64.b64encode(body.encode()).decode()
        if app == "incy":
            incy_link = link
        out.append(f'location = /{path} {{\n    access_log off;\n    add_header Cache-Control "no-store" always;\n'
                   f'    return 302 "{link}";\n}}\n')
    snippet = f"{ROUTING_NGINX_DIR}/{s['SUB_NAME']}-site-routing.conf"
    header = f"{ROUTING_NGINX_DIR}/{s['SUB_NAME']}-site-routing-header.conf"
    data = "# vpnkit: правила маршрутизации для Happ (/h) и INCY (/i). Пишет vpnkit-gen.py.\n" + "".join(out)
    header_data = "# vpnkit: заголовок routing для подписок INCY. Пишет vpnkit-gen.py.\n"
    if incy_link:
        header_data += f'add_header routing "{incy_link}" always;\n'
    os.makedirs(os.path.dirname(snippet), exist_ok=True)
    changed = publish_routing_nginx({snippet: data, header: header_data})
    return ("правила Happ/INCY обновлены" if changed else ""), notes


def restart_if(unit, changed):
    if not changed:
        return ""
    if subprocess.run(["systemctl", "is-enabled", "--quiet", unit]).returncode != 0:
        return ""
    r = subprocess.run(["systemctl", "restart", unit], capture_output=True, text=True)
    if r.returncode != 0:
        sys.exit(f"{unit}: перезапуск не удался: {r.stderr.strip()}")
    return f", {unit} перезапущен"


def build(quiet=False):
    u = load_users()
    x, h, s, m, g = env("xray"), env("hy2"), env("sub"), env("mtproxy"), env("gemini-route")
    msg = []
    st = apply_stream(m)
    if st:
        msg.append(st)
    if x:
        if g:
            x = dict(x, **g)
        changed = False
        for c in u["clients"].values():   # недостающие секреты (клиент старой схемы, новый модуль)
            for k, gen in (("token", lambda: secrets.token_hex(16)), ("hy2", lambda: secrets.token_urlsafe(16))):
                if not c.get(k):
                    c[k] = gen()
                    changed = True
        if changed:
            save_users(u)
        if "vlessenc" not in u:
            sys.exit(f"{USERS}: нет ключа vlessenc — переустановите модуль xray")
        xc = write_if_changed(XRAY_CONF, json.dumps(xray_config(u, x, h), ensure_ascii=False, indent=1), 0o640,
                              test=lambda p: [XRAY_BIN, "run", "-test", "-config", p], group="nogroup")
        msg.append(f"xray: {len(u['clients'])} клиентов{restart_if('xray', xc)}")
        if h:
            sc = write_if_changed(SB_CONF, json.dumps(singbox_config(u, x, h), ensure_ascii=False, indent=1), 0o640,
                                  test=lambda p: ["/usr/bin/sing-box", "check", "-c", p], group="sing-box")
            msg.append(f"hysteria2: udp/{h['HY2_PORT']}{restart_if('sing-box', sc)}")
        if s:
            n, gone = subs(u, x, h, s)
            msg.append(f"подписок: {n}" + (f", отозвано {gone}" if gone else ""))
            r, notes = routing(s)
            msg += [t for t in [r] + notes if t]
    if m and m.get("BACKEND") == "mtproxyl":
        msg.append(f"MTProxyL: {len(mtproxyl_users())} пользователей")
    elif m:
        msg.append(apply_telemt(u, m))
    if not quiet:
        print("; ".join(msg) if msg else "нечего собирать: ни один модуль не стоит")


def card(name, u):
    x, h, s = env("xray"), env("hy2"), env("sub")
    c = u["clients"][name]
    out = {"name": name, "disabled": bool(c.get("disabled"))}
    profile = c.get("amnezia")
    if profile and profile.get("local_public"):
        out["awg_managed"] = True
    elif profile:
        # Imported AWG is owned by its external controller and cannot be stopped safely here.
        out["awg_external"] = True
    if c.get("disabled"):
        return out
    out["links"] = links(name, c, u, x, h)
    if s:
        prefix = f"https://{s['SUB_NAME']}/u/"
        out["sub_url"] = prefix + c["token"]
        if profile:
            out["amnezia_url"] = prefix + profile["token"] + ".vpnuri"
            feed_id = profile.get("feed_token")
            if feed_id and amnezia_share_link(name, profile) and os.path.isfile(os.path.join(s["OUTDIR"], feed_id)):
                out["compat_url"] = out["sub_url"]
                out["sub_url"] = prefix + feed_id
        if os.path.isfile(f"{ETC}/panel.url"):
            token = out["sub_url"].rsplit("/", 1)[1]
            out["incy_url"] = f"https://{s['SUB_NAME']}/g/{token}/incy"
        if s.get("ROUTING", "1") == "1":
            out["routing"] = {"happ": f"https://{s['SUB_NAME']}/h", "incy": f"https://{s['SUB_NAME']}/i"}
    return out


def tg_mtproxyl(cmd, a):
    """tg-* для MTProxyL: реестр пользователей — его, вывод — как у своего telemt."""
    if cmd == "list":
        for n in sorted(mtproxyl_users()):
            print(n)
        return
    if len(a) != 2 or cmd not in ("add", "del", "show"):
        sys.exit("использование: vpnkit-gen.py tg-list | tg-add|tg-del|tg-show <имя>")
    name = a[1]
    if not re.match(r"^[A-Za-z0-9_-]{1,32}$", name):
        sys.exit("имя пользователя MTProxyL: латиница, цифры, _ -, до 32 знаков")
    have = mtproxyl_users()
    if cmd == "add":
        if name in have:
            sys.exit(f"клиент {name} уже есть")
        mtproxyl("secret", "add", name)
        print(json.dumps(mtproxyl_link(name), ensure_ascii=False))
    elif cmd == "del":
        if name not in have:
            sys.exit(f"клиента {name} нет")
        mtproxyl("secret", "remove", name)
        print(f"клиент {name} удалён")
    else:
        if name not in have:
            sys.exit(f"клиента {name} нет")
        print(json.dumps(mtproxyl_link(name), ensure_ascii=False))


def remove_amnezia_files(profile, s):
    if profile and s:
        for filename in (profile["token"] + ".vpnuri", profile.get("feed_token")):
            if filename:
                try:
                    os.unlink(os.path.join(s["OUTDIR"], filename))
                except FileNotFoundError:
                    pass
        feed_id = profile.get("feed_token")
        if feed_id and re.fullmatch(r"[a-f0-9]{32}", feed_id):
            (Path(s["OUTDIR"]).parent / "go" / feed_id).unlink(missing_ok=True)


def new_subscription():
    return {"uuid": str(uuid.uuid4()), "token": secrets.token_hex(16),
            "hy2": secrets.token_urlsafe(16), "created": datetime.date.today().isoformat()}


def local_awg_config():
    values = env("client-awg")
    if not values:
        sys.exit("не установлен вход AmneziaWG 3.1")
    iface = values["IFACE"]
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,14}", iface) or iface == "awg0":
        sys.exit("неверный интерфейс AmneziaWG")
    return values, Path(f"/etc/amnezia/amneziawg/{iface}.conf")


def update_awg_file(path, data):
    # Validate/apply the same file, preserving unrelated live peers without restarting.
    write_if_changed(str(path), data, 0o600)
    stripped = subprocess.run(["awg-quick", "strip", path.stem], capture_output=True, check=True)
    with tempfile.NamedTemporaryFile(mode="wb") as temp:
        temp.write(stripped.stdout)
        temp.flush()
        subprocess.run(["awg", "syncconf", path.stem, temp.name], capture_output=True, check=True)


def local_awg_add(name):
    values, path = local_awg_config()
    with open(ETC + "/.client.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        original = path.read_text()
        if re.search(r"(?m)^# name: " + re.escape(name) + r"$", original):
            sys.exit("одноимённый профиль уже есть на входе AmneziaWG")
        interface = original.split("[Peer]", 1)[0]
        fields = dict((k.strip(), v.strip()) for line in interface.splitlines() if "=" in line
                      for k, _, v in [line.partition("=")] if not k.lstrip().startswith("#"))
        address = ipaddress.IPv4Interface(fields["Address"])
        used = {ipaddress.IPv4Address(ip) for ip in re.findall(r"(?m)^AllowedIPs\s*=\s*(\d+\.\d+\.\d+\.\d+)/32", original)}
        client_ip = next((ip for ip in address.network.hosts() if ip != address.ip and ip not in used), None)
        if not client_ip:
            sys.exit("на входе AmneziaWG закончились адреса")
        private = subprocess.check_output(["awg", "genkey"], text=True).strip()
        public = subprocess.check_output(["awg", "pubkey"], input=private + "\n", text=True).strip()
        psk = subprocess.check_output(["awg", "genpsk"], text=True).strip()
        server_public = subprocess.check_output(["awg", "pubkey"], input=fields["PrivateKey"] + "\n", text=True).strip()
        # Only transport parameters are copied. Server commands and keys stay outside client profiles.
        transport = {k: v for k, v in fields.items()
                     if re.fullmatch(r"J(?:c|min|max)|[SH][1-4]|I[1-5]|HeaderProtectionKey|ContentPaddingAddition", k)}
        endpoint = values["ENDPOINT"]
        hostport = f"[{endpoint}]:{fields['ListenPort']}" if ":" in endpoint else f"{endpoint}:{fields['ListenPort']}"
        config = "\n".join([
            "[Interface]", f"Address = {client_ip}/32", f"DNS = {address.ip}",
            f"MTU = {fields.get('MTU', '1260')}", f"PrivateKey = {private}",
            *(f"{k} = {v}" for k, v in transport.items()), "", "[Peer]", f"PublicKey = {server_public}",
            f"PresharedKey = {psk}", "AllowedIPs = 0.0.0.0/0, ::/0",
            f"Endpoint = {hostport}", "PersistentKeepalive = 25", "",
        ])
        inner = dict(transport, allowed_ips=["0.0.0.0/0", "::/0"], clientId=public, client_ip=str(client_ip),
                     client_priv_key=private, client_pub_key="", config=config, hostName=endpoint,
                     mtu=fields.get("MTU", "1260"), persistent_keep_alive="25", port=int(fields["ListenPort"]),
                     psk_key=psk, server_pub_key=server_public)
        awg = dict(transport, last_config=json.dumps(inner), port=fields["ListenPort"], transport_proto="udp",
                   subnet_address=str(address.network.network_address), protocol_version="3.1")
        encoded = json.dumps({"containers": [{"awg": awg, "container": "amnezia-awg2"}],
                              "defaultContainer": "amnezia-awg2", "description": name,
                              "dns1": str(address.ip), "dns2": str(address.ip), "hostName": endpoint}).encode()
        link = "vpn://" + base64.urlsafe_b64encode(len(encoded).to_bytes(4, "big") + zlib.compress(encoded)).decode().rstrip("=")
        peer = f"# name: {name}\n[Peer]\nPublicKey = {public}\nPresharedKey = {psk}\nAllowedIPs = {client_ip}/32\n"
        try:
            update_awg_file(path, original.rstrip() + "\n\n" + peer)
        except (OSError, subprocess.SubprocessError):
            update_awg_file(path, original)
            sys.exit("не удалось добавить пир AmneziaWG")
        return link, public


def local_awg_remove(name, public):
    _, path = local_awg_config()
    with open(ETC + "/.client.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        original = path.read_text()
        marker = r"(?:#~ )?"
        pattern = (r"(?m)^" + marker + r"# name: " + re.escape(name) + r"\n" + marker + r"\[Peer\]\n" +
                   marker + r"PublicKey = " + re.escape(public) + r"\n" + marker + r"PresharedKey = [^\n]*\n" +
                   marker + r"AllowedIPs = [^\n]*\n")
        updated, count = re.subn(pattern, "", original, count=1)
        if not count:
            return
        try:
            update_awg_file(path, updated)
        except (OSError, subprocess.SubprocessError):
            update_awg_file(path, original)
            sys.exit("не удалось удалить пир AmneziaWG")


def local_awg_set(name, public, enabled):
    """Hide or restore one vpnkit-owned AWG peer without regenerating its keys."""
    _, path = local_awg_config()
    with open(ETC + "/.client.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        original = path.read_text()
        lines = original.splitlines(keepends=True)
        marker = "#~ # name: " + name
        start = next((i for i, line in enumerate(lines) if line.rstrip("\n") in ("# name: " + name, marker)), None)
        if start is None:
            sys.exit("пир AmneziaWG не найден")
        end = start + 1
        while end < len(lines) and lines[end].strip():
            end += 1
        stanza = lines[start:end]
        disabled = stanza[0].startswith("#~ ")
        if disabled == (not enabled):
            return
        public_line = next((line.removeprefix("#~ ") for line in stanza if line.removeprefix("#~ ").startswith("PublicKey = ")), "")
        if public_line.strip() != "PublicKey = " + public:
            sys.exit("пир AmneziaWG не совпадает с профилем")
        lines[start:end] = ([line.removeprefix("#~ ") for line in stanza] if enabled
                            else ["#~ " + line for line in stanza])
        updated = "".join(lines)
        try:
            update_awg_file(path, updated)
        except (OSError, subprocess.SubprocessError):
            update_awg_file(path, original)
            sys.exit("не удалось изменить пир AmneziaWG")


def set_client_enabled(name, u, enabled):
    """Toggle all vpnkit-owned client surfaces and restore the old registry on build failure."""
    client = u["clients"][name]
    if bool(client.get("disabled")) == (not enabled):
        return
    profile = client.get("amnezia") or {}
    public = profile.get("local_public")
    if public:
        local_awg_set(name, public, enabled)
    old = json.loads(json.dumps(u))
    if enabled:
        client.pop("disabled", None)
    else:
        client["disabled"] = True
    try:
        save_users(u)
        build(quiet=True)
    except (Exception, SystemExit):
        # Config validation/reload may fail after files changed; restore the registry and rebuild it.
        save_users(old)
        u.clear()
        u.update(old)
        try:
            build(quiet=True)
        finally:
            if public:
                local_awg_set(name, public, not enabled)
        raise


def add_amnezia(name, u, local=False):
    s = env("sub")
    if not s:
        sys.exit("нет модуля subscriptions")
    clients = u["clients"]
    public = None
    if local:
        if name in clients:
            sys.exit(f"клиент {name} уже есть")
        link, public = local_awg_add(name)
    else:
        link = sys.stdin.read(16385).strip()
        if not amnezia_share_link(name, {"link": link}):
            sys.exit("ожидалась ссылка vpn:// с профилем AmneziaWG от Крота")
    if name in clients:
        # Повтор после обрыва SSH может вернуть карточку только для того же профиля.
        if clients[name].get("amnezia", {}).get("link") == link:
            result = card(name, u)
            if result.get("compat_url"):
                return result
        sys.exit(f"клиент {name} уже есть")

    c = new_subscription()
    c["amnezia"] = {"token": secrets.token_hex(16), "link": link, "feed_token": secrets.token_hex(16)}
    if public:
        c["amnezia"]["local_public"] = public
    clients[name] = c
    try:
        save_users(u)
        build(quiet=True)
        result = card(name, u)
        if not result.get("compat_url"):
            sys.exit("не удалось сформировать единую подписку")
        return result
    except (Exception, SystemExit):
        try:
            restored = load_users()
            restored["clients"].pop(name, None)
            save_users(restored)
            if public:
                local_awg_remove(name, public)
            remove_amnezia_files(c["amnezia"], s)
            try:
                os.unlink(os.path.join(s["OUTDIR"], c["token"]))
            except FileNotFoundError:
                pass
            build(quiet=True)
        except (Exception, SystemExit) as rollback_error:
            print(f"не удалось завершить откат подписки: {rollback_error}", file=sys.stderr)
        raise


def publish_amnezia(cmd, name, u):
    s = env("sub")
    if not s:
        sys.exit("нет модуля subscriptions")
    c = u["clients"][name]
    if cmd == "amnezia-publish":
        link = sys.stdin.read(16385).strip()
        if not amnezia_share_link(name, {"link": link}):
            sys.exit("ожидалась ссылка vpn:// с профилем AmneziaWG от Крота")
        profile = c.setdefault("amnezia", {"token": secrets.token_hex(16)})
        if profile.get("local_public"):
            sys.exit("профиль управляется панелью: сначала отзовите его")
        profile["link"] = link
        save_users(u)
        subs(u, env("xray"), env("hy2"), s)
    else:
        profile = c.pop("amnezia", None)
        if profile and profile.get("local_public"):
            local_awg_remove(name, profile["local_public"])
        remove_amnezia_files(profile, s)
        save_users(u)
    print(json.dumps(card(name, u), ensure_ascii=False))


def main():
    a = sys.argv[1:]
    if not a or a[0] in ("-h", "--help"):
        print(__doc__)
        return
    cmd = a[0]
    if cmd == "build":
        build()
        return
    tg = cmd.startswith("tg-")
    if tg:
        m = env("mtproxy")
        if not m:
            sys.exit("нет /etc/vpnkit/mtproxy.env — модуль mtproxy не стоит")
        cmd = cmd[3:]
    elif not env("xray"):
        sys.exit("нет /etc/vpnkit/xray.env — модуль xray не стоит")
    if tg and m.get("BACKEND") == "mtproxyl":
        return tg_mtproxyl(cmd, a)
    reg = "mtproto" if tg else "clients"
    if cmd == "list":
        clients = load_users()[reg]
        names = sorted(n for n in clients if not n.startswith("_"))
        if not tg and a[1:] == ["--summary"]:
            delivery = bool(env("sub"))
            print(json.dumps({"names": names, "delivery": delivery, "combined": True,
                              "published": [n for n in names if delivery and clients[n].get("amnezia")]}))
        elif names:
            print("\n".join(names))
        return
    commands = ("add", "del", "show") if tg else (
        "add", "add-amnezia", "add-local-awg", "del", "show", "disable", "enable", "amnezia-publish", "amnezia-unpublish")
    if len(a) != 2 or cmd not in commands:
        sys.exit("использование: vpnkit-gen.py build | [tg-]list | [tg-]add|del|show <имя>")
    name = a[1]
    if not NAME_RE.match(name) or name.startswith("_"):
        sys.exit("имя клиента: латиница, цифры, . _ -, до 32 знаков, не с «_»")
    u = load_users()
    if cmd == "add":
        if name in u[reg]:
            sys.exit(f"клиент {name} уже есть")
        if tg:
            u[reg][name] = secrets.token_hex(16)
        else:
            u[reg][name] = new_subscription()
        save_users(u)
        build(quiet=True)
        print(json.dumps(tg_link(name, u, m) if tg else card(name, u), ensure_ascii=False))
    elif cmd in ("add-amnezia", "add-local-awg"):
        if not re.fullmatch(r"[A-Za-z0-9-][A-Za-z0-9_-]{0,31}", name):
            sys.exit("имя AmneziaWG: латиница, цифры, _ и -, до 32 знаков, не с «_»")
        print(json.dumps(add_amnezia(name, u, local=cmd == "add-local-awg"), ensure_ascii=False))
    elif cmd.startswith("amnezia-"):
        if name not in u[reg]:
            sys.exit(f"клиента {name} нет")
        publish_amnezia(cmd, name, u)
    elif cmd in ("disable", "enable"):
        if name not in u[reg]:
            sys.exit(f"клиента {name} нет")
        set_client_enabled(name, u, cmd == "enable")
        print(json.dumps(card(name, load_users()), ensure_ascii=False))
    elif cmd == "del":
        if name not in u[reg]:
            sys.exit(f"клиента {name} нет")
        if not tg:
            profile = u[reg][name].get("amnezia")
            if profile and profile.get("local_public"):
                local_awg_remove(name, profile["local_public"])
            remove_amnezia_files(profile, env("sub"))
        del u[reg][name]
        save_users(u)
        build(quiet=True)
        print(f"клиент {name} удалён")
    else:
        if name not in u[reg]:
            sys.exit(f"клиента {name} нет")
        print(json.dumps(tg_link(name, u, m) if tg else card(name, u), ensure_ascii=False))


if __name__ == "__main__":
    # Таймер и команды управления используют один реестр и каталог подписок.
    os.makedirs(ETC, mode=0o700, exist_ok=True)
    with open(ETC + "/.gen.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        main()

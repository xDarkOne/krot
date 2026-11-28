#!/usr/bin/env python3
"""Owner-local cascade maintenance. Updates only services installed by Krot."""
import argparse
import datetime as dt
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile

CONFIG = Path("/etc/vpnkit/autoupdate.json")
ALERT = Path("/etc/vpnkit/alert.env")
STATE = Path("/var/lib/autoupdate")
GRUB_PIN = Path("/etc/default/grub.d/99-vpnkit-kernel.cfg")
TRIAL = "trial.json"
REPOS = {"xray": "XTLS/Xray-core", "singbox": "SagerNet/sing-box", "aivpn": "infosave2007/aivpn"}
SLOTS = {
    "xray": (
        ("/usr/local/bin/xray", "xray.service", "/usr/local/etc/xray/config.json"),
        ("/usr/local/lib/vpnkit/cascade/xray", "vpnkit-cascade-xray.service", "/etc/vpnkit/cascade/xray.json"),
        ("/usr/local/lib/vpnkit/gemini/xray", "vpnkit-gemini.service", "/etc/vpnkit/gemini.json"),
    ),
    "singbox": (
        ("/usr/bin/sing-box", "sing-box.service", "/etc/sing-box/config.json"),
        ("/usr/local/lib/vpnkit/cascade/sing-box", "vpnkit-cascade-tun.service", "/etc/vpnkit/cascade/tun.json"),
    ),
    "aivpn": (("/usr/local/bin/aivpn-server", "aivpn-server.service", "/etc/aivpn/server.json"),),
}
XRAY_ASSETS = ("/usr/local/share/xray/geoip.dat", "/usr/local/share/xray/geosite.dat")
AIVPN_MASKS = Path("/var/lib/aivpn/masks")


def run(*argv, timeout=30, env=None):
    return subprocess.run(argv, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          timeout=timeout, env=env, check=True).stdout.strip()


def active(unit):
    try:
        run("systemctl", "is-active", "--quiet", unit)
        return True
    except (OSError, subprocess.SubprocessError):
        return False


def atomic(path, data, mode=0o600):
    path = Path(path)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            os.fchmod(stream.fileno(), mode)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            stream.close()
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def read(name, default=None):
    try:
        return json.loads((STATE / name).read_text())
    except FileNotFoundError:
        return default


def save(name, value):
    atomic(STATE / name, json.dumps(value, ensure_ascii=False).encode())


def notify(message):
    print(message, flush=True)
    try:
        previous = read("events.json", [])
        save("events.json", (previous + [{"time": int(time.time()), "text": message}])[-60:])
        settings = dict(line.split("=", 1) for line in ALERT.read_text().splitlines() if "=" in line)
        bot_credential = settings.get("TG_TOKEN", "").strip('"')
        if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", bot_credential):
            return
        for chat in settings.get("TG_CHATS", "").strip('"').split():
            body = urllib.parse.urlencode({"chat_id": chat, "text": message}).encode()
            try:
                with urllib.request.urlopen(f"https://api.telegram.org/bot{bot_credential}/sendMessage", body, timeout=10) as response:
                    if not json.load(response).get("ok"):
                        print("Telegram: отправка не подтверждена", flush=True)
            except (OSError, ValueError):
                print("Telegram: отправка не подтверждена", flush=True)
    except (OSError, ValueError):
        pass


def version(value):
    match = re.search(r"(?<![0-9])v?([0-9]+)\.([0-9]+)\.([0-9]+)", value)
    return tuple(int(x) for x in match.groups()) if match else ()


def installed(name, executable):
    return version(run(executable, "--version" if name == "aivpn" else "version"))


def releases(name):
    url = f"https://api.github.com/repos/{REPOS[name]}/releases?per_page=30"
    request = urllib.request.Request(url, headers={"User-Agent": "krot-autoupdate", "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(request, timeout=20) as response:
        return json.load(response)


def select_release(data, current, days, same_minor, rejected, now):
    candidates = []
    for release in data:
        tag = release["tag_name"]
        v = version(tag)
        if not re.fullmatch(r"v?[0-9]+\.[0-9]+\.[0-9]+", tag) or release["draft"] or release["prerelease"]:
            continue
        if v <= current or tag in rejected or (same_minor and v[:2] != current[:2]):
            continue
        published = dt.datetime.fromisoformat(release["published_at"].replace("Z", "+00:00"))
        if now - published >= dt.timedelta(days=days):
            candidates.append((v, release))
    return max(candidates, key=lambda item: item[0])[1] if candidates else None


def verified_asset(release, repository, filename, destination):
    tag = release["tag_name"]
    asset = next((asset for asset in release["assets"] if asset["name"] == filename), {})
    digest = asset.get("digest") or ""
    url = f"https://github.com/{repository}/releases/download/{tag}/{filename}"
    if asset.get("browser_download_url") != url or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
        raise ValueError("нет заверенной контрольной суммы артефакта")
    request = urllib.request.Request(url, headers={"User-Agent": "krot-autoupdate"})
    checksum = hashlib.sha256()
    with urllib.request.urlopen(request, timeout=45) as response, destination.open("wb") as stream:
        remaining = 350 * 1024 * 1024
        while block := response.read(1024 * 1024):
            remaining -= len(block)
            if remaining < 0:
                raise ValueError("размер релиза превышает лимит")
            checksum.update(block)
            stream.write(block)
    if "sha256:" + checksum.hexdigest() != digest:
        raise ValueError("SHA-256 не совпал")


def release_files(name, release, work, arch):
    tag = release["tag_name"]
    v = tag.removeprefix("v")
    xarch, aiarch = {"amd64": ("64", "x86_64"), "arm64": ("arm64-v8a", "aarch64")}[arch]
    package = work / "download"
    repo = REPOS[name]
    if name == "xray":
        verified_asset(release, repo, f"Xray-linux-{xarch}.zip", package)
        with zipfile.ZipFile(package) as archive:
            for member in ("xray", "geoip.dat", "geosite.dat"):
                with archive.open(member) as source, (work / member).open("wb") as stream:
                    shutil.copyfileobj(source, stream)
        binary = work / "xray"
    elif name == "singbox":
        verified_asset(release, repo, f"sing-box_{v}_linux_{arch}.deb", package)
        run("dpkg-deb", "-x", str(package), str(work / "deb"))
        binary = work / "deb/usr/bin/sing-box"
    else:
        verified_asset(release, repo, f"aivpn-server-linux-{aiarch}", package)
        binary = package
        if any(asset.get("name") == "masks.tar.gz" for asset in release["assets"]):
            verified_asset(release, repo, "masks.tar.gz", work / "masks.tar.gz")
            masks = work / "masks"
            masks.mkdir()
            with tarfile.open(work / "masks.tar.gz", "r:gz") as archive:
                for member in archive:
                    filename = Path(member.name).name
                    if not member.isfile() or not re.fullmatch(r"[A-Za-z0-9_.-]+\.json", filename):
                        continue
                    if member.size > 4 * 1024 * 1024 or len(list(masks.iterdir())) >= 512:
                        raise ValueError("некорректный архив масок AIVPN")
                    with archive.extractfile(member) as stream:
                        content = stream.read()
                    json.loads(content)
                    (masks / filename).write_bytes(content)
    binary.chmod(0o755)
    return binary


def health(units):
    if any(not active(unit) for unit in units):
        raise RuntimeError("одна из служб не запустилась")
    restart_counts = {unit: run("systemctl", "show", "-p", "NRestarts", "--value", unit) for unit in units}
    time.sleep(6)
    if any(not active(unit) or run("systemctl", "show", "-p", "NRestarts", "--value", unit) != count
           for unit, count in restart_counts.items()):
        raise RuntimeError("после обновления служба перезапускается")
    watch = Path("/usr/local/lib/vpnkit/cascade/watch")
    config = Path("/etc/vpnkit/cascade/watch.json")
    if watch.is_file() and config.is_file() and any("vpnkit-cascade-" in unit for unit in units):
        run(str(watch), str(config), "probe", "sbtun", timeout=20)


def component_files(name, slots):
    return [item[0] for item in slots] + (list(XRAY_ASSETS) if name == "xray" and any(unit == "xray.service" for _, unit, _ in slots) else [])


def validate(name, binary, work, slots):
    for _, _, config in slots:
        if name == "xray":
            run(str(binary), "run", "-test", "-config", config, env=dict(os.environ, XRAY_LOCATION_ASSET=str(work)))
        elif name == "singbox":
            run(str(binary), "check", "-c", config)
        else:
            help_text = run(str(binary), "--help")
            if any(flag not in help_text for flag in ("--list-clients", "--add-client", "--remove-client", "--show-client")):
                raise ValueError("обновление AIVPN несовместимо с управлением клиентами")
            run(str(binary), "--config", config, "--list-clients")


def restart(units):
    if units:
        run("systemctl", "restart", *units, timeout=75)


def restore(targets, folder):
    for i, target in enumerate(targets):
        snapshot = folder / str(i)
        if snapshot.is_file():
            atomic(target, snapshot.read_bytes(), snapshot.stat().st_mode & 0o777)
        else:
            Path(target).unlink(missing_ok=True)


def recover_pending():
    pending = read("pending.json")
    if pending is None:
        return
    version_state = read("versions.json", {}).get(pending["name"], {})
    if version_state.get("last_transaction") == pending["snapshot"]:
        (STATE / "pending.json").unlink()
        return
    folder = STATE / pending["snapshot"]
    if not folder.is_dir():
        raise ValueError("не найден снимок прерванной установки")
    restore(pending["targets"], folder)
    restart(pending["units"])
    notify(f'{pending["name"]}: восстановлена предыдущая версия после прерванного обновления')
    (STATE / "pending.json").unlink()
    shutil.rmtree(folder)


def update_component(name, days, arch):
    slots = [slot for slot in SLOTS[name] if Path(slot[0]).is_file() and Path(slot[2]).is_file() and active(slot[1])]
    if not slots:
        return
    versions = [installed(name, path) for path, _, _ in slots]
    if not all(versions):
        raise ValueError("не удалось определить установленную версию")
    state = read("versions.json", {})
    rejected = state.get(name, {}).get("rejected", [])
    release = select_release(releases(name), min(versions), days, name == "singbox", rejected, dt.datetime.now(dt.timezone.utc))
    if not release:
        return
    tag = release["tag_name"]
    slots = [slot for slot, old in zip(slots, versions) if old < version(tag)]
    targets = component_files(name, slots)
    units = [slot[1] for slot in slots]
    with tempfile.TemporaryDirectory(dir=STATE) as path:
        work = Path(path)
        binary = release_files(name, release, work, arch)
        validate(name, binary, work, slots)
        if name == "aivpn" and AIVPN_MASKS.is_dir():
            targets.extend(str(AIVPN_MASKS / mask.name) for mask in sorted((work / "masks").glob("*.json")))
        snapshot = Path(tempfile.mkdtemp(dir=STATE, prefix=name + ".snapshot-"))
        for i, target in enumerate(targets):
            if Path(target).exists():
                shutil.copy2(target, snapshot / str(i))
        save("pending.json", {"targets": targets, "units": units, "name": name, "snapshot": snapshot.name})
        for target in targets:
            path = Path(target)
            data_file = target in XRAY_ASSETS or path.parent == AIVPN_MASKS
            source = (work / "masks" / path.name if path.parent == AIVPN_MASKS
                      else work / path.name if data_file else binary)
            atomic(target, source.read_bytes(), 0o644 if data_file else 0o755)
        try:
            restart(units)
            health(units)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
            recover_pending()
            state.setdefault(name, {}).setdefault("rejected", []).append(tag)
            save("versions.json", state)
            raise
        previous_name = state.get(name, {}).get("snapshot")
        (snapshot / "metadata").write_text(json.dumps({"targets": targets, "units": units, "tag": tag}))
        state.setdefault(name, {}).update({"installed": tag, "snapshot": snapshot.name, "last_transaction": snapshot.name})
        save("versions.json", state)
        (STATE / "pending.json").unlink()
        if previous_name and previous_name != snapshot.name:
            shutil.rmtree(STATE / previous_name, ignore_errors=True)
        notify(f"{name}: установлена {tag}, службы прошли проверку")


def rollback(name):
    recover_pending()
    state = read("versions.json", {})
    previous_name = state.get(name, {}).get("snapshot")
    if not previous_name:
        raise ValueError("для компонента нет предыдущей версии")
    previous = STATE / previous_name
    meta = json.loads((previous / "metadata").read_text())
    snapshot = Path(tempfile.mkdtemp(dir=STATE, prefix=name + ".rollback-"))
    for i, target in enumerate(meta["targets"]):
        if Path(target).is_file():
            shutil.copy2(target, snapshot / str(i))
    save("pending.json", {"targets": meta["targets"], "units": meta["units"], "name": name, "snapshot": snapshot.name})
    try:
        restore(meta["targets"], previous)
        restart(meta["units"])
        health(meta["units"])
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        recover_pending()
        raise
    state.setdefault(name, {}).setdefault("rejected", []).append(meta["tag"])
    state[name].pop("installed", None)
    state[name].pop("snapshot", None)
    state[name]["last_transaction"] = snapshot.name
    save("versions.json", state)
    (STATE / "pending.json").unlink()
    shutil.rmtree(snapshot)
    shutil.rmtree(previous)
    notify(f'{name}: выполнен откат версии {meta["tag"]}')


def grub_entry(kernel):
    config = Path("/boot/grub/grub.cfg").read_text()
    submenu = re.search(r"submenu '[^']*' \$menuentry_id_option '(gnulinux-advanced-[A-Za-z0-9-]+)'", config)
    entry = re.search(r"\$menuentry_id_option '(gnulinux-" + re.escape(kernel) + r"-advanced-[A-Za-z0-9-]+)'", config)
    return f"{submenu[1]}>{entry[1]}" if submenu and entry else None


def pin_kernel(kernel):
    choice = grub_entry(kernel)
    if not choice:
        raise ValueError("у ядра нет записи GRUB")
    old = GRUB_PIN.read_bytes() if GRUB_PIN.is_file() else None
    atomic(GRUB_PIN, f'GRUB_DEFAULT="{choice}"\n'.encode(), 0o644)
    try:
        run("update-grub", timeout=120)
    except (OSError, subprocess.SubprocessError):
        if old is None:
            GRUB_PIN.unlink(missing_ok=True)
        else:
            atomic(GRUB_PIN, old, 0o644)
        raise


def schedule_kernel(role):
    if not Path("/boot/grub/grub.cfg").is_file() or not all(shutil.which(name) for name in ("grub-reboot", "update-grub", "modinfo")):
        return
    if read(TRIAL) or dt.date.today().timetuple().tm_yday % 2 != (0 if role == "entry" else 1):
        return
    running = os.uname().release
    versions = [path.name.removeprefix("vmlinuz-") for path in Path("/boot").glob("vmlinuz-*")]
    rejected = read("kernel-rejected.json", [])
    newer = [v for v in versions if re.fullmatch(r"[A-Za-z0-9.+~-]+", v) and
             subprocess.run(["dpkg", "--compare-versions", v, "gt", running], check=False).returncode == 0 and
             v not in rejected]
    if not newer:
        return
    candidate = newer[0]
    for available in newer[1:]:
        if subprocess.run(["dpkg", "--compare-versions", available, "gt", candidate], check=False).returncode == 0:
            candidate = available
    run("modinfo", "-k", candidate, "amneziawg")
    if not (active("awg-quick@awg0.service") and Path("/sys/module/amneziawg").is_dir()):
        raise ValueError("пробная загрузка требует работающий awg0")
    next_entry = grub_entry(candidate)
    if not next_entry:
        raise ValueError("новое ядро отсутствует в GRUB")
    pin_kernel(running)
    save(TRIAL, {"new": candidate, "old": running})
    try:
        run("grub-reboot", next_entry)
        run("systemd-run", "--on-active=25", "/usr/bin/systemctl", "reboot")
    except (OSError, subprocess.SubprocessError):
        run("grub-editenv", "-", "unset", "next_entry")
        (STATE / TRIAL).unlink(missing_ok=True)
        raise
    notify(f"Пробная загрузка {running} → {candidate}. Предыдущее ядро сохранено.")


def check_kernel():
    record = read(TRIAL)
    if not record:
        return
    running = os.uname().release
    if running != record["new"]:
        save("kernel-rejected.json", read("kernel-rejected.json", []) + [record["new"]])
        (STATE / TRIAL).unlink()
        notify(f'Откат ядра: {record["new"]} не прошло проверку, работает {running}')
        return
    peer_config = json.loads(CONFIG.read_text())
    peer = peer_config.get("peer_ip")
    for _ in range(18):
        try:
            run("modinfo", "-k", running, "amneziawg")
            if active("awg-quick@awg0.service") and Path("/sys/module/amneziawg").is_dir() and peer:
                run("ping", "-I", "awg0", "-c", "1", "-W", "2", peer, timeout=4)
                pin_kernel(running)
                (STATE / TRIAL).unlink()
                notify(f"Ядро {running} прошло проверку awg0")
                return
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
        time.sleep(5)
    pin_kernel(record["old"])
    run("systemctl", "--no-block", "reboot")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", nargs="?", default="status", choices=("status", "run", "check-kernel", "pause", "resume", "rollback"))
    parser.add_argument("component", nargs="?", choices=tuple(REPOS))
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--now", action="store_true")
    args = parser.parse_intermixed_args()
    os.umask(0o077)
    STATE.mkdir(parents=True, mode=0o700, exist_ok=True)
    with (STATE / "lock").open("w") as lock:
        if args.command == "status":
            print(json.dumps({"paused": (STATE / "paused").exists(), "versions": read("versions.json", {}),
                              "events": read("events.json", [])[-8:], "trial": read(TRIAL)}, ensure_ascii=False,
                             indent=None if args.json else 2))
            return
        fcntl.flock(lock, fcntl.LOCK_EX)
        if args.command == "pause":
            (STATE / "paused").touch()
            return
        if args.command == "resume":
            (STATE / "paused").unlink(missing_ok=True)
            return
        if args.command == "check-kernel":
            check_kernel()
            return
        if args.command == "rollback":
            if not args.component:
                parser.error("для отката укажите компонент")
            rollback(args.component)
            return
        if (STATE / "paused").exists() and not args.now:
            return
        recover_pending()
        config = json.loads(CONFIG.read_text())
        arch = run("dpkg", "--print-architecture")
        if not args.component:
            try:
                env = dict(os.environ, DEBIAN_FRONTEND="noninteractive", NEEDRESTART_MODE="l")
                run("apt-get", "update", "-qq", timeout=720, env=env)
                run("unattended-upgrade", timeout=1200, env=env)
            except (OSError, subprocess.SubprocessError) as error:
                notify(f"APT: обновление не завершилось ({type(error).__name__})")
        for name in (args.component,) if args.component else REPOS:
            try:
                update_component(name, 3 if config["role"] == "entry" else 4, arch)
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, KeyError) as error:
                notify(f"{name}: обновление не завершилось ({type(error).__name__})")
                if read("pending.json"):
                    recover_pending()
        if not args.component and config["kernel_trial"]:
            try:
                schedule_kernel(config["role"])
            except (OSError, ValueError, subprocess.SubprocessError) as error:
                notify(f"Ядро: пробная загрузка отложена ({type(error).__name__})")


if __name__ == "__main__":
    main()

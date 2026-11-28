#!/bin/bash
# vpnkit-backup — зашифрованная резервная копия состояния узла.
#
# Шифрование — открытыми ключами из /etc/vpnkit/backup.recipients (ключ пульта
# на ПК с пультом). Узел копию СОЗДАЁТ, но прочитать её не может.
# Настройки — /etc/vpnkit/backup.conf:
#   NODE=ru                     имя узла в именах файлов
#   PATHS="..."                 что копировать (несуществующее пропускается)
#   EXCLUDES="..."              что не копировать (шаблоны tar)
#   SQLITE="..."                базы SQLite: копируются через backup API (целостно)
#   KEEP=7                      сколько своих копий держать
#   PEER=10.100.0.1             соседний узел по SSH (туннель): туда кладётся копия,
#                               оттуда забирается копия соседа (пусто — не обмениваться)
#   PEER_KEEP=7
# Каталоги: /var/backups/vpnkit (свои), /var/backups/vpnkit-peer (копии соседа).
set -euo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
umask 077
CONF=/etc/vpnkit/backup.conf
RCPT=/etc/vpnkit/backup.recipients
OUT=/var/backups/vpnkit
PEER_DIR=/var/backups/vpnkit-peer
log() { logger -t vpnkit-backup "$*"; echo "$*"; }
fail() { log "ОШИБКА: $*"; exit 1; }

# shellcheck source=/dev/null
. "$CONF"
: "${NODE:?}" "${PATHS:?}" "${KEEP:=7}" "${PEER:=}" "${PEER_KEEP:=7}" "${EXCLUDES:=}" "${SQLITE:=}"
[ -s "$RCPT" ] || fail "нет $RCPT — некому шифровать"
mkdir -p "$OUT" "$PEER_DIR"; chmod 700 "$OUT" "$PEER_DIR"
exec 9>"$OUT/.lock"
flock -n 9 || fail "копия этого узла уже создаётся"
rm -f "$OUT"/*.part

ts=$(date +%Y%m%d-%H%M%S)
name="$NODE-$ts"
tmp=$(mktemp -d); trap 'rm -rf "$tmp"; rm -f "$OUT/$name.tar.gz.age.part"' EXIT

# 1. целостные копии баз SQLite (живые базы с WAL нельзя просто tar-ить)
mkdir -p "$tmp/sqlite" "$tmp/meta"
db_index=0
: > "$tmp/sqlite/manifest.tsv"
for db in $SQLITE; do
  [ -f "$db" ] || continue
  case "$db" in /*) ;; *) fail "путь SQLite должен быть абсолютным: $db" ;; esac
  db_index=$((db_index + 1))
  snapshot="db-$db_index"
  python3 - "$db" "$tmp/sqlite/$snapshot" <<'EOF'
import sqlite3, sys
src = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
dst = sqlite3.connect(sys.argv[2])
src.backup(dst); dst.close(); src.close()
EOF
  chmod --reference="$db" "$tmp/sqlite/$snapshot"
  chown --reference="$db" "$tmp/sqlite/$snapshot"
  printf '%s\t%s\n' "$snapshot" "$db" >> "$tmp/sqlite/manifest.tsv"
done

# 1а. метаданные узла для восстановления на чистый VPS (пакеты, юниты, версии)
{
  echo "NODE=$NODE"
  echo "HOST=$(hostname -f 2>/dev/null || hostname)"
  echo "DATE=$(date -Is)"
  echo "KERNEL=$(uname -r)"
  echo "ARCH=$(dpkg --print-architecture)"
  grep -E '^(PRETTY_NAME|VERSION_ID|VERSION_CODENAME)=' /etc/os-release 2>/dev/null || true
} > "$tmp/meta/node.txt"
apt-mark showmanual 2>/dev/null | sort > "$tmp/meta/dpkg-manual.txt" || true
systemctl list-unit-files --state=enabled --no-legend 2>/dev/null | awk '{print $1}' | sort > "$tmp/meta/enabled-units.txt" || true
{
  [ -x /usr/local/bin/xray ] && echo "xray=$(/usr/local/bin/xray version 2>/dev/null | head -1)"
  command -v sing-box >/dev/null 2>&1 && echo "sing-box=$(sing-box version 2>/dev/null | head -1)"
  command -v awg >/dev/null 2>&1 && echo "awg=$(awg --version 2>/dev/null | head -1)"
  [ -f /sys/module/amneziawg/version ] && echo "amneziawg-kmod=$(cat /sys/module/amneziawg/version 2>/dev/null)"
  [ -f /opt/mtproxyl/engine/.version ] && echo "telemt=$(cat /opt/mtproxyl/engine/.version 2>/dev/null)"
  [ -f /opt/mtproxyl/settings.conf ] && grep -E '^(SCRIPT_VERSION|ENGINE_VERSION)=' /opt/mtproxyl/settings.conf 2>/dev/null || true
} > "$tmp/meta/versions.txt" 2>/dev/null || true
{
  ip -br a 2>/dev/null || true
  echo "--- routes v4 ---"
  ip -4 route show 2>/dev/null || true
  echo "--- routes v6 ---"
  ip -6 route show 2>/dev/null || true
} > "$tmp/meta/network.txt"
if grep -qs '^# vpnkit exit-socks' /etc/danted.conf; then
  getent shadow krot-socks | cut -d: -f2 > "$tmp/meta/dante.hash"
  [ -s "$tmp/meta/dante.hash" ] || fail 'нет учётных данных Dante'
fi

# 2. список путей и исключений (шаблоны НЕ раскрывать как маски файлов)
set -f
list=()
for p in $PATHS; do
  case "$p" in
    *[\*\?\[]*)
      while IFS= read -r match; do [ -e "$match" ] && list+=("$match"); done < <(compgen -G "$p" || true)
      ;;
    *) [ -e "$p" ] && list+=("$p") ;;
  esac
done
ex=()
for e in $EXCLUDES; do ex+=("--exclude=$e"); done
set +f

# 3. архив → шифрование; открытый текст на диск не пишется
set +e
set +o pipefail
tar czf - --warning=no-file-changed "${ex[@]}" "${list[@]}" -C "$tmp" sqlite meta 2>"$tmp/tar.err" | age -R "$RCPT" -o "$OUT/$name.tar.gz.age.part"
rc=("${PIPESTATUS[@]}")
set -e
set -o pipefail
{ grep -vE 'Removing leading|socket ignored' "$tmp/tar.err" || true; } | head -5 | while read -r l; do log "tar: $l"; done
# tar: 0 — хорошо, 1 — файл менялся во время чтения (архив цел), больше — ошибка
[ "${rc[1]}" -eq 0 ] || fail "age завершился с кодом ${rc[1]}"
[ "${rc[0]}" -le 1 ] || fail "tar завершился с кодом ${rc[0]}"
mv "$OUT/$name.tar.gz.age.part" "$OUT/$name.tar.gz.age"
sha256sum "$OUT/$name.tar.gz.age" | awk '{print $1}' > "$OUT/$name.sha256"
size=$(du -h "$OUT/$name.tar.gz.age" | cut -f1)

# 4. ротация своих копий
ls -1t "$OUT/$NODE"-*.tar.gz.age 2>/dev/null | tail -n +$((KEEP+1)) | while read -r f; do rm -f "$f" "${f%.tar.gz.age}.sha256"; done

# 5. обмен с соседом: своя копия — к нему, его последняя — к себе
peer_msg=""
if [ -n "$PEER" ]; then
  SSHP=(ssh -o BatchMode=yes -o ConnectTimeout=10 "root@$PEER")
  "${SSHP[@]}" "umask 077; mkdir -p $PEER_DIR && cat > $PEER_DIR/$name.tar.gz.age.part && mv $PEER_DIR/$name.tar.gz.age.part $PEER_DIR/$name.tar.gz.age" < "$OUT/$name.tar.gz.age" \
    || fail "не удалось положить копию соседу $PEER"
  rsum=$("${SSHP[@]}" "sha256sum $PEER_DIR/$name.tar.gz.age" | awk '{print $1}')
  [ "$rsum" = "$(cat "$OUT/$name.sha256")" ] || fail "копия у соседа не совпала по sha256"
  "${SSHP[@]}" "ls -1t $PEER_DIR/$NODE-*.tar.gz.age | tail -n +$((PEER_KEEP+1)) | xargs -r rm -f"
  peer_msg="копия у соседа $PEER сверена по sha256"
  latest=$("${SSHP[@]}" "ls -1t /var/backups/vpnkit/*.tar.gz.age 2>/dev/null | head -1" || true)
  if [ -n "$latest" ] && [ ! -f "$PEER_DIR/$(basename "$latest")" ]; then
    b=$(basename "$latest")
    "${SSHP[@]}" "cat $latest" > "$PEER_DIR/$b.part"
    want=$("${SSHP[@]}" "cat ${latest%.tar.gz.age}.sha256")
    [ "$(sha256sum "$PEER_DIR/$b.part" | awk '{print $1}')" = "$want" ] || fail "копия соседа $b пришла повреждённой"
    mv "$PEER_DIR/$b.part" "$PEER_DIR/$b"
    peer_msg="$peer_msg; забрана копия соседа $b"
  fi
  ls -1t "$PEER_DIR"/*.tar.gz.age 2>/dev/null | grep -v "/$NODE-" | tail -n +$((PEER_KEEP+1)) | xargs -r rm -f
fi
log "готово: $name.tar.gz.age ($size, ${#list[@]} путей); $peer_msg"

#!/bin/bash
# Read-only local inventory. APT results use the existing package index.
set -u
for cmd in xray sing-box aivpn-server telemt awg; do
  if command -v "$cmd" >/dev/null 2>&1; then
    printf '%s: ' "$cmd"
    case "$cmd" in xray|sing-box) flag=version ;; *) flag=--version ;; esac
    "$cmd" "$flag" 2>/dev/null | head -1 || true
  fi
done
printf 'kernel: %s\n' "$(uname -r)"
[ ! -f /var/run/reboot-required ] || echo 'Система сообщает, что требуется перезагрузка; перед ней проверьте DKMS и выбранное ядро.'
if command -v dpkg >/dev/null 2>&1; then
  audit=$(dpkg --audit 2>/dev/null || true)
  [ -z "$audit" ] || printf 'Проблемы пакетов:\n%s\n' "$audit"
fi
if command -v apt >/dev/null 2>&1; then
  echo 'APT: доступные обновления по текущему индексу (индекс не обновляется):'
  apt list --upgradable 2>/dev/null | sed '1{/^Listing/d;}'
fi
if grep -q '^autoupdate.timer' <<<"$(systemctl list-unit-files autoupdate.timer --no-legend 2>/dev/null)"; then
  printf 'autoupdate.timer: '
  systemctl is-enabled autoupdate.timer 2>/dev/null || true
fi

systemctl is-active -q autoupdate.timer || die "таймер автообновлений не запущен"
systemctl is-enabled -q kernel-bootcheck.service || die "проверка пробного ядра не включена"
/usr/local/sbin/autoupdate status --json >/dev/null

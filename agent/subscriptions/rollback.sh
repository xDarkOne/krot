# subscriptions: откат прогона. Каталог с подписками остаётся, но больше не раздаётся.
# Снапшоты включают /h, /i и заголовок routing INCY.
restore_snapshot
nginx -t -q 2>/dev/null && systemctl reload nginx 2>/dev/null || true
say "откат subscriptions выполнен"

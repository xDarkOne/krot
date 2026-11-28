# subscriptions: каждая подписка отдаётся через 443 и содержит ссылки; чужой токен — 404.
: "${VK_SUB_NAME:?}"
port=443
n=0
first_token=""
for t in $(python3 -c 'import json;[print(c["token"]) for c in json.load(open("/etc/vpnkit/users.json"))["clients"].values()]'); do
  body=$(curl -s -m 10 --resolve "$VK_SUB_NAME:$port:127.0.0.1" "https://$VK_SUB_NAME/u/$t")
  k=$(base64 -d <<<"$body" 2>/dev/null | grep -c '://' || true)
  [ "$k" -ge 2 ] || die "подписка …${t: -4} отдаёт $k ссылок"
  [ -n "$first_token" ] || first_token=$t
  n=$((n+1))
done
for t in $(python3 -c 'import json;[print(c["amnezia"]["token"]) for c in json.load(open("/etc/vpnkit/users.json"))["clients"].values() if c.get("amnezia")]'); do
  profile=$(curl -fsS -m 10 --resolve "$VK_SUB_NAME:$port:127.0.0.1" "https://$VK_SUB_NAME/u/$t.vpnuri") \
    || die "профиль AmneziaVPN недоступен"
  case "$profile" in vpn://?*) ;; *) die "неверный ответ для профиля AmneziaVPN" ;; esac
done
for t in $(python3 -c 'import json;[print(c["amnezia"]["feed_token"]) for c in json.load(open("/etc/vpnkit/users.json"))["clients"].values() if c.get("amnezia", {}).get("feed_token")]'); do
  body=$(curl -fsS -m 10 --resolve "$VK_SUB_NAME:$port:127.0.0.1" "https://$VK_SUB_NAME/u/$t") \
    || die "единая подписка INCY недоступна"
  decoded=$(base64 -d <<<"$body") || die "некорректный формат единой подписки INCY"
  [ "$(grep -c '^amneziawg://' <<<"$decoded")" = 1 ] || die "в единой подписке отсутствует профиль AmneziaWG"
  [ "$(grep -c '^vless://' <<<"$decoded")" -ge 2 ] || die "в единой подписке отсутствуют входы VLESS"
done
c=$(curl -s -m 10 -o /dev/null -w '%{http_code}' --resolve "$VK_SUB_NAME:$port:127.0.0.1" "https://$VK_SUB_NAME/u/$(head -c16 /dev/urandom | xxd -p)")
[ "$c" = 404 ] || die "чужой токен отвечает $c, а не 404"
r=""
if [ "${VK_ROUTING:-1}" = 1 ]; then
  for pa in happ:h incy:i; do
    loc=$(curl -s -m 10 -o /dev/null -w '%{redirect_url}' --resolve "$VK_SUB_NAME:$port:127.0.0.1" "https://$VK_SUB_NAME/${pa#*:}" || true)
    case "$loc" in "${pa%%:*}://routing/onadd/"*) r="$r ${pa%%:*}" ;; *) die "/${pa#*:} не отдаёт правила ${pa%%:*}:// (${loc:0:40})" ;; esac
  done
  if [ -n "$first_token" ]; then
    headers=$(curl -sS -m 10 -D - -o /dev/null --resolve "$VK_SUB_NAME:$port:127.0.0.1" "https://$VK_SUB_NAME/u/$first_token") ||
      die "не удалось прочитать заголовки подписки INCY"
    grep -qi '^routing: incy://routing/onadd/' <<<"$headers" ||
      die "в подписке нет заголовка routing для INCY"
  fi
  r="; правила маршрутизации:$r"
fi
say "проверка подписок: $n отдаются, чужой токен — 404$r"

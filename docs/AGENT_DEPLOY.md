# Плейбук развёртывания `krot` с помощью ИИ-агента

Этот документ позволяет любому ИИ-агенту (Codex, Antigravity, Claude Code, Cursor и др.) быстро, безопасно и воспроизводимо развернуть полный VPN-каскад (или одиночный сервер) из репозитория `krot` с помощью CLI, без запуска GUI-приложения.

---

## Принцип работы агента

- **Всегда используй бинарник `krot` CLI** — не собирай конфиги `awg`, `xray`, `sing-box`, `nginx`, `nftables` вручную по SSH. `krot` автоматически генерирует криптостойкие ключи/пароли/обфускацию, согласует оба узла, делает снимки до каждого шага, применяет таймер «мёртвой руки» (`deadman`) и откатывает сбойный модуль.
- **Не сохраняй и не печатай секреты** (пароли root, токены Telegram/Cloudflare, приватные ключи). Никогда не коммить `inventory.yaml`, `secrets.age` и `*.age`.
- **Если выход (`exit`) не виден напрямую с ПК из РФ** — сначала подними `bootstrap` на входе (`entry`), а к выходу ходи через SSH `jump` (поддерживается прямо в `inventory.yaml` и `--via`).

---

## Шаг 0. Собери входные данные у пользователя

Запроси у пользователя **одним сообщением** минимальный набор данных:

1. **Схема:** `cascade` (два VPS: вход в РФ `ru` + выход за границей `eu`, рекомендуется) или `solo` (один зарубежный VPS).
2. **Доступ к серверам** (чистые KVM VPS с Ubuntu 24.04/26.04 LTS или Debian 12/13):
   - IPv4 входа (`ENTRY_IP`) и IPv4 выхода (`EXIT_IP`);
   - доступ: пароль `root` (используется один раз для `bootstrap`, потом отключается) или готовый SSH-ключ.
3. **Домен** (например `example.org`) + способ настройки DNS:
   - либо **API-токен Cloudflare** с правами `Zone:DNS:Edit` + `Zone:Zone:Read` на этот домен (агент сам создаст A-записи с TTL 60 с и сохранит токен для автопереезда);
   - либо пользователь создаёт A-записи вручную (проксирование **выключено**, TTL **60 с**):
     - на `ENTRY_IP`: `es.<домен>`, `ru.<домен>`, `web.<домен>` (и опционально корневой `<домен>`);
     - на `EXIT_IP`: `en.<домен>`.
4. **Telegram (для бота управления, Mini App и алертов):**
   - токен бота от `@BotFather` (попроси пользователя предварительно нажать `/start` в своём боте);
   - числовой Telegram ID администратора.
5. **Опциональные модули (спроси, нужны ли):**
   - отдельный бот для MTProxyL (`mtproxy.tgbot_token`);
   - глобальный IPv6 на выходе (`cascade-awg0.exit_ipv6`) и маршрут `gemini-route` (Gemini через IPv6 выхода);
   - публичный SOCKS5 (`public-socks` поверх `exit-socks` Dante);
   - дополнительные транспорты: `aivpn`, `csqtt`, `warp-ru`, `autoupdate`, `client-awg-legacy` (AWG 2.0 для старых клиентов).

---

## Шаг 1. Подготовь CLI `krot`

В корне репозитория собери актуальный CLI (или скачай `krot-cli-*` из [Releases](https://github.com/xDarkOne/krot/releases/latest)):

```bash
go build -o ./krot ./cmd/krot
./krot version
```

Проверь список всех доступных модулей и умолчаний:

```bash
./krot catalog cascade
```

---

## Шаг 2. Инициализируй хранилище секретов и `inventory.yaml`

1. Создай ключ пульта (`~/.krot/age.key`) и пустое зашифрованное хранилище `secrets.age`:

```bash
./krot secrets init --key
```

> Напомни пользователю сохранить резервную копию `~/.krot/age.key` (и после установки — `secrets.age`): без этого ключа невозможно расшифровать бэкапы серверов и хранилище.

2. Создай локальный `inventory.yaml` (игнорируется Git) на основе [inventory.cascade.example.yaml](../inventory.cascade.example.yaml) или [inventory.solo.example.yaml](../inventory.solo.example.yaml):
   - Подставь реальные `host` (`ENTRY_IP`, `EXIT_IP`), `domain`, поддомены (`es.`, `ru.`, `web.`, `en.`), пути SSH-ключей (`~/.krot/keys/ru_ed25519`, `~/.krot/keys/eu_ed25519`).
   - Вход по умолчанию использует **XHTTP на TCP/443** (через nginx SNI stream, без открытого `4443`), **Hysteria2** на UDP/443, **AmneziaWG 3.1** на случайном высоком UDP-порту, **MTProxyL** на TCP/443 + WEB Proxy, **split-routing**, **traffic-guard**, **monitoring**, **backup** (с `vpnkit-restore.sh` и зеркалированием копий) и **relocate** (с `vpnkit-reip`, `vpnkit-dns`, `vpnkit-peerfollow`).
   - Для полного каскада включи нужные модули в `inventory.yaml`:
     - на `ru` (`entry`): `vpn-bot`, `vpn-panel`, `hysteria2: {per_client: true}`, `autoupdate`, при необходимости `aivpn`, `csqtt`, `warp-ru`, `public-socks`, `gemini-route`;
     - на `eu` (`exit`): `cascade-awg0` (с `exit_ipv6` и/или TCP-резервом), `nginx-tls: {names: [en.<домен>]}`, `autoupdate`, при необходимости `exit-socks`, `gemini-route`.
   - **Важное правило зависимостей:**
     - `gemini-route` должен быть включён на **обоих** узлах (`exit` и `entry`);
     - `public-socks` на `entry` требует `exit-socks` на `exit`;
     - если `eu` недоступен с ПК напрямую, добавь `jump` в секцию `ssh` узла `eu`.

---

## Шаг 3. Настрой и проверь DNS (Cloudflare TTL 60 с)

Если пользователь дал токен Cloudflare (`Zone:DNS:Edit` + `Zone:Zone:Read`), передай его через переменную окружения (не записывая в файлы/историю):

```bash
export KROT_CF_TOKEN="<токен_от_пользователя>"
./krot dns-create example.org \
  es.example.org=203.0.113.10 \
  ru.example.org=203.0.113.10 \
  web.example.org=203.0.113.10 \
  en.example.org=198.51.100.20
unset KROT_CF_TOKEN
```

Команда создаст только отсутствующие A-записи с `proxied=false` и **`ttl=60`** (существующие не перезаписывает).

Проверь резолв **каждого** имени до установки `nginx-tls` (иначе Let's Encrypt не выпустит сертификат):

```bash
./krot dns es.example.org 203.0.113.10
./krot dns ru.example.org 203.0.113.10
./krot dns web.example.org 203.0.113.10
./krot dns en.example.org 198.51.100.20
```

---

## Шаг 4. Precheck, Bootstrap и запись секретов

1. Проверь пригодность обоих VPS (для входа — с выключенным VPN на ПК):

```bash
./krot precheck 203.0.113.10 entry
./krot precheck 198.51.100.20 exit
# Если выход недоступен напрямую (после bootstrap ru):
# ./krot precheck 198.51.100.20 exit --via ru
```

2. Переведи оба сервера на SSH по ключу и отключи вход по паролю (пароль root передавай через переменную окружения из `ssh.password_env`, затем сразу `unset`):

```bash
./krot bootstrap ru
./krot bootstrap eu
./krot reach all
```

3. Настрой Telegram-бота и дополнительные секреты в `secrets.age` (все значения передавай через stdin/интерактивно, не в аргументах CLI):

```bash
# Бот оповещений, управления и Mini App (пользователь предварительно нажал /start в боте)
./krot alerts set

# Опционально: отдельный токен бота MTProxyL
./krot secrets set ru/mtproxy/tgbot_token

# Опционально: токен Cloudflare DNS для автоматического переезда (vpnkit-dns / relocate)
./krot secrets set _global/cloudflare/dns_token
```

---

## Шаг 5. Развёртывание (`deploy`)

1. Сначала просмотри план установки (без `--yes` покажет все шаги и порядок `exit` → `entry`):

```bash
./krot deploy --yes
```

2. `krot deploy` идемпотентен:
   - устанавливает модули в строгом порядке зависимостей (`base-host` → `amneziawg` → `nginx-tls` на `exit` → `cascade-awg0` → `exit-socks` → `public-socks` → `split-routing` → `client-awg` → `nginx-tls`/`xray` на `entry` → `gemini-route` → `hysteria2` → `subscriptions` → `mtproxy` → `traffic-guard` → `relocate` → `monitoring` → `vpn-bot` → `vpn-panel` → `autoupdate` → `backup`);
   - каждый модуль проходит `preflight → install → verify`, а при сбое автоматически откатывается через `rollback`;
   - при повторном запуске `./krot deploy --yes` пропускает уже установленные модули и продолжает с места остановки.

3. Если нужно доустановить или обновить отдельный модуль:

```bash
./krot install ru <модуль> --yes
./krot update --yes
```

---

## Шаг 6. Верификация и выдача первого клиента

После успешного `deploy` обязательно прогони полную проверку:

```bash
./krot status all
./krot doctor all
```

Проверь ключевые инварианты на узлах (через `./krot run`):

```bash
./krot run ru 'systemctl --failed --no-pager && /usr/local/sbin/vpnkit-watch.sh'
./krot run eu 'systemctl --failed --no-pager && /usr/local/sbin/vpnkit-watch.sh'
```

Создай тестовый профиль для владельца и покажи ссылки/QR:

```bash
# Объединённая подписка (Hysteria2 + VLESS XHTTP:443 + PQ + AmneziaWG)
./krot clients add ru admin --combined

# Telegram MTProto-прокси (FakeTLS + WEB Proxy)
./krot clients add ru admin --tg

# Если включён public-socks — вывести адрес и пароль SOCKS5
./krot socks ru
```

Забери и проверь первые зашифрованные бэкапы на ПК владельца:

```bash
./krot backup pull all
./krot backup verify ~/.krot/backups/ru/ru-*.tar.gz.age entry
./krot backup verify ~/.krot/backups/eu/eu-*.tar.gz.age exit
```

---

## Шаг 7. Эксплуатация, переезд при блокировке IP и восстановление

| Задача | Команда |
|---|---|
| Проверка состояния и здоровья всех модулей | `./krot status all` и `./krot doctor all` |
| Обновление модулей после обновления `krot` | `./krot update --yes` |
| Сверка версий компонентов с релизами авторов | `./krot profile diff` |
| Переезд после клона VPS у хостера (в VNC-консоли клона) | `relocate-<узел> НОВЫЙ_IP` (и затем `relocate-<узел> --v6 НОВЫЙ_IPV6`) |
| Ручной перенос DNS в Cloudflare (с сервера) | `vpnkit-dns move СТАРЫЙ_IP НОВЫЙ_IP --apply` |
| Восстановление из бэкапа на чистый VPS другого хостера | `bash /root/vpnkit-restore.sh /root/<архив>.tar.gz.age /root/age.key` (затем `shred -u /root/age.key`) |
| Статус и откат автообновлений компонентов | `/usr/local/sbin/autoupdate status` / `autoupdate rollback <компонент>` |
| Лимиты скорости на устройство AWG (на `entry`) | `/usr/local/sbin/vpnkit-client-limits status` |
| Экстренная пауза автопереезда | `touch /etc/vpnkit/autoreip.off /etc/vpnkit/peerfollow.off` |

---

## Чек-лист завершения для агента

Перед тем как отрапортовать пользователю об успехе, убедись:
- [ ] `./krot status all` и `./krot doctor all` без ошибок, `0 failed units` на обоих серверах.
- [ ] Все 4–5 доменов отвечают `HTTPS 200` с валидными сертификатами Let's Encrypt.
- [ ] Каскад `awg0` и резерв (если включён) проверены.
- [ ] Выдан рабочий клиент (`--combined` и `--tg`) и проверен выход с IP `exit`.
- [ ] Бэкапы стянуты на ПК (`./krot backup pull all`) и расшифровка проверена (`backup verify`).
- [ ] Пользователю передано напоминание сохранить `~/.krot/age.key` и `secrets.age` в надёжное место.
- [ ] В рабочем дереве Git нет неотфильтрованных секретов (если агент работает в клоне репо: `bash tools/redact-check.sh` → `чисто`).

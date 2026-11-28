# AGENTS.md — инструкции для ИИ-агентов по репозиторию `krot`

Этот файл предназначен для ИИ-агентов (Codex, Antigravity, Claude Code, Cursor и др.), которым пользователь поручил **развернуть VPN-каскад с помощью `krot`** или **вносить изменения в код репозитория**.

## 1. Если пользователь просит развернуть или обновить VPN как в `krot`

**Полный пошаговый плейбук:** [docs/AGENT_DEPLOY.md](docs/AGENT_DEPLOY.md) — обязательно прочитай его перед началом работы.

Главные принципы для агента:
1. **Сначала определи режим: новая установка или обновление существующей.**
   - Проверь локально наличие `inventory.yaml`, `secrets.age`, `~/.krot/age.key` (и `~/.vpnkit/age.key`).
   - Если `inventory.yaml` и `secrets.age` уже есть — **НИКОГДА не запускай `krot secrets init`** и не перезаписывай `secrets.age` / `age.key`! Иди по сценарию безопасного обновления из [docs/AGENT_DEPLOY.md](docs/AGENT_DEPLOY.md#обновление-со-старой-версии-krot) (сначала `./krot backup pull all`, проверка `XHTTP_PORT` на входе, `./krot update --yes` / `./krot deploy --yes`).
2. **Используй CLI `krot`, а не ручную правку серверов по SSH.** `krot deploy` / `krot update` сам делает снимки до каждого шага, страхуется таймером «мёртвой руки», согласует ключи/порты между входом и выходом, применяет строгий порядок установки (`exit` → `entry`) и откатывает сбойный шаг.
3. **Не ломай действующих клиентов при обновлении.**
   - В старых версиях `krot` (`<= v0.2.0`) `xhttp_port` по умолчанию был `4443`, а с `v0.3.0` стал `443`. Перед `update` проверь `XHTTP_PORT` в `/etc/vpnkit/xray.env` на входе: либо закрепи `xhttp_port: 4443` в `inventory.yaml`, либо предупреди пользователя, что после перехода на `443` клиентам нужно обновить подписку.
   - Не отключай действующие клиентские входы (`awg1`, `wg2`, `vk-turn-proxy`), пока не проверишь активных пиров и не получишь подтверждение пользователя.
4. **Не хардкодь и не свети секреты.**
   - Пароли root, токены Telegram и Cloudflare **никогда** не записывай в `inventory.yaml`, историю команд с открытыми аргументами, коммиты или логи.
   - Передавай секреты через переменные окружения (`KROT_CF_TOKEN`, `ssh.password_env`) или `krot secrets set` / `krot alerts set`.
   - `inventory.yaml`, `secrets.age` и `~/.krot/age.key` — локальные файлы владельца (уже в `.gitignore`). Всегда напоминай пользователю сохранить резервную копию `~/.krot/age.key` и `secrets.age`.
5. **Проверь доступность и DNS до `deploy`.** Вход проверяется без VPN (`krot precheck`), все A-записи должны указывать на нужные IP без проксирования Cloudflare (`proxied=false`, TTL `60s`, проверка `krot dns`).
6. **Подтверди результат реальными проверками:** `krot status all`, `krot doctor all`, выдача/проверка клиента и скачивание/проверка бэкапа (`krot backup pull all`).

## 2. Если пользователь просит изменить код `krot`

### Архитектура
- `modules/*.yaml` — декларативные манифесты модулей (каталог, зависимости, порядок `place.cascade: [exit, entry]`, порты, файлы, `steps:`).
- `agent/<module>/` — bash/python скрипты (`preflight.sh`, `install.sh`, `verify.sh`, `rollback.sh`, `uninstall.sh`) и `files/`, встроенные в бинарник через `agent/embed.go`.
- `internal/modexec/` — подготовка параметров, генерация секретов в `secrets.age`, пины версий и SHA-256 бинарников.
- `internal/wizard/` — расчёт порядка установки (`Plan`) и валидация зависимостей.
- `cmd/krot/` — CLI.
- `app/` — настольное приложение Wails (Go + `app/frontend` Vite/JS + Playwright E2E).

### Обязательные правила кода
- **Никаких секретов и личных данных** (реальных доменов, IP, ключей, токенов, имён пользователей). Используй только RFC 5737 (`203.0.113.0/24`, `198.51.100.0/24`, `192.0.2.0/24`), `2001:db8::/32` и `example.org`.
- **P-47 (в `.sh` под `pipefail`):** никогда не пиши `cmd | grep -q` (вызывает ложные падения из-за `SIGPIPE` и ловится `agent/embed_test.go`). Всегда используй `grep -q ... <<<"$(cmd)"`.
- **Без `flush ruleset` в `nftables`:** каждый модуль чистит только свою таблицу.
- **Символы/формат:** только LF (никаких CRLF и управляющих символов в `agent/`).

### Обязательная проверка перед коммитом
```bash
go vet $(go list -e ./... | grep -v /app)
go test -count=1 $(go list -e ./... | grep -v /app)
(cd app/frontend && npm run build && npm test)
go vet -tags webkit2_41 ./app && go test -count=1 -tags webkit2_41 ./app
bash tools/redact-check.sh
```
`bash tools/redact-check.sh` обязан вывести `redact-check: чисто`.

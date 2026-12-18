#!/usr/bin/env bash
# Общие функции для scripts/*.sh. Подключать: source "$(dirname "$0")/lib.sh"
set -euo pipefail

# SCRIPT_DIR — где лежат сами скрипты (при откате это временная копия: в старой версии кода
# новых скриптов нет). SATVA_PROJECT_DIR задаёт каталог проекта для такой копии.
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="${SATVA_PROJECT_DIR:-$(cd "$SCRIPT_DIR/.." && pwd)}"
BACKUP_DIR="${BACKUP_DIR:-$PROJECT_DIR/backups}"
STATE_DIR="$PROJECT_DIR/.deploy"
IMAGE="satva_willnes_booking-web"
cd "$PROJECT_DIR"

info() { printf '\033[0;34m▶ %s\033[0m\n' "$*"; }
ok()   { printf '\033[0;32m✓ %s\033[0m\n' "$*"; }
warn() { printf '\033[1;33m! %s\033[0m\n' "$*"; }
die()  { printf '\033[0;31m✗ %s\033[0m\n' "$*" >&2; exit 1; }

compose() { docker compose "$@"; }

# Имя БД и пользователь берутся из окружения контейнера db (а не захардкожены).
db_exec() { compose exec -T db sh -c "$1"; }

service_running() {
    local running
    running=$(compose ps --status running --services 2>/dev/null || true)
    grep -qx "$1" <<<"$running"
}

require_db_up() {
    service_running db || die "Контейнер db не запущен"
}

# Проверка приложения изнутри контейнера web: /healthz (БД доступна, миграции применены).
# В версиях до появления /healthz (откат на них) — страница входа должна отвечать 200.
healthz() {
    compose exec -T web python - <<'PY'
import json, sys, urllib.error, urllib.request
def get(path):
    req = urllib.request.Request('http://127.0.0.1:8000' + path,
                                 headers={'Host': 'localhost', 'X-Forwarded-Proto': 'https'})
    return urllib.request.urlopen(req, timeout=10)
try:
    data = json.load(get('/healthz'))
    print(data)
    sys.exit(0 if data.get('status') == 'ok' else 1)
except urllib.error.HTTPError as error:
    # 404/400 — /healthz нет в этой (старой) версии; 503 и прочее — приложение неисправно.
    if error.code not in (400, 404):
        sys.exit(1)
sys.exit(0 if get('/accounts/login/').status == 200 else 1)
PY
}

wait_healthy() {
    local tries="${1:-30}"
    for _ in $(seq 1 "$tries"); do
        if healthz >/dev/null 2>&1; then return 0; fi
        sleep 2
    done
    return 1
}

# nginx определяет адрес upstream «web» при загрузке конфигурации. После пересоздания контейнера
# web его IP может измениться — без reload nginx продолжал бы ходить на старый адрес (502).
reload_nginx() {
    service_running nginx || { warn "nginx не запущен — пропускаю reload"; return 0; }
    compose exec -T nginx nginx -s reload
}

# Тот же /healthz, но через nginx (как идут запросы сотрудников). Доступен только с сервера.
healthz_via_nginx() {
    service_running nginx || return 0
    command -v curl >/dev/null || { warn "curl не найден — проверка через nginx пропущена"; return 0; }
    local base="https://127.0.0.1:${NGINX_HTTPS_PORT:-443}" code
    code=$(curl -sk --max-time 10 -o /dev/null -w '%{http_code}' "$base/healthz" || true)
    [ "$code" = 200 ] && return 0
    # 404/400 — старая версия без /healthz (откат): проверяем страницу входа. 503/502 — неисправно.
    case "$code" in
        400|404) curl -fsk --max-time 10 -H 'Host: localhost' "$base/accounts/login/" >/dev/null ;;
        *) return 1 ;;
    esac
}

wait_healthy_via_nginx() {
    local tries="${1:-10}"
    for _ in $(seq 1 "$tries"); do
        if healthz_via_nginx; then return 0; fi
        sleep 2
    done
    return 1
}

# Версия, которая реально развернута (записывается только после успешного деплоя/отката).
deployed_sha() { cat "$STATE_DIR/current" 2>/dev/null || true; }
mark_deployed() { mkdir -p "$STATE_DIR"; echo "$1" > "$STATE_DIR/current"; }

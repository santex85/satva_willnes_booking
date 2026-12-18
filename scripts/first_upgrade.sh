#!/usr/bin/env bash
# Однократный переход сервера на новые скрипты деплоя (дальше — scripts/deploy.sh / make deploy).
#   git fetch origin && git merge --ff-only origin/main && ./scripts/first_upgrade.sh <коммит, который работал>
# Пример: ./scripts/first_upgrade.sh 9cfdac7
#
# Что делает (останавливается на первой ошибке и возвращает прежнюю версию):
#   1. проверяет .env (DATABASE_PASSWORD, DJANGO_SECRET_KEY);
#   2. бэкап БД с полной проверкой;
#   3. сохраняет работающий образ web как satva_willnes_booking-web:<прежний коммит>;
#   4. собирает новый образ, применяет миграции (старый web продолжает работать), проверяет nginx -t;
#   5. docker compose up -d: пересоздаёт db, web и nginx (перерыв в несколько секунд, том с данными
#      не трогается), проверяет /healthz изнутри и через nginx;
#   6. записывает версию в .deploy/ — дальнейшие деплои через make deploy, откат через make rollback-quick.
source "$(dirname "$0")/lib.sh"
{
PREV_SHA="${1:-}"
[ -n "$PREV_SHA" ] || die "Укажите коммит, который сейчас работает: ./scripts/first_upgrade.sh <sha> (смотрите git reflog)"
PREV_SHA=$(git rev-parse --short "$PREV_SHA^{commit}") || die "Нет такого коммита"
NEW_SHA=$(git rev-parse --short HEAD)
[ "$PREV_SHA" != "$NEW_SHA" ] || die "Сначала обновите код: git fetch origin && git merge --ff-only origin/main"
git merge-base --is-ancestor "$PREV_SHA" HEAD || die "$PREV_SHA не предок текущей версии"
[ -z "$(git status --porcelain --untracked-files=no)" ] || die "Есть локальные изменения отслеживаемых файлов"
[ ! -f "$STATE_DIR/current" ] || die "Переход уже выполнен (.deploy/current есть) — используйте make deploy"

grep -q '^DATABASE_PASSWORD=.' .env || die "В .env нет DATABASE_PASSWORD"
grep -q '^DJANGO_SECRET_KEY=.' .env || die "В .env нет DJANGO_SECRET_KEY"
docker compose config --quiet || die "docker-compose.yml не проходит проверку"
require_db_up

mkdir -p "$STATE_DIR"
BACKUP_FILE=$("$PROJECT_DIR/scripts/backup.sh" "pre_upgrade_${NEW_SHA}" | tail -1)
ok "Бэкап: $BACKUP_FILE"

RUNNING_IMAGE=$(docker inspect --format '{{.Image}}' "$(compose ps -q web)" 2>/dev/null || true)
[ -n "$RUNNING_IMAGE" ] || die "Не найден работающий контейнер web"
docker tag "$RUNNING_IMAGE" "$IMAGE:$PREV_SHA"
ok "Работающий образ сохранён как $IMAGE:$PREV_SHA"

restore_previous() {
    set +e
    warn "Возврат на $PREV_SHA"
    git reset --quiet --hard "$PREV_SHA"
    docker tag "$IMAGE:$PREV_SHA" "$IMAGE:latest"
    compose up -d
    warn "Прежняя версия запущена (миграции, если применились, только добавили поля и таблицы). Бэкап: $BACKUP_FILE"
    exit 1
}

info "Сборка образа"
compose build --quiet web || restore_previous
docker tag "$IMAGE:latest" "$IMAGE:$NEW_SHA"

info "Миграции (старый web продолжает работать)"
compose run --rm --no-deps -e SKIP_COLLECTSTATIC=1 web python manage.py migrate --noinput || restore_previous
compose run --rm --no-deps -e SKIP_COLLECTSTATIC=1 web python manage.py migrate --check || restore_previous

info "Проверка конфигурации nginx"
compose run --rm --no-deps nginx nginx -t || restore_previous

info "Перезапуск контейнеров (несколько секунд)"
GIT_COMMIT_SHA="$NEW_SHA" compose up -d || restore_previous
if wait_healthy 45 && wait_healthy_via_nginx 15; then
    mark_deployed "$NEW_SHA"
    echo "$(date '+%Y-%m-%dT%H:%M:%S') prev=$PREV_SHA new=$NEW_SHA status=ok backup=$BACKUP_FILE upgrade=1" >> "$STATE_DIR/history"
    ok "Готово: работает $NEW_SHA. Дальше: make deploy; откат: make rollback-quick"
else
    restore_previous
fi
exit 0
}

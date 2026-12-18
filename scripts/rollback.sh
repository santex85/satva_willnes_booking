#!/usr/bin/env bash
# Откат на версию до последнего успешного деплоя (код + образ). БД не трогается, если не указан бэкап.
#   scripts/rollback.sh                 — на версию до последнего деплоя
#   scripts/rollback.sh --with-db FILE  — плюс восстановить БД из бэкапа (через restore.sh)
source "$(dirname "$0")/lib.sh"

# Тело в фигурных скобках: bash прочитает его целиком до запуска, поэтому git reset,
# меняющий этот же файл во время работы, не повлияет на выполнение.
{
[ -f "$STATE_DIR/history" ] || die "Нет истории деплоев ($STATE_DIR/history)"
# Только успешные деплои: неудачные и откаченные не считаются «последней версией».
LAST=$(grep ' status=ok' "$STATE_DIR/history" | tail -1 || true)
PREV_SHA=$(sed -n 's/.*prev=\([^ ]*\).*/\1/p' <<<"$LAST")
[ -n "$PREV_SHA" ] || die "Не удалось прочитать предыдущую версию из $STATE_DIR/history"
CURRENT=$(deployed_sha)
[ "$PREV_SHA" != "$CURRENT" ] || die "Уже работает версия $PREV_SHA — откатывать некуда (смотрите make rollback-info)"
git cat-file -e "$PREV_SHA^{commit}" 2>/dev/null || die "Не найден коммит $PREV_SHA"
docker image inspect "$IMAGE:$PREV_SHA" >/dev/null 2>&1 || die "Нет образа $IMAGE:$PREV_SHA"

WITH_DB=""
if [ "${1:-}" = "--with-db" ]; then
    WITH_DB="${2:-}"
    [ -f "$WITH_DB" ] || die "Укажите существующий файл бэкапа"
fi

warn "Откат с ${CURRENT:-?} на $PREV_SHA ($LAST)"
[ -n "$WITH_DB" ] && warn "БД будет восстановлена из $(basename "$WITH_DB")"
read -r -p "Введите ROLLBACK для продолжения: " answer
[ "$answer" = "ROLLBACK" ] || die "Отменено"

NGINX_CHANGED=0
git diff --quiet "$PREV_SHA" HEAD -- nginx/nginx.conf || NGINX_CHANGED=1

# Скрипты восстановления копируются заранее: в старой версии кода их может не быть.
TOOLS=$(mktemp -d)
cp "$SCRIPT_DIR/lib.sh" "$SCRIPT_DIR/backup.sh" "$SCRIPT_DIR/restore.sh" "$TOOLS/"
trap 'rm -rf "$TOOLS"' EXIT

# Сначала код и образ: старый код работает и на новой схеме (миграции только добавляют).
git reset --quiet --hard "$PREV_SHA"
docker tag "$IMAGE:$PREV_SHA" "$IMAGE:latest"
GIT_COMMIT_SHA="$PREV_SHA" compose up -d --no-deps web
if [ "$NGINX_CHANGED" = 1 ]; then
    compose up -d --no-deps --force-recreate nginx
else
    reload_nginx
fi
# С этого момента работает версия PREV_SHA — записываем сразу, даже если проверка ниже не пройдёт.
mark_deployed "$PREV_SHA"
echo "$(date '+%Y-%m-%dT%H:%M:%S') rollback_to=$PREV_SHA status=rollback" >> "$STATE_DIR/history"
if [ -n "$WITH_DB" ]; then
    # Затем БД: restore.sh останавливает и снова запускает уже старый контейнер web.
    SATVA_PROJECT_DIR="$PROJECT_DIR" bash "$TOOLS/restore.sh" "$WITH_DB" --yes
fi
wait_healthy 30 && wait_healthy_via_nginx 10 || die "Приложение не отвечает — docker compose logs web nginx"
ok "Работает версия $PREV_SHA"
exit 0
}

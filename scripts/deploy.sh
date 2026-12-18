#!/usr/bin/env bash
# Безопасный деплой.
#   scripts/deploy.sh [ref]        (по умолчанию origin/main)
# 1. Проверки: нет локальных правок отслеживаемых файлов, обновление только fast-forward.
# 2. Бэкап БД (pre_deploy_<коммит>).
# 3. Образ работающего web сохраняется как satva_willnes_booking-web:<версия> (для отката).
# 4. Сборка нового образа, миграции НОВЫМ образом до переключения (старый web продолжает работать).
# 5. Перезапуск web (и nginx, если менялся nginx.conf), проверка /healthz изнутри и через nginx.
#    Не прошла — автоматический откат кода и образа (БД не трогается: миграции только добавляют).
# Развёрнутая версия хранится в .deploy/current, история успешных деплоев — в .deploy/history,
# полный вывод — в .deploy/deploy.log. Обрыв SSH не прерывает деплой.
source "$(dirname "$0")/lib.sh"

# Тело в фигурных скобках: bash прочитает его целиком до запуска, поэтому git merge/reset,
# меняющий этот же файл во время работы, не повлияет на выполнение.
{
REF="${1:-origin/main}"
mkdir -p "$STATE_DIR"
trap '' HUP PIPE
if tee --output-error=warn </dev/null >/dev/null 2>&1; then TEE=(tee -a --output-error=warn); else TEE=(tee -a); fi
exec > >("${TEE[@]}" "$STATE_DIR/deploy.log") 2>&1
echo "=== $(date '+%Y-%m-%d %H:%M:%S') deploy $REF"

[ -z "$(git status --porcelain --untracked-files=no)" ] || die "Есть локальные изменения отслеживаемых файлов — деплой остановлен"
info "Получение изменений ($REF)"
git fetch --quiet origin
CUR_SHA=$(git rev-parse --short HEAD)
NEW_SHA=$(git rev-parse --short "$REF")
DEPLOYED=$(deployed_sha)
if [ "$CUR_SHA" = "$NEW_SHA" ] && [ "$DEPLOYED" = "$NEW_SHA" ]; then
    ok "Уже развернут $NEW_SHA"
    exit 0
fi
git merge-base --is-ancestor HEAD "$REF" || die "$REF не является продолжением текущей версии (нужен fast-forward)"
# Версия для отката — та, что реально работает (после прерванного деплоя HEAD может быть уже новым).
PREV_SHA="${DEPLOYED:-$CUR_SHA}"
[ "$PREV_SHA" != "$NEW_SHA" ] || PREV_SHA="$CUR_SHA"
git cat-file -e "$PREV_SHA^{commit}" 2>/dev/null || die "Не найден коммит работающей версии $PREV_SHA"

require_db_up
BACKUP_FILE=$("$PROJECT_DIR/scripts/backup.sh" "pre_deploy_${NEW_SHA}" | tail -1)
ok "Бэкап: $BACKUP_FILE"

# Образ, на котором реально работает web, — точка отката.
if ! docker image inspect "$IMAGE:$PREV_SHA" >/dev/null 2>&1; then
    RUNNING_IMAGE=$(docker inspect --format '{{.Image}}' "$(compose ps -q web)" 2>/dev/null || true)
    if [ -n "$RUNNING_IMAGE" ]; then
        docker tag "$RUNNING_IMAGE" "$IMAGE:$PREV_SHA"
    elif docker image inspect "$IMAGE:latest" >/dev/null 2>&1; then
        docker tag "$IMAGE:latest" "$IMAGE:$PREV_SHA"
    fi
fi
docker image inspect "$IMAGE:$PREV_SHA" >/dev/null 2>&1 \
    && ok "Образ для отката: $IMAGE:$PREV_SHA" || warn "Нет образа для отката $PREV_SHA — откат пересоберёт его"

NGINX_CHANGED=0
git diff --quiet "$PREV_SHA" "$NEW_SHA" -- nginx/nginx.conf || NGINX_CHANGED=1

rollback() {
    set +e
    warn "Откат на $PREV_SHA"
    git reset --quiet --hard "$PREV_SHA"
    if docker image inspect "$IMAGE:$PREV_SHA" >/dev/null 2>&1; then
        docker tag "$IMAGE:$PREV_SHA" "$IMAGE:latest"
    else
        compose build --quiet web
    fi
    GIT_COMMIT_SHA="$PREV_SHA" compose up -d --no-deps web
    if [ "$NGINX_CHANGED" = 1 ]; then
        compose up -d --no-deps --force-recreate nginx
    else
        reload_nginx
    fi
    if wait_healthy 30 && wait_healthy_via_nginx 10; then
        mark_deployed "$PREV_SHA"
        warn "Возвращена версия $PREV_SHA (БД не трогали; бэкап: $BACKUP_FILE)"
    else
        die "После отката приложение не отвечает — смотрите docker compose logs web nginx"
    fi
    exit 1
}

if [ "$CUR_SHA" != "$NEW_SHA" ]; then
    info "Обновление кода $CUR_SHA -> $NEW_SHA"
    git merge --quiet --ff-only "$REF" || rollback
fi

info "Сборка образа"
compose build --quiet web || rollback
docker tag "$IMAGE:latest" "$IMAGE:$NEW_SHA" || rollback

info "Миграции (новый образ, до переключения)"
compose run --rm --no-deps -e GIT_COMMIT_SHA="$NEW_SHA" -e SKIP_COLLECTSTATIC=1 web \
    python manage.py migrate --noinput || rollback

if [ "$NGINX_CHANGED" = 1 ] && service_running nginx; then
    info "Проверка новой конфигурации nginx"
    compose run --rm --no-deps nginx nginx -t || rollback
fi

info "Перезапуск web"
GIT_COMMIT_SHA="$NEW_SHA" compose up -d --no-deps web || rollback
if [ "$NGINX_CHANGED" = 1 ] && service_running nginx; then
    info "Перезапуск nginx (изменился nginx.conf)"
    compose up -d --no-deps --force-recreate nginx || rollback
else
    reload_nginx || rollback
fi

if wait_healthy 45 && wait_healthy_via_nginx 15; then
    mark_deployed "$NEW_SHA"
    echo "$(date '+%Y-%m-%dT%H:%M:%S') prev=$PREV_SHA new=$NEW_SHA status=ok backup=$BACKUP_FILE" >> "$STATE_DIR/history"
    ok "Развернуто $NEW_SHA"
    # Храним 5 последних версий образа; текущую и предыдущую не удаляем никогда.
    docker image ls "$IMAGE" --format '{{.Tag}}' | grep -vxE "latest|$PREV_SHA|$NEW_SHA" | tail -n +4 \
        | while read -r tag; do docker image rm "$IMAGE:$tag" >/dev/null 2>&1 || true; done
else
    rollback
fi
exit 0
}

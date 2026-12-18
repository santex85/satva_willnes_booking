#!/usr/bin/env bash
# Восстановление БД из бэкапа. ОПАСНО: заменяет текущие данные.
#   scripts/restore.sh backups/db_....dump [--yes]
# Порядок:
#   1. проверка файла и контрольной суммы;
#   2. остановка web (с этого момента никто не пишет в БД);
#   3. бэкап текущего состояния (pre_restore) — уже без новых записей;
#   4. дамп целиком превращается в SQL ДО изменения БД (битый дамп обнаружится здесь);
#   5. одной транзакцией: схема public очищается полностью (включая таблицы, которых нет в дампе)
#      и заполняется из дампа. Любая ошибка — откат транзакции, данные прежние;
#   6. миграции текущим кодом (если бэкап старее кода), запуск web, /healthz, reload nginx.
# Поддерживаются .dump (pg_dump -Fc) и старые .sql.gz (простой pg_dump).
source "$(dirname "$0")/lib.sh"

FILE="${1:-}"; CONFIRM="${2:-}"
[ -n "$FILE" ] && [ -f "$FILE" ] || die "Использование: scripts/restore.sh <файл бэкапа> [--yes]"
FILE="$(cd "$(dirname "$FILE")" && pwd)/$(basename "$FILE")"
case "$FILE" in *.dump|*.sql.gz) ;; *) die "Неизвестный формат: $FILE (ожидается .dump или .sql.gz)" ;; esac
if [ -f "$FILE.sha256" ]; then
    (cd "$(dirname "$FILE")" && sha256sum -c "$(basename "$FILE").sha256" >/dev/null) || die "Контрольная сумма не совпала"
fi
require_db_up

if [ "$CONFIRM" != "--yes" ]; then
    warn "Текущие данные будут заменены данными из $(basename "$FILE")."
    read -r -p "Введите RESTORE для продолжения: " answer
    [ "$answer" = "RESTORE" ] || die "Отменено"
fi

SQL_IN_DB=/tmp/satva_restore.sql
cleanup() {
    db_exec "rm -f $SQL_IN_DB" >/dev/null 2>&1 || true
    compose start web >/dev/null 2>&1 || true
}

info "Остановка web (чтобы никто не писал в БД во время восстановления)"
compose stop web
trap cleanup EXIT

info "Бэкап текущего состояния"
PRE=$(NO_ROTATE=1 BACKUP_COPY_CMD='' "$PROJECT_DIR/scripts/backup.sh" pre_restore | tail -1)
ok "Текущие данные сохранены: $PRE"

info "Подготовка SQL из бэкапа (БД пока не меняется)"
case "$FILE" in
    *.dump)
        db_exec "pg_restore --no-owner -f $SQL_IN_DB" < "$FILE" \
            || die "Бэкап не читается — восстановление не начато, данные прежние"
        ;;
    *.sql.gz)
        gzip -t "$FILE" || die "Архив повреждён — восстановление не начато, данные прежние"
        gunzip -c "$FILE" | db_exec "cat > $SQL_IN_DB" \
            || die "Не удалось подготовить SQL — восстановление не начато, данные прежние"
        ;;
esac

info "Восстановление одной транзакцией"
db_exec "psql -v ON_ERROR_STOP=1 --single-transaction -q -U \"\$POSTGRES_USER\" -d \"\$POSTGRES_DB\" \
    -c 'DROP SCHEMA public CASCADE; CREATE SCHEMA public;' -f $SQL_IN_DB" >/dev/null \
    || die "Восстановление не удалось: транзакция отменена, данные в БД прежние"
ok "Данные восстановлены"

info "Миграции текущим кодом (если бэкап старее кода)"
if ! compose run --rm --no-deps -e SKIP_COLLECTSTATIC=1 web python manage.py migrate --noinput; then
    # Новый код на старой схеме работал бы с ошибками — web остаётся остановленным.
    trap - EXIT
    db_exec "rm -f $SQL_IN_DB" >/dev/null 2>&1 || true
    die "Данные восстановлены, но миграции не применились — web ОСТАНОВЛЕН. Бэкап до восстановления: $PRE"
fi

trap - EXIT
db_exec "rm -f $SQL_IN_DB" >/dev/null 2>&1 || true
compose start web
wait_healthy 30 || die "Приложение не отвечает после восстановления — docker compose logs web. Бэкап до восстановления: $PRE"
reload_nginx
ok "Приложение работает. Бэкап до восстановления: $PRE"

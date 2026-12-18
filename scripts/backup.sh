#!/usr/bin/env bash
# Резервная копия БД в формате pg_dump -Fc с проверкой.
#   scripts/backup.sh [метка]      -> backups/db_YYYYmmdd_HHMMSS[_метка].dump (+ .sha256)
# Последняя строка вывода — путь к файлу.
# Переменные: KEEP_DAYS (по умолчанию 14) — удалить бэкапы старше; минимум 10 последних сохраняются.
#             NO_ROTATE=1 — не удалять старые (так вызывает restore.sh: файл для восстановления
#               мог быть скопирован с внешнего хранилища со старой датой).
#             BACKUP_COPY_CMD — команда копирования за пределы сервера, например
#               'rclone copy {} remote:satva-backups'  ({} заменяется путём к файлу).
source "$(dirname "$0")/lib.sh"

LABEL="${1:-}"
KEEP_DAYS="${KEEP_DAYS:-14}"
mkdir -p "$BACKUP_DIR"
chmod 700 "$BACKUP_DIR"
require_db_up

NAME="db_$(date +%Y%m%d_%H%M%S)${LABEL:+_$LABEL}.dump"
TMP="$BACKUP_DIR/.${NAME}.part"
trap 'rm -f "$TMP"' EXIT
info "pg_dump -> $NAME"
db_exec 'pg_dump -Fc -U "$POSTGRES_USER" "$POSTGRES_DB"' > "$TMP"
[ -s "$TMP" ] || die "Пустой дамп"

# Проверка: дамп читается целиком (все блоки данных распаковываются) и содержит брони.
# Список читается в переменную: при pipefail «pg_restore | grep -q» падал бы от SIGPIPE через раз.
db_exec 'pg_restore -f /dev/null' < "$TMP" || die "Дамп повреждён: pg_restore не смог прочитать его целиком"
LISTING=$(db_exec 'pg_restore --list' < "$TMP") || die "Дамп не читается pg_restore"
TABLES=$(grep -c "TABLE DATA" <<<"$LISTING" || true)
grep -q "TABLE DATA public booking_booking" <<<"$LISTING" || die "В дампе нет данных броней — бэкап не принят"

mv "$TMP" "$BACKUP_DIR/$NAME"
trap - EXIT
chmod 600 "$BACKUP_DIR/$NAME"
(cd "$BACKUP_DIR" && sha256sum "$NAME" > "$NAME.sha256")
ok "Бэкап: backups/$NAME ($(du -h "$BACKUP_DIR/$NAME" | cut -f1), таблиц с данными: $TABLES)"

if [ -n "${BACKUP_COPY_CMD:-}" ]; then
    info "Копия за пределы сервера"
    eval "${BACKUP_COPY_CMD//\{\}/$BACKUP_DIR/$NAME}" && ok "Скопировано" || warn "Внешняя копия не удалась — локальный бэкап сохранён"
fi

# Ротация: старше KEEP_DAYS дней, но 10 последних не трогаем никогда.
if [ "${NO_ROTATE:-0}" != "1" ]; then
    mapfile -t ALL < <(ls -1t "$BACKUP_DIR"/db_*.dump "$BACKUP_DIR"/db_*.sql.gz 2>/dev/null || true)
    for f in "${ALL[@]:10}"; do
        if [ -n "$(find "$f" -mtime +"$KEEP_DAYS" 2>/dev/null)" ]; then
            rm -f "$f" "$f.sha256" && echo "  удалён старый бэкап $(basename "$f")"
        fi
    done
fi
echo "$BACKUP_DIR/$NAME"

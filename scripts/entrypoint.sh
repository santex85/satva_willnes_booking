#!/bin/bash
set -e

DB_HOST="${DATABASE_HOST:-db}"
DB_PORT="${DATABASE_PORT:-5432}"
echo "Waiting for database ${DB_HOST}:${DB_PORT}..."
for _ in $(seq 1 120); do
  nc -z "$DB_HOST" "$DB_PORT" && break
  sleep 0.5
done

# Миграции НЕ выполняются при старте контейнера: их запускает scripts/deploy.sh отдельным шагом
# после бэкапа. RUN_MIGRATIONS=1 — для первого запуска на пустой БД.
if [ "${RUN_MIGRATIONS:-0}" = "1" ]; then
  echo "Running migrations..."
  python manage.py migrate --noinput
fi

# Без --clear: файлы прошлой версии (со старыми хешами) остаются, открытые страницы не ломаются.
if [ "${SKIP_COLLECTSTATIC:-0}" != "1" ]; then
  echo "Collecting static files..."
  python manage.py collectstatic --noinput >/dev/null
fi

mkdir -p logs
exec "$@"

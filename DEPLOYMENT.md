# Развертывание Satva Wellness Booking

Единая инструкция по развертыванию: Docker (рекомендуется), безопасный деплой, откат и сбор информации с сервера.

## Оглавление

1. [Быстрые команды и чек-лист](#быстрые-команды-и-чек-лист)
2. [Локальное тестирование Docker](#локальное-тестирование-docker)
3. [Подготовка сервера](#подготовка-сервера)
4. [Настройка проекта и переменных окружения](#настройка-проекта-и-переменных-окружения)
5. [Запуск контейнеров](#запуск-контейнеров)
6. [Домен и SSL](#домен-и-ssl)
7. [Безопасный деплой](#безопасный-деплой)
8. [Откат](#откат)
9. [Сбор информации с сервера](#сбор-информации-с-сервера)
10. [Мониторинг и бэкапы](#мониторинг-и-бэкапы)
11. [Troubleshooting](#troubleshooting)
12. [Миграция Guest Model](#миграция-guest-model)
13. [API](#api)
14. [Развертывание без Docker (альтернатива)](#развертывание-без-docker-альтернатива)

---

## Быстрые команды и чек-лист

### Команды (на сервере, в /opt/satva_willnes_booking)
```bash
make deploy          # безопасный деплой origin/main (бэкап → миграции → /healthz → авто-откат)
make rollback-quick  # откат на версию до последнего деплоя (БД не трогается)
make rollback-info   # история деплоев
make backup          # бэкап БД (pg_dump -Fc, проверка, ротация)
make restore FILE=backups/db_....dump   # восстановление (с подтверждением и бэкапом текущего состояния)
make health-check    # /healthz: БД доступна, миграции применены
docker compose exec web python manage.py data_audit   # read-only проверка данных
```
С локальной машины: `make deploy-remote SERVER=root@<ip>`.

### Чек-лист перед деплоем
- PR смержен в `main`, CI зелёный.
- Для PR с миграциями — миграции проверены на копии прод-дампа (см. TESTING.md).
- После деплоя: `make health-check`, открыть календарь, при необходимости `data_audit`.

## Локальное тестирование Docker

**Требования:** Docker и Docker Compose. Порты 80 и 5432 свободны (или изменены в `docker-compose.yml`).

```bash
cp .env.example .env
# Отредактируйте .env: DATABASE_HOST=db, DJANGO_ALLOWED_HOSTS=localhost,127.0.0.1

make build && make up
make createsuperuser
# Откройте http://localhost/
```

**.env для локального теста (минимум):** `DJANGO_SECRET_KEY`, `DEBUG=False`, `DATABASE_*` (host=db), `DJANGO_ALLOWED_HOSTS=localhost,127.0.0.1`, при необходимости пустые `EMAIL_*` и `SENTRY_DSN`.

**Полезные команды:** `docker compose ps`, `docker compose logs -f web`, `make shell`, `docker compose exec web python manage.py migrate`.

**Проблемы:** порт 80 занят — в `docker-compose.yml` у nginx задать `"8080:80"`; порт 5432 занят — у db задать `"5433:5432"`.

---

## Подготовка сервера

### Digital Ocean Droplet

- Образ: Ubuntu 22.04 LTS
- Размер: минимум 2GB RAM, 1 vCPU
- Аутентификация: SSH-ключ

### Установка Docker

```bash
apt update && apt upgrade -y
apt install -y apt-transport-https ca-certificates curl gnupg lsb-release
curl -fsSL https://download.docker.com/linux/ubuntu/gpg | gpg --dearmor -o /usr/share/keyrings/docker-archive-keyring.gpg
echo "deb [arch=$(dpkg --print-architecture) signed-by=/usr/share/keyrings/docker-archive-keyring.gpg] https://download.docker.com/linux/ubuntu $(lsb_release -cs) stable" | tee /etc/apt/sources.list.d/docker.list > /dev/null
apt update && apt install -y docker-ce docker-ce-cli containerd.io docker-compose-plugin
docker --version && docker compose version
```

### Клонирование проекта

```bash
cd /opt
git clone https://github.com/santex85/satva_willnes_booking.git
cd satva_willnes_booking
mkdir -p nginx/ssl logs
```

---

## Настройка проекта и переменных окружения

```bash
cp .env.example .env
nano .env
```

Основные переменные для production:

- `DJANGO_SECRET_KEY` — сгенерировать: `openssl rand -hex 32`
- `DEBUG=False`
- `DATABASE_NAME`, `DATABASE_USER`, `DATABASE_PASSWORD`, `DATABASE_HOST=db`, `DATABASE_PORT=5432`
- `DJANGO_ALLOWED_HOSTS=your-domain.com,www.your-domain.com,SERVER_IP`
- `EMAIL_*`, `DEFAULT_FROM_EMAIL`
- После настройки SSL: `SECURE_SSL_REDIRECT=True`, `SESSION_COOKIE_SECURE=True`, `CSRF_COOKIE_SECURE=True`
- По желанию: `SENTRY_DSN`

---

## Запуск контейнеров

```bash
docker compose build
docker compose up -d
docker compose ps
docker compose exec web python manage.py createsuperuser
# Справочники (кабинеты, услуги, группы) заводятся в интерфейсе; демо-данные (seed_demo) на проде запрещены.
# Read-only проверка данных: docker compose exec web python manage.py data_audit
```

Ожидаются контейнеры: `satva_wellness_db`, `satva_wellness_web`, `satva_wellness_nginx`.

---

## Домен и SSL

### DNS

A-запись домена и www на IP сервера.

### Let's Encrypt (Certbot на хосте)

Сертификаты получают на хосте; nginx в Docker монтирует `/etc/letsencrypt`. Перед первым получением остановите nginx (чтобы порт 80 был свободен):

```bash
cd /opt/satva_willnes_booking   # или ваш путь к проекту
docker compose stop nginx
certbot certonly --standalone -d your-domain.com -d www.your-domain.com
docker compose start nginx
```

В `nginx/nginx.conf` должны быть указаны пути к сертификатам (например `/etc/letsencrypt/live/your-domain.com/fullchain.pem` и `privkey.pem`).

### Автообновление сертификатов

При использовании Certbot в режиме `standalone` порт 80 должен быть свободен во время обновления. Cron (от root):

```bash
crontab -e
```

Добавить (путь к проекту заменить при необходимости):

```cron
0 3 * * * cd /opt/satva_willnes_booking && docker compose stop nginx && certbot renew --quiet --non-interactive && docker compose start nginx
```

---

## Безопасный деплой

`scripts/deploy.sh [ref]` (по умолчанию `origin/main`):
1. Проверяет, что нет локальных правок отслеживаемых файлов и обновление — fast-forward.
2. Делает бэкап БД `backups/db_<время>_pre_deploy_<коммит>.dump` (pg_dump -Fc, проверка `pg_restore --list`).
3. Сохраняет текущий образ как `satva_willnes_booking-web:<старый коммит>`.
4. Собирает новый образ и **до переключения** выполняет миграции новым образом (старый web продолжает работать).
5. Перезапускает `web` (и `nginx`, если менялся `nginx.conf`, иначе `nginx -s reload`, чтобы nginx
   узнал новый адрес контейнера) и ждёт `/healthz` изнутри web и через nginx. Если проверка не прошла —
   автоматически возвращает предыдущий код и образ (БД не трогается: миграции только добавляют).
   Обрыв SSH деплой не прерывает; вывод сохраняется в `.deploy/deploy.log`.

Миграции больше не запускаются при старте контейнера (кроме первого запуска на пустой БД:
`RUN_MIGRATIONS=1 docker compose up -d web`). Развёрнутая версия — `.deploy/current`, история успешных
деплоев — `.deploy/history`, хранятся последние образы (текущий и предыдущий — всегда).

### Первый переход на эти скрипты (один раз)

Старые `deploy_safe.sh`/`backup_db.sh` удалены, а `docker-compose.yml` изменился: порты БД и web
больше не публикуются наружу, добавлены ротация логов и проверка `/healthz`, миграции больше
не запускаются при старте контейнера. Поэтому первый раз — отдельный скрипт:

```bash
cd /opt/satva_willnes_booking
PREV=$(git rev-parse --short HEAD)                 # версия, которая работает сейчас
git fetch origin && git merge --ff-only origin/main
./scripts/first_upgrade.sh "$PREV"
```
Скрипт проверяет `.env`, делает бэкап, сохраняет работающий образ, собирает новый, применяет
миграции (старый web в это время работает), проверяет `nginx -t`, пересоздаёт контейнеры
(перерыв в несколько секунд, том с данными не трогается) и проверяет `/healthz` изнутри и через nginx.
При любой ошибке сам возвращает прежнюю версию. Дальше — `make deploy`.

`/healthz` доступен только с самого сервера (снаружи nginx отвечает 403).
`nginx/nginx.conf` подключён одним файлом: после его изменения нужен
`docker compose up -d --no-deps --force-recreate nginx` (`deploy.sh` делает это сам).

## Откат

```bash
make rollback-quick                                   # код + образ на предыдущую версию
./scripts/rollback.sh --with-db backups/db_....dump   # плюс восстановить БД из бэкапа
```
`scripts/restore.sh` останавливает web, делает бэкап текущего состояния (уже без новых записей),
проверяет, что бэкап читается целиком, и одной транзакцией полностью заменяет схему данными из бэкапа
(включая таблицы, появившиеся после него). При любой ошибке транзакция отменяется — данные прежние.
Затем применяет миграции текущим кодом (если бэкап старее) и запускает web.
Поддерживаются `.dump` и старые `.sql.gz`.

## Сбор информации с сервера

Перед деплоем можно сохранить конфигурацию сервера (только чтение, ничего не меняется):

```bash
./scripts/collect_server_info.sh ~/.ssh/id_ed25519 root@YOUR_SERVER_IP
```

В корне проекта появится `server_info_YYYYMMDD_HHMMSS.md` с переменными окружения (имена без значений), docker-compose, nginx, БД, SSL, commit, cron, firewall. Отчеты не коммитить — могут содержать чувствительные данные. Подробности: [scripts/SERVER_INFO_COLLECTION.md](scripts/SERVER_INFO_COLLECTION.md).

---

## Мониторинг и бэкапы

### Логи

```bash
docker compose logs -f
docker compose logs -f web
docker compose logs --tail=100 web
```

### Бэкапы БД

Ежедневный бэкап по cron (рекомендуется, в 02:30 — до обновления сертификата в 03:00):
```cron
30 2 * * * cd /opt/satva_willnes_booking && ./scripts/backup.sh daily >> /var/log/satva-backup.log 2>&1
```
- Формат `pg_dump -Fc`, файл и `.sha256`, права 600, каталог 700.
- Ротация: старше `KEEP_DAYS` (14) дней удаляются, 10 последних сохраняются всегда.
- Копия за пределы сервера: задайте `BACKUP_COPY_CMD`, например `rclone copy {} remote:satva-backups`
  (без внешней копии бэкап погибнет вместе с сервером).
- Раз в месяц проверяйте восстановление на копии (TESTING.md → «Проверка миграций на копии прода»).

### Рекомендации

- Мониторинг доступности (например Uptime Robot).
- Firewall: `ufw allow 22/tcp && ufw allow 80/tcp && ufw allow 443/tcp && ufw enable`.

---

## Troubleshooting

**Бэкап не создается:** проверить `docker compose ps db`, `df -h`, права на `backups/`.

**Ошибки миграций:** `docker compose logs web`, `docker compose exec web python manage.py showmigrations`; при необходимости откат.

**Контейнеры не запускаются:** `docker compose logs`, `docker compose config`; откат через скрипт при сбое деплоя.

**HTTP health check не проходит:** `docker compose ps nginx`, `docker compose logs nginx`, `docker compose exec nginx nginx -t`.

**502 Bad Gateway:** проверить, что web и nginx запущены, конфиг nginx корректен.

**БД:** `docker compose exec web python manage.py dbshell`, `docker compose exec db pg_isready -U postgres`.

**Статика:** `docker compose exec web python manage.py collectstatic --noinput` и перезапуск nginx.

**Полная пересборка:** `docker compose down -v`, затем `docker compose build --no-cache && docker compose up -d` (осторожно: `-v` удалит данные БД).

---

## Миграция Guest Model

При первом применении миграций после обновления кода выполняется миграция `0011_add_guest_model.py`: создается таблица гостей, данные переносятся из `guest_name`. Время выполнения зависит от количества бронирований. `scripts/deploy.sh` создаёт бэкап перед миграциями. Подробности и риски: [MIGRATION_RISK_ANALYSIS.md](MIGRATION_RISK_ANALYSIS.md).

---

## API

- **JWT:** `POST /api/v1/token/` с `username`, `password`; заголовок `Authorization: Bearer <access>`.
- **Refresh:** `POST /api/v1/token/refresh/` с `refresh`.
- **Расписание специалиста:** `GET /api/v1/my-schedule/` с Bearer-токеном.

---

## Развертывание без Docker (альтернатива)

Вариант без контейнеров: Ubuntu 22.04, Python 3.12+, PostgreSQL 14+, Nginx, Gunicorn.

Кратко: клонирование в `/var/www`, venv, `.env`, миграции, collectstatic, Gunicorn (unix socket), systemd-юнит для Gunicorn, Nginx как reverse proxy к сокету, статика и media через alias. SSL: `certbot --nginx -d domain`. Обновление: `git pull`, `pip install -r requirements.txt`, `migrate`, `collectstatic`, `systemctl restart satva-wellness nginx`.

Детали (PostgreSQL, Gunicorn, Nginx, бэкапы, производительность) при необходимости можно восстановить из истории репозитория; для нового развертывания рекомендуется Docker и разделы выше.

SHELL := /bin/bash
.SHELLFLAGS := -eu -o pipefail -c

.PHONY: help build up down restart logs logs-web logs-db logs-nginx shell shell-db migrate makemigrations createsuperuser collectstatic shell-django test status backup backup-safe restore restore-safe deploy deploy-full deploy-safe update rollback-quick rollback-info health-check clean rebuild stats deploy-remote dev-venv dev-up dev-down dev-migrate dev-seed dev-run dev-reset dev-audit lint test-cov test-e2e

help: ## Показать эту справку
	@echo "Доступные команды:"
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-20s\033[0m %s\n", $$1, $$2}'

build: ## Собрать Docker образы
	docker compose build

up: ## Запустить контейнеры в фоновом режиме
	docker compose up -d

down: ## Остановить и удалить контейнеры
	docker compose down

restart: ## Перезапустить контейнеры
	docker compose restart

logs: ## Показать логи всех контейнеров
	docker compose logs -f

logs-web: ## Показать логи веб-сервера
	docker compose logs -f web

logs-db: ## Показать логи базы данных
	docker compose logs -f db

logs-nginx: ## Показать логи Nginx
	docker compose logs -f nginx

shell: ## Войти в контейнер Django
	docker compose exec web bash

shell-db: ## Войти в контейнер PostgreSQL
	docker compose exec db psql -U postgres satva_wellness_booking

migrate: ## Применить миграции базы данных
	docker compose exec web python manage.py migrate

makemigrations: ## Создать новые миграции
	docker compose exec web python manage.py makemigrations

createsuperuser: ## Создать суперпользователя
	docker compose exec web python manage.py createsuperuser

collectstatic: ## Собрать статические файлы
	docker compose exec web python manage.py collectstatic --noinput

shell-django: ## Django shell
	docker compose exec web python manage.py shell

test: ## Запустить автотесты локально (pytest, отдельная test-БД на dev-Postgres)
	$(DEV_PY) -m pytest

status: ## Показать статус контейнеров
	docker compose ps

backup: ## Бэкап БД (pg_dump -Fc с проверкой, ротация; scripts/backup.sh)
	./scripts/backup.sh

backup-safe: backup ## То же, что backup (оставлено для совместимости)

restore: ## Восстановить БД из бэкапа: make restore FILE=backups/db_....dump (с подтверждением)
	@test -n "$(FILE)" || (echo "Usage: make restore FILE=backups/db_....dump"; exit 1)
	./scripts/restore.sh "$(FILE)"

restore-safe: restore ## То же, что restore

deploy: ## Безопасный деплой origin/main: бэкап, миграции до переключения, /healthz, авто-откат
	./scripts/deploy.sh

deploy-full: deploy ## То же, что deploy
deploy-safe: deploy ## То же, что deploy
update: deploy ## То же, что deploy

rollback-quick: ## Откат на версию до последнего деплоя (БД не трогается)
	./scripts/rollback.sh

rollback-info: ## История деплоев
	@tail -n 10 .deploy/history 2>/dev/null || echo "Деплоев через scripts/deploy.sh ещё не было"

health-check: ## Проверка приложения (/healthz: БД и миграции)
	@docker compose exec -T web python -c "import urllib.request;print(urllib.request.urlopen(urllib.request.Request('http://127.0.0.1:8000/healthz',headers={'Host':'localhost'}),timeout=10).read().decode())"

clean: ## Очистить неиспользуемые Docker ресурсы (volumes НЕ трогаются)
	docker system prune -f

rebuild: ## Пересобрать образ web и перезапустить (без миграций; для деплоя используйте make deploy)
	docker compose build web
	docker compose up -d --no-deps web

stats: ## Показать использование ресурсов контейнерами
	docker stats

deploy-remote: ## Деплой на сервере по SSH: make deploy-remote SERVER=root@host [SSH_KEY=~/.ssh/id_ed25519]
	@test -n "$(SERVER)" || (echo "Usage: make deploy-remote SERVER=root@host"; exit 1)
	ssh $(if $(SSH_KEY),-i $(SSH_KEY)) $(SERVER) 'cd /opt/satva_willnes_booking && ./scripts/deploy.sh'

# ---------------------------------------------------------------------------
# Локальная разработка и тесты (не трогают прод и локальную БД на 5432)
# ---------------------------------------------------------------------------
DEV_COMPOSE := docker compose -f docker-compose.dev.yml
DEV_VENV ?= .venv
DEV_PY := $(DEV_VENV)/bin/python
DEV_ENV := DJANGO_SETTINGS_MODULE=config.settings

dev-venv: ## Создать .venv и поставить зависимости для разработки
	python3.12 -m venv $(DEV_VENV)
	$(DEV_PY) -m pip install --upgrade pip
	$(DEV_PY) -m pip install -r requirements-dev.txt

dev-up: ## Поднять dev-Postgres (127.0.0.1:5460)
	$(DEV_COMPOSE) up -d --wait db

dev-down: ## Остановить dev-Postgres (данные сохраняются)
	$(DEV_COMPOSE) down

dev-migrate: ## Применить миграции к dev-БД
	$(DEV_ENV) $(DEV_PY) manage.py migrate

dev-seed: ## Наполнить dev-БД демо-данными (пароли — в .dev/demo_credentials.txt)
	$(DEV_ENV) $(DEV_PY) manage.py seed_demo

dev-run: ## Запустить dev-сервер на http://127.0.0.1:8000
	$(DEV_ENV) $(DEV_PY) manage.py runserver 127.0.0.1:8000

dev-reset: ## Пересоздать dev-БД с нуля (удаляет ТОЛЬКО dev-volume satva_dev_pg)
	$(DEV_COMPOSE) down -v
	$(DEV_COMPOSE) up -d --wait db
	$(DEV_ENV) $(DEV_PY) manage.py migrate
	$(DEV_ENV) $(DEV_PY) manage.py seed_demo

dev-audit: ## Read-only проверка целостности данных dev-БД (та же команда, что для прода)
	$(DEV_ENV) $(DEV_PY) manage.py data_audit

lint: ## Проверить код ruff
	$(DEV_PY) -m ruff check .

test-e2e: ## E2E-сценарии в браузере (Playwright, нужен: .venv/bin/python -m playwright install chromium)
	$(DEV_PY) -m pytest -m e2e booking/tests/e2e

test-cov: ## Автотесты с отчётом покрытия
	$(DEV_PY) -m pytest --cov=booking --cov-report=term-missing

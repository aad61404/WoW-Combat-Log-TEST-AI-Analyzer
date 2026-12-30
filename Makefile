.PHONY: setup dev api web test lint-api check e2e migrate

setup:
	bash scripts/setup.sh

dev:
	$(MAKE) -j2 api web

api: migrate
	.venv/bin/python -m uvicorn app.main:app --app-dir apps/api --host 127.0.0.1 --port 8000 --reload --reload-dir apps/api/app

migrate:
	.venv/bin/python apps/api/migrate.py upgrade

web:
	bash scripts/npm.sh run dev -- --hostname 127.0.0.1 --port 3000

test:
	.venv/bin/python -m pytest -c apps/api/pyproject.toml apps/api/tests -q

lint-api:
	.venv/bin/python -m ruff check apps/api/app apps/api/tests

check: test lint-api
	bash scripts/npm.sh run lint
	bash scripts/npm.sh run build

e2e:
	bash scripts/npm.sh run test:e2e

# Common tasks. `make test` runs everything CI runs.
PY ?= engine/.venv/bin/python

.PHONY: test test-engine test-server test-web dev docker

test: test-engine test-server test-web

test-engine:
	cd engine && ../$(PY) -m pytest -q

test-server:
	cd server && ../$(PY) manage.py test api

test-web:
	cd web && npm run build

dev:
	./dev.sh

docker:
	docker compose up --build

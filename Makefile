.DEFAULT_GOAL := help
.PHONY: help install format check test demo env up n8n down logs node live

# A global PYTHONPATH, such as the one a sourced ROS 2 setup sets, would put its packages and
# pytest plugins ahead of the virtual environment's.
unexport PYTHONPATH
# Without Asterisk the call tests are skipped, and with them the code that only they reach.
COVERAGE_FLOOR = $(if $(shell command -v asterisk),96,90)
STACK = docker compose --profile demo
OFFICEIT = docker compose exec -T app officeit
# One-off commands in n8n's image, on its data.
N8N = docker compose --profile n8n run --rm --no-deps -T

help:
	@echo "install   install dependencies from uv.lock"
	@echo "demo      play one working day of the invented company; needs no accounts and no Docker"
	@echo "check     format, lint, import rules, types, tests and coverage; real calls if Asterisk is installed"
	@echo "test      tests only"
	@echo "format    format and auto-fix lint findings"
	@echo "env       write .env with generated secrets"
	@echo "up        build and start the PBX, the integration and the stand-ins"
	@echo "n8n       build the NetHunt node, start n8n and load the workflows"
	@echo "logs      follow the logs"
	@echo "down      stop everything (data is kept)"
	@echo "node      lint, build and test the NetHunt node for n8n (needs Node 22.18 or later)"
	@echo "live      check the assumptions against the real NetHunt and Finmap (needs their keys)"

install:
	uv sync --locked

format:
	uv run ruff format .
	uv run ruff check --fix .

check:
	uv run ruff format --check .
	uv run ruff check .
	uv run lint-imports
	uv run mypy
	uv run coverage run -m pytest --ignore=tests/n8n
	uv run coverage report --fail-under=$(COVERAGE_FLOOR)

test:
	uv run pytest

demo:
	@uv run officeit demo

env:
	@test ! -e .env || { echo ".env exists; move it away to generate a new one"; exit 1; }
	@umask 077; sed -E "s/^(OFFICEIT_HOOK_TOKEN|OFFICEIT_PBX_PASSWORD|OFFICEIT_LEAD_TOKEN|N8N_ENCRYPTION_KEY)=$$/echo \1=\$$(openssl rand -hex 24)/e" .env.example > .env
	@echo "Wrote .env with new secrets."

up:
	docker compose build
	$(STACK) up --detach --wait
	$(OFFICEIT) crm refresh
	$(OFFICEIT) people apply

n8n: node
	$(N8N) --entrypoint sh n8n -c '\
		target=$$HOME/.n8n/nodes/node_modules/n8n-nodes-nethunt \
		&& mkdir -p "$$target" && rm -rf "$$target/dist" \
		&& cp -r /lab/nodes-nethunt/dist /lab/nodes-nethunt/package.json "$$target/"'
	$(N8N) n8n import:workflow --separate --input=/lab/workflows
	$(OFFICEIT) n8n-credentials | $(N8N) --entrypoint sh n8n -c '\
		cat > /tmp/credentials.json && n8n import:credentials --input=/tmp/credentials.json'
	for id in LeadFormToCrm001 MorningSummary01 NewDealsNotice01; do \
		$(N8N) n8n publish:workflow --id=$$id || exit 1; done
	docker compose --profile n8n up --detach --wait --force-recreate n8n
	docker compose --profile n8n exec -T n8n node /lab/wait.mjs
	@echo "n8n is at http://127.0.0.1:8833"

logs:
	$(STACK) --profile n8n logs --follow --tail=50

down:
	$(STACK) --profile n8n down

node:
	cd n8n/nodes-nethunt && npm ci && npm run check

live:
	uv run pytest -m live tests/contract

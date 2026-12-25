.DEFAULT_GOAL := help
.PHONY: help install format check test test-desk eval demo env up desk remote n8n down logs node \
	live-keys live live-bot live-form

# A global PYTHONPATH, such as the one a sourced ROS 2 setup sets, would put its packages and
# pytest plugins ahead of the virtual environment's.
unexport PYTHONPATH
# Without Asterisk the call tests are skipped, and with them the code that only they reach.
COVERAGE_FLOOR = $(if $(shell command -v asterisk),96,92)
# GLPI runs with the rest once `make desk` has switched the help desk on.
DESK = $(shell grep -qs '^OFFICEIT_GLPI_URL=http://127.0.0.1:8835$$' .env && echo --profile desk)
STACK = docker compose --profile demo $(DESK)
OFFICEIT = docker compose exec -T app officeit
# One-off commands in n8n's image, on its data.
N8N = docker compose --profile n8n run --rm --no-deps -T

help:
	@echo "install   install dependencies from uv.lock"
	@echo "demo      play one working day of the invented company; needs no accounts and no Docker"
	@echo "check     format, lint, import rules, types, tests and coverage; real calls if Asterisk is installed"
	@echo "test      tests only"
	@echo "format    format and auto-fix lint findings"
	@echo "env       write .env with generated secrets, or add what a new version needs"
	@echo "up        build and start the PBX, the integration and the stand-ins"
	@echo "desk      the same with a real GLPI for the help desk"
	@echo "remote    start the company's RustDesk server and show its public key"
	@echo "n8n       build the NetHunt node, start n8n and load the workflows"
	@echo "logs      follow the logs"
	@echo "down      stop everything (data is kept)"
	@echo "node      lint, build and test the NetHunt node for n8n (needs Node 22.18 or later)"
	@echo "test-desk check the assumptions about GLPI on the one that make desk started"
	@echo "eval      measure how often requests get the right topic, from words and from a model"
	@echo "live-keys ask for the keys to real accounts and keep them in .env.live"
	@echo "live      set up the real NetHunt and Finmap and check everything assumed about them"
	@echo "live-bot  one request for help through the real Telegram, with you on the phone"
	@echo "live-form three leads through the form in Make"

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
	@./env.sh

up:
	docker compose build
	$(STACK) up --detach --wait
ifneq ($(DESK),)
	$(OFFICEIT) desk bootstrap | $(STACK) exec -T glpi sh
	$(OFFICEIT) desk apply
endif
	$(OFFICEIT) crm refresh
	$(OFFICEIT) people apply

desk: env
	@sed -i 's|^OFFICEIT_GLPI_URL=$$|OFFICEIT_GLPI_URL=http://127.0.0.1:8835|' .env
	@$(MAKE) --no-print-directory up
	$(OFFICEIT) desk laptops
	@echo "GLPI is at http://127.0.0.1:8835"

remote:
	docker compose --profile remote up --detach --wait
	@echo "Its public key, for remote_help in company/workstations.yaml:"
	@docker compose --progress=quiet --profile remote cp rustdesk-id:/root/id_ed25519.pub - | tar --extract --to-stdout
	@echo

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
	$(STACK) --profile n8n --profile remote logs --follow --tail=50

down:
	$(STACK) --profile n8n --profile remote down

node:
	cd n8n/nodes-nethunt && npm ci && npm run check

eval:
	@uv run officeit desk eval

test-desk:
	@GLPI_TEST_URL="$$(sed -n 's/^OFFICEIT_GLPI_URL=//p' .env)" \
		GLPI_TEST_PASSWORD="$$(sed -n 's/^OFFICEIT_GLPI_PASSWORD=//p' .env)" \
		GLPI_TEST_AGENT_PASSWORD="$$(sed -n 's/^OFFICEIT_GLPI_AGENT_PASSWORD=//p' .env)" \
		uv run pytest tests/contract/test_glpi.py

live-keys:
	@uv run python -m tests.live.keys

live:
	uv run pytest -m live tests/contract --tb=short -W default -o log_cli=true -o log_cli_level=WARNING

live-bot:
	@uv run python -m tests.live.bot

live-form:
	@uv run python -m tests.live.form

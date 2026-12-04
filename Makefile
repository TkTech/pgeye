.PHONY: help dev down logs migrate makemigrations shell test lint install-hooks agent-build agent-release

COMPOSE ?= docker compose
# Use the host UID so generated files belong to the developer.
BACKEND = $(COMPOSE) exec -u $$(id -u):$$(id -g) backend
FRONTEND = $(COMPOSE) exec -u $$(id -u):$$(id -g) frontend

# A separate project keeps test teardown from deleting development volumes.
TEST_COMPOSE = $(COMPOSE) -p pgeye-test -f docker-compose.yml -f docker-compose.test.yml

help:
	@echo "Everything runs in containers via docker compose."
	@echo ""
	@echo "  make dev            Build + run the full stack (postgres+pgbouncer+backend+worker+vite)"
	@echo "  make demo           Start the dev stack and refresh the Storefront demo"
	@echo "  make screenshots    Capture the homepage images in light and dark themes"
	@echo "  make down           Stop the stack"
	@echo "  make logs           Follow logs from all services"
	@echo "  make migrate        Apply Django migrations"
	@echo "  make makemigrations Generate Django migrations from models"
	@echo "  make shell          Open the Django shell"
	@echo "  make test           Run the Python test suite (pytest)"
	@echo "  make lint           Run Ruff, Pyrefly, TypeScript and ESLint"
	@echo "  make install-hooks  Point git at .githooks/ so pre-commit lint runs locally"
	@echo ""
	@echo "Rust agent (host toolchain — a standalone binary, not in the stack):"
	@echo "  make agent-build    Build the agent (debug)"
	@echo "  make agent-release  Build the agent (release; ~5 MiB)"

dev:
	$(COMPOSE) up --build

down:
	$(COMPOSE) down

logs:
	$(COMPOSE) logs -f

migrate:
	$(COMPOSE) up -d --wait backend
	$(BACKEND) python manage.py migrate

makemigrations:
	$(COMPOSE) up -d --wait backend
	$(BACKEND) python manage.py makemigrations

shell:
	$(COMPOSE) up -d --wait backend
	$(BACKEND) python manage.py shell

lint:
	$(COMPOSE) up -d --wait backend frontend
	$(BACKEND) ruff check .
	$(BACKEND) ruff format --check .
	$(BACKEND) pyrefly check
	$(FRONTEND) pnpm exec tsc -b
	$(FRONTEND) pnpm lint

install-hooks:
	git config core.hooksPath .githooks
	@echo "Git hooks enabled. Bypass an individual commit with --no-verify."

test:
	$(TEST_COMPOSE) run --build --rm -u $$(id -u):$$(id -g) backend pytest; \
		status=$$?; \
		$(TEST_COMPOSE) down -v; \
		exit $$status

# Use the protoc version pinned in agent/install-protoc.sh. Cargo generates its own Rust bindings.
proto:
	protoc --proto_path=agent/proto --python_out=apps/ingest/proto --pyi_out=apps/ingest/proto agent/proto/pgeye.proto

agent-build:
	cd agent && cargo build

AGENT_TARGETS := x86_64-unknown-linux-musl aarch64-unknown-linux-musl

agent-release: $(addprefix agent-release-,$(AGENT_TARGETS))
	@echo ""
	@echo "Release binaries:"
	@ls -lh $(addsuffix /release/pgeye-agent,$(addprefix agent/target/,$(AGENT_TARGETS)))

agent-release-%:
	@command -v cross >/dev/null || { \
	  echo "cross is not installed; run: cargo install cross --git https://github.com/cross-rs/cross"; \
	  exit 1; \
	}
	cd agent && cross build --release --target $*

# Docker excludes the agent build tree and copies release binaries from dist/agents.
agent-stage: agent-release
	@mkdir -p dist/agents/linux-x86_64 dist/agents/linux-aarch64
	@cp agent/target/x86_64-unknown-linux-musl/release/pgeye-agent  dist/agents/linux-x86_64/pgeye-agent
	@cp agent/target/aarch64-unknown-linux-musl/release/pgeye-agent dist/agents/linux-aarch64/pgeye-agent
	@chmod +x dist/agents/linux-x86_64/pgeye-agent dist/agents/linux-aarch64/pgeye-agent
	@ls -lh dist/agents/linux-x86_64/pgeye-agent dist/agents/linux-aarch64/pgeye-agent

agent-stage-dev: agent-stage
	@mkdir -p config/static/agents/linux-x86_64 config/static/agents/linux-aarch64
	@cp dist/agents/linux-x86_64/pgeye-agent  config/static/agents/linux-x86_64/pgeye-agent
	@cp dist/agents/linux-aarch64/pgeye-agent config/static/agents/linux-aarch64/pgeye-agent
	@echo "Staged agent binaries into config/static/agents/ — download buttons will work in dev."

.PHONY: demo screenshots

demo: migrate
	$(COMPOSE) up -d --wait backend worker frontend
	$(COMPOSE) exec -T -u $$(id -u):$$(id -g) -e PGEYE_DEMO_PASSWORD backend python manage.py seed_demo --password-file .pgeye-demo/password

screenshots:
	./docker/screenshots.sh

.PHONY: dev test check

dev:            ## Start database, seed, API and worker
	docker compose up --build

test:           ## Run the tests with a temporary PostgreSQL
	docker compose --profile test up -d --wait db-test
	uv run pytest

check:          ## Lint, formatting and types
	uv run ruff check .
	uv run ruff format --check .
	uv run pyright

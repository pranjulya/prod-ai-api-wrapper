.PHONY: help install test demo lint format run docker-up docker-down clean

help:
	@echo "Available commands:"
	@echo "  make install     Create .venv and install the locked app + dev dependencies (uv sync)"
	@echo "  make test        Run full automated test suite"
	@echo "  make demo        Run the free demo against a fake OpenAI server (needs Redis, no API key)"
	@echo "  make lint        Run ruff linter and format check"
	@echo "  make format      Format code with ruff"
	@echo "  make run         Start local FastAPI development server"
	@echo "  make docker-up   Build and start containers via Docker Compose"
	@echo "  make docker-down Stop running containers"
	@echo "  make clean       Remove caches and build artifacts (keeps .venv)"

install:
	uv sync --all-extras --frozen

test:
	uv run --all-extras pytest -v

demo:
	uv run --all-extras python scripts/demo.py

lint:
	uv run --all-extras ruff check app tests scripts
	uv run --all-extras ruff format --check app tests scripts

format:
	uv run --all-extras ruff format app tests scripts

run:
	uv run --all-extras uvicorn app.main:app --env-file .env --reload --port 8000

docker-up:
	docker compose up --build

docker-down:
	docker compose down

clean:
	rm -rf .pytest_cache .ruff_cache dist build *.egg-info
	find . -type d -name "__pycache__" -exec rm -rf {} +

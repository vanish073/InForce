.PHONY: help setup check lint format typecheck test ingest ground-truth mongo-up mongo-down

help:            ## Show this help
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*## "} {printf "  %-12s %s\n", $$1, $$2}'

setup:           ## Install the backend toolchain and dependencies (needs uv)
	cd backend && uv sync --all-groups

check: lint typecheck test   ## Everything CI runs on the backend

lint:            ## Ruff lint and format check
	cd backend && uv run ruff check . && uv run ruff format --check .

format:          ## Apply ruff formatting and safe fixes
	cd backend && uv run ruff format . && uv run ruff check --fix .

typecheck:       ## mypy --strict
	cd backend && uv run mypy

test:            ## pytest
	cd backend && uv run pytest

ingest:          ## Fetch the corpus into ./data (API only, cached; ~15 min the first time)
	cd backend && uv run inforce ingest --data-dir ../data

ground-truth:    ## Verify the frozen eCFR ground truth offline
	cd backend && uv run inforce ground-truth verify --out ../eval/ground_truth

mongo-up:        ## Start MongoDB (single-node replica set) in Docker
	docker compose up -d --wait mongo

mongo-down:      ## Stop MongoDB
	docker compose down

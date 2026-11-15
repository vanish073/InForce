.PHONY: help setup check lint format typecheck test test-mongo ingest parse load report \
	ground-truth mongo-up mongo-down

MONGO_TEST_URI ?= mongodb://localhost:27017/?replicaSet=rs0&directConnection=true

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

test:            ## pytest (MongoDB tests skip unless INFORCE_TEST_MONGODB_URI is set)
	cd backend && uv run pytest

test-mongo:      ## pytest, including the MongoDB tests (needs `make mongo-up`)
	cd backend && INFORCE_TEST_MONGODB_URI="$(MONGO_TEST_URI)" uv run pytest

ingest:          ## Fetch the corpus into ./data (API only, cached; ~15 min the first time)
	cd backend && uv run inforce ingest --data-dir ../data

parse:           ## Parse every stored text and check that no text is lost
	cd backend && uv run inforce parse --data-dir ../data

load:            ## Parse the corpus and load it into MongoDB (idempotent; needs `make mongo-up`)
	cd backend && uv run inforce load --data-dir ../data

report:          ## Write the parse-quality report to eval/parse_quality/
	cd backend && uv run inforce report --data-dir ../data --out ../eval/parse_quality

ground-truth:    ## Verify the frozen eCFR ground truth offline
	cd backend && uv run inforce ground-truth verify --out ../eval/ground_truth

mongo-up:        ## Start MongoDB (single-node replica set) in Docker
	docker compose up -d --wait mongo

mongo-down:      ## Stop MongoDB
	docker compose down

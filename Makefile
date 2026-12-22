.PHONY: help setup check lint format typecheck test test-mongo ingest parse load report graph graph-load embed gold-check eval agent-record eval-agent verifier-set eval-verifier serve \
	ground-truth mongo-up mongo-down web-setup web-check web-dev web-e2e web-e2e-corpus image image-run

MONGO_TEST_URI ?= mongodb://localhost:27017/?replicaSet=rs0&directConnection=true

help:            ## Show this help
	@grep -E '^[a-z0-9-]+:.*## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*## "} {printf "  %-12s %s\n", $$1, $$2}'

setup:           ## Install the backend toolchain and dependencies (needs uv)
	cd backend && uv sync --all-groups

check: lint typecheck test web-check   ## Backend checks and the workbench's static checks and tests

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

graph:           ## Derive validity, check it against eCFR, write eval/validity/
	cd backend && uv run inforce graph --data-dir ../data --out ../eval/validity

graph-load:      ## The same, and write edges and derived versions to MongoDB (needs `make mongo-up`)
	cd backend && uv run inforce graph --data-dir ../data --out ../eval/validity --load

embed:           ## Embed the derived clauses into MongoDB (a cache; after `make graph-load`)
	cd backend && uv run inforce embed

gold-check:      ## Check every gold task's labels against eCFR's point-in-time text
	cd backend && uv run inforce eval check-gold --data-dir ../data --gold ../eval/gold

eval:            ## Run B0, B1, B2, R and the agent (A, replayed) on the gold set; write the report, baselines and README scoreboard
	cd backend && uv run inforce eval run --data-dir ../data --gold ../eval/gold \
		--systems B0,B1,B2,R,A --verify --interleave --cassette-dir ../eval/cassettes \
		--cassettes replay --llm-provider groq \
		--reports ../eval/reports --baselines ../eval/baselines --readme ../README.md

# The agent's provider (llm/providers.toml): replay needs no key; others read theirs from the
# environment or from .env (only that one variable). CASSETTES: replay, record or passthrough.
PROVIDER ?= replay
CASSETTES ?= replay

agent-record:    ## Record the agent's fixture runs and canaries (PROVIDER=groq; key in .env) for CI
	cd backend && INFORCE_LLM_RECORD=1 INFORCE_LLM_PROVIDER=$(PROVIDER) uv run pytest tests/agent/test_recorded.py tests/agent/test_canaries.py

eval-agent:      ## Run the agent (A) on the gold as-of questions (PROVIDER, CASSETTES, TASKS=id,id)
	cd backend && uv run inforce eval run --data-dir ../data --gold ../eval/gold --systems A \
		--types as_of_question --reports ../eval/reports --cassette-dir ../eval/cassettes \
		--cassettes $(CASSETTES) --llm-provider $(PROVIDER) $(if $(TASKS),--tasks $(TASKS))

verifier-set:    ## Build the verifier's evaluation set from the gold facts (eval/verifier/pairs.jsonl)
	cd backend && uv run inforce eval verifier-set --data-dir ../data --gold ../eval/gold \
		--out ../eval/verifier/pairs.jsonl

eval-verifier:   ## Measure the verifier on its set (PROVIDER, CASSETTES; replay by default)
	cd backend && uv run inforce eval verifier --pairs ../eval/verifier/pairs.jsonl \
		--reports ../eval/reports --cassette-dir ../eval/cassettes --cassettes $(CASSETTES) \
		--llm-provider $(PROVIDER)

serve:           ## Run the read API on :8000 over MongoDB (needs `make mongo-up` and `make load`)
	cd backend && uv run inforce serve --port 8000

web-setup:       ## Install the workbench's dependencies (locked)
	cd web && npm ci

web-check:       ## Workbench: TypeScript, ESLint, Vitest
	cd web && npm run typecheck && npm run lint && npm test

web-dev:         ## Workbench dev server on :5173 (proxies /api to `make serve`)
	cd web && npm run dev

web-e2e:         ## Workbench: build, Storybook, Playwright (mocked API, scroll budget, axe)
	cd web && npm run build && npm run build-storybook && npx playwright test --project=mocked --project=storybook

web-e2e-corpus:  ## Workbench against the real API: every section version renders (needs `make serve`)
	cd web && npm run build && E2E_REAL_API=1 npx playwright test --project=corpus

ground-truth:    ## Verify the frozen eCFR ground truth offline
	cd backend && uv run inforce ground-truth verify --out ../eval/ground_truth

image:           ## Build the deployable image (API + workbench in one container)
	docker build -t inforce .

image-run:       ## Run that image on :8080 against the local MongoDB, as Render would (PORT=10000, 512 MB)
	docker compose --profile app up --build app

mongo-up:        ## Start MongoDB (single-node replica set) in Docker
	docker compose up -d --wait mongo

mongo-down:      ## Stop MongoDB
	docker compose down

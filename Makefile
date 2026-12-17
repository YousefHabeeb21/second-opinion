# Second Opinion: one entry point for everything. `make help` lists the targets.
# Terraform and the AWS CLI run in containers, so Docker is the only thing you need installed.

ENV ?= dev
ENV_FILE := .env.$(ENV)
# Hybrid adds docker-compose.hybrid.yml: no Floci/Trino, and each container can use your AWS login.
COMPOSE_FILES := $(if $(filter hybrid,$(ENV)),-f docker-compose.yml -f docker-compose.hybrid.yml)
COMPOSE := docker compose --progress quiet --env-file $(ENV_FILE) $(COMPOSE_FILES)
TF_LOCAL := infra/terraform/envs/local
# Commit of the code that builds and publishes models, for model_version (docs/design.md C5). "-dirty" if any of it has
# an uncommitted or untracked change (git describe --dirty misses untracked files, e.g. a brand-new model).
# P7: covers everything baked into the Airflow image (the SQL, the DAGs and the processor code it runs), not just the SQL.
BAKED_CODE := transform/dbt orchestration/airflow services/processor
GIT_SHA := $(shell git rev-parse --short=7 HEAD 2>/dev/null || echo nogit)$(if $(shell git status --porcelain -- $(BAKED_CODE) 2>/dev/null),-dirty,)

.DEFAULT_GOAL := help
.PHONY: help up down clean ps logs env-check local-guard wait-floci tf-local tf awsl bootstrap check fmt validate lint \
        test-go ingest-build synth replay ingest ingest-stop stream-stats redrive \
        test-py processor processor-stop lake-stats gtfs model-publish dbt dbt-build dbt-tmp-clean hooks \
        airflow airflow-stop test-airflow stats-publish maintain \
        demo web web-stop test-web config-check test-config env-hybrid aws-guard aws-data-plan aws-data-apply aws-destroy

help: ## Show this list
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN{FS=":.*?## "}{printf "  \033[36m%-12s\033[0m %s\n",$$1,$$2}'

env-check:
	@test -f $(ENV_FILE) || { echo "Missing $(ENV_FILE). ENV=dev, or ENV=hybrid after make env-hybrid (docs/going-live.md)."; exit 1; }

# dev: start the local stand-ins for AWS and build the resources in them. hybrid: the resources already exist in
# AWS (make aws-data-apply), so there's nothing to start: just prove the config and every connection.
up: env-check ## Start the stack, create AWS resources in Floci, create lake namespaces (hybrid: config-check)
ifeq ($(ENV),hybrid)
	@$(MAKE) --no-print-directory config-check ENV=hybrid
	@echo "✅ hybrid is ready: make ingest / processor / airflow / web ENV=hybrid"
else
	$(COMPOSE) up -d --wait floci iceberg-rest trino
	@$(MAKE) --no-print-directory wait-floci tf-local bootstrap ENV=$(ENV)
	@echo "✅ up (ENV=$(ENV)). Try: make check"
endif

down: env-check ## Stop the stack (data is kept)
	$(COMPOSE) --profile app down

clean: env-check local-guard ## Stop and DELETE all local data (Floci, catalog, Terraform state). dev only
	$(COMPOSE) --profile app down -v
	@# Removed inside the container: on Linux the files it wrote are owned by root.
	$(COMPOSE) run --rm -T --entrypoint sh terraform -c 'rm -rf $(TF_LOCAL)/.terraform $(TF_LOCAL)/terraform.tfstate*'

ps: env-check ## Show containers
	$(COMPOSE) ps

logs: env-check ## Follow logs (S=service to pick one)
	$(COMPOSE) logs -f $(S)

wait-floci: env-check
	@echo "Waiting for Floci..."
	@for i in $$(seq 1 60); do \
	  $(COMPOSE) run --rm -T awscli kinesis list-streams >/dev/null 2>&1 && { echo "Floci is ready"; exit 0; }; \
	  sleep 2; \
	done; echo "Floci did not answer in 120 s"; $(COMPOSE) logs --tail 50 floci; exit 1

# Two locks before Terraform runs: ENV must be dev, and the env file must point AWS_ENDPOINT_URL somewhere
# (an empty value would mean real AWS).
local-guard:
	@test "$(ENV)" = "dev" || { echo "Terraform targets here are dev-only (ENV=$(ENV))."; exit 1; }
	@grep -Eq '^AWS_ENDPOINT_URL=.+' $(ENV_FILE) || { echo "AWS_ENDPOINT_URL is empty in $(ENV_FILE): refusing, that would be real AWS."; exit 1; }

# Safety: this target only ever builds the Floci stand-ins. Real AWS goes through
# envs/hybrid in P7, and only with the owner's explicit OK.
tf-local: env-check local-guard ## Create the stream, buckets and DynamoDB tables in Floci
	$(COMPOSE) run --rm -T terraform -chdir=$(TF_LOCAL) init -input=false -upgrade=false
	$(COMPOSE) run --rm -T terraform -chdir=$(TF_LOCAL) apply -input=false -auto-approve

tf: env-check local-guard ## Any terraform command on envs/local, e.g. make tf ARGS="plan"
	$(COMPOSE) run --rm terraform -chdir=$(TF_LOCAL) $(ARGS)

awsl: env-check ## Any AWS CLI command against this env, e.g. make awsl ARGS="s3 ls"
	$(COMPOSE) run --rm awscli $(ARGS)

# Names from the env file (ICEBERG_NAMESPACE, REF_NAMESPACE): the namespaces our own writers fill. dbt makes its own.
bootstrap: env-check ## Create the Iceberg namespaces our writers use (raw, ref) through Trino
	@test -n "$(NS)" -a -n "$(REF_NS)" -a -n "$(TRINO_CATALOG)" || { echo "ICEBERG_NAMESPACE, REF_NAMESPACE or TRINO_CATALOG missing in $(ENV_FILE)"; exit 1; }
	$(COMPOSE) exec -T trino trino --execute "CREATE SCHEMA IF NOT EXISTS $(TRINO_CATALOG).$(NS); CREATE SCHEMA IF NOT EXISTS $(TRINO_CATALOG).$(REF_NS); SHOW SCHEMAS FROM $(TRINO_CATALOG)" 2>&1 | grep -v -e jline -e 'dumb terminal'

check: env-check ## Show that the stream, buckets, tables and namespaces exist
	@echo "── Kinesis streams";       $(COMPOSE) run --rm -T awscli kinesis list-streams --query 'StreamNames' --output text
	@echo "── S3 buckets";            $(COMPOSE) run --rm -T awscli s3 ls
	@echo "── DynamoDB tables";       $(COMPOSE) run --rm -T awscli dynamodb list-tables --query 'TableNames' --output text
	@echo "── Iceberg namespaces";    $(COMPOSE) exec -T trino trino --execute 'SHOW SCHEMAS FROM iceberg' --output-format TSV

fmt: ## Format Terraform
	$(COMPOSE) run --rm -T terraform fmt -recursive infra/terraform

lint: ## tflint on the Terraform code (what CI runs)
	docker run --rm -v "$(CURDIR)":/work -w /work ghcr.io/terraform-linters/tflint:v0.59.1 --recursive

validate: env-check ## terraform fmt -check + validate (what CI runs)
	$(COMPOSE) run --rm -T terraform fmt -check -recursive infra/terraform
	$(COMPOSE) run --rm -T terraform -chdir=$(TF_LOCAL) init -backend=false -input=false
	$(COMPOSE) run --rm -T terraform -chdir=$(TF_LOCAL) validate

# ── P1: Go ingest ────────────────────────────────────────────────────────
GO_IMAGE := golang:1.27.5
SYNTH_ARGS ?= -duration 2h
# Go runs in a container, so nothing needs installing; the module cache lives in a Docker volume.
GO_RUN := docker run --rm -v "$(CURDIR)":/repo -v so-gomod:/go/pkg/mod -w /repo/services/ingest $(GO_IMAGE)

test-go: ## Go: gofmt check, vet, tests with the race detector
	$(GO_RUN) sh -c 'test -z "$$(gofmt -l .)" || { gofmt -l .; echo "run gofmt"; exit 1; }; go vet ./... && go test -race ./...'

ingest-build: env-check
	$(COMPOSE) build ingest

synth: env-check ingest-build ## Generate a synthetic CTA recording into REPLAY_PATH (SYNTH_ARGS="-duration 30m")
	$(COMPOSE) run --rm -T --no-deps --user "$$(id -u):$$(id -g)" --entrypoint synth ingest $(SYNTH_ARGS)

replay: env-check ingest-build ## Replay recordings into Kinesis, then exit (REPLAY_SPEED=60 to go faster)
	$(COMPOSE) run --rm -T -e DATA_SOURCE=replay $(if $(REPLAY_SPEED),-e REPLAY_SPEED=$(REPLAY_SPEED)) ingest

# The service restarts by itself (for the weeks-long real-data run), so it must be live: a replay would
# finish, restart and replay again forever. DATA_SOURCE is resolved the way Compose will (env files merged).
ingest: env-check ingest-build ## Run live ingest in the background (needs DATA_SOURCE=live + CTA_API_KEY in .env.dev.local)
	@src=$$($(COMPOSE) --profile app config --format json | jq -r '.services.ingest.environment.DATA_SOURCE'); \
	  test "$$src" = "live" || { echo "make ingest is for live polling, but DATA_SOURCE=$$src. Use make replay, or set DATA_SOURCE=live in $(ENV_FILE).local"; exit 1; }
	$(COMPOSE) up -d ingest
	@echo "Logs: make logs S=ingest · Health: curl localhost:8081/healthz"

ingest-stop: env-check ## Stop the background ingest
	$(COMPOSE) stop ingest

redrive: env-check ingest-build ## Re-send dead-lettered records to Kinesis (e.g. after Floci restarted: make up, then this)
	$(COMPOSE) run --rm -T ingest -redrive

stream-stats: env-check ## Count events in the Kinesis stream (last 24 h) by type
	$(COMPOSE) run --rm -T --entrypoint bash awscli /work/scripts/stream_stats.sh

# ── P2: Python processor ─────────────────────────────────────────────────
test-py: ## Python: ruff, ruff format --check, mypy (strict), pytest (in Docker)
	docker build -q --target test -t second-opinion/processor:test services/processor >/dev/null
	docker run --rm second-opinion/processor:test

processor: env-check ## Run the processor in the background (reads Kinesis, writes the lake)
	$(COMPOSE) up -d --build --no-deps processor   # --no-deps: never restart the stack under a live run
	@echo "Logs: make logs S=processor · Health: curl localhost:8082/healthz · Data: make lake-stats"

processor-stop: env-check ## Stop the processor (it flushes first)
	$(COMPOSE) stop processor

# One-shot run in the processor's image (the loader is Python, and shares its lake code). Building the
# image doesn't touch the running processor: it keeps its old image until `make processor` recreates it.
gtfs: env-check ## Load CTA's GTFS rail timetable into ref.gtfs_* (skips a feed already loaded; GTFS_ARGS=--force)
	$(COMPOSE) build -q processor
	$(COMPOSE) run --rm -T processor python -m processor.gtfs $(GTFS_ARGS)

# P4: write the live model (model.segment_times + station order) as JSON for the processor (docs/design.md C5).
# --no-deps: never start or recreate the stack around it (the real-data run is live). P5's publish DAG runs the same.
model-publish: env-check ## Publish today's model to s3://SERVING_BUCKET/model/ (PUBLISH_ARGS=--dry-run to only check)
	$(COMPOSE) build -q processor
	$(COMPOSE) run --rm -T --no-deps processor python -m processor.publish_model $(PUBLISH_ARGS)

# ── P5: Airflow (the nightly jobs) ───────────────────────────────────────
# --no-deps: never start or recreate the stack around it (the real-data run is live).
airflow: env-check ## Run Airflow in the background (UI: http://localhost:8085)
	DBT_GIT_SHA=$(GIT_SHA) $(COMPOSE) up -d --build --no-deps airflow
	@echo "UI: http://localhost:8085 · Logs: make logs S=airflow"

airflow-stop: env-check ## Stop Airflow
	$(COMPOSE) stop airflow

test-airflow: ## Airflow: ruff, ruff format --check, DAG tests (in Docker)
	docker build -q --target test --build-context dbt=transform/dbt --build-context processor=services/processor \
	  -t second-opinion/airflow:test orchestration/airflow >/dev/null
	docker run --rm second-opinion/airflow:test

# P5: write the dashboard's stats/*.json from dbt's stats_* tables. The publish DAG runs the same each night.
stats-publish: env-check ## Publish stats/scoreboard.json + stats/stations.json (STATS_ARGS=--dry-run | --allow-dirty)
	$(COMPOSE) build -q processor
	$(COMPOSE) run --rm -T --no-deps processor python -m processor.publish_stats $(STATS_ARGS)

# P5: compact the lake's tables and expire old snapshots. The iceberg_maintenance DAG runs the same each morning.
maintain: env-check ## Compact Iceberg tables + expire snapshots (MAINT_ARGS="--dry-run" or "--only raw.train_positions")
	$(COMPOSE) build -q processor
	$(COMPOSE) run --rm -T --no-deps processor python -m processor.maintain $(MAINT_ARGS)

# ── P3: dbt (SQL models + tests) ─────────────────────────────────────────
# Runs in a one-shot container against Trino. It only reads raw.* and ref.*, and writes its own schemas.
dbt: env-check ## Run any dbt command, e.g. make dbt ARGS="build" or ARGS="source freshness"
	$(COMPOSE) build -q dbt
	$(COMPOSE) run --rm -T --no-deps -e DBT_GIT_SHA=$(GIT_SHA) dbt $(ARGS)

dbt-build: env-check ## Build and test every dbt model (dbt build)
	@$(MAKE) --no-print-directory dbt ARGS="build"

dbt-tmp-clean: env-check local-guard ## Drop *__dbt_tmp tables a failed dbt unit test left behind (they block the next run)
	@test -n "$(TRINO_CATALOG)" -a -n "$(NS)" -a -n "$(REF_NS)" || { echo "TRINO_CATALOG, ICEBERG_NAMESPACE or REF_NAMESPACE missing in $(ENV_FILE)"; exit 1; }
	@# Never touches the data namespaces (raw, ref); '\' escapes LIKE's "_" wildcard.
	@for t in $$($(COMPOSE) exec -T trino trino --output-format TSV --execute \
	  "SELECT table_schema || '.' || table_name FROM $(TRINO_CATALOG).information_schema.tables WHERE table_name LIKE '%\_\_dbt\_tmp' ESCAPE '\' AND table_schema NOT IN ('$(NS)', '$(REF_NS)', 'information_schema')" 2>/dev/null); do \
	  echo "drop $$t"; $(COMPOSE) exec -T trino trino --execute "DROP TABLE $(TRINO_CATALOG).$$t" 2>&1 | grep -v -e jline -e 'dumb terminal'; done

# The namespace comes from the env file, like everything else (docs/design.md B3).
NS = $(shell sed -n 's/^ICEBERG_NAMESPACE=\([A-Za-z0-9_]*\).*/\1/p' $(ENV_FILE))
TRINO_CATALOG = $(shell sed -n 's/^TRINO_CATALOG=\([A-Za-z0-9_]*\).*/\1/p' $(ENV_FILE))
REF_NS = $(shell sed -n 's/^REF_NAMESPACE=\([A-Za-z0-9_]*\).*/\1/p' $(ENV_FILE))

# ── P8: the whole thing in one command ──
demo: env-check local-guard ## Start to finish on synthetic data: replay 2 days, build a model, score, open the dashboard
	scripts/demo.sh

# ── P6: TypeScript dashboard ─────────────────────────────────────────────
web: env-check ## Run the dashboard in the background (http://localhost:3000)
	$(COMPOSE) up -d --build --no-deps web   # --no-deps: never restart the stack under a live run
	@echo "Dashboard: http://localhost:3000 · Logs: make logs S=web"

web-stop: env-check ## Stop the dashboard
	$(COMPOSE) stop web

test-web: env-check ## Dashboard: tsc, eslint, vitest, production build (in Docker)
	docker build -q --target test -t second-opinion/web:test services/web >/dev/null
	docker run --rm --env-file $(ENV_FILE) second-opinion/web:test

lake-stats: env-check ## Row counts in the raw Iceberg tables, via Trino
	@test -n "$(NS)" -a -n "$(TRINO_CATALOG)" || { echo "ICEBERG_NAMESPACE or TRINO_CATALOG missing in $(ENV_FILE)"; exit 1; }
	@$(COMPOSE) exec -T trino trino --output-format ALIGNED --execute "\
	  SELECT 'train_positions' AS tbl, count(*) AS rows, count(DISTINCT event_id) AS distinct_ids FROM $(TRINO_CATALOG).$(NS).train_positions \
	  UNION ALL SELECT 'cta_predictions', count(*), count(DISTINCT event_id) FROM $(TRINO_CATALOG).$(NS).cta_predictions \
	  UNION ALL SELECT 'station_passages', count(*), count(DISTINCT event_id) FROM $(TRINO_CATALOG).$(NS).station_passages" 2>/dev/null

# ── P7: config check + hybrid (real AWS) ─────────────────────────────────
PY_RUN := docker run --rm -v "$(CURDIR)":/work -w /work python:3.13-slim

config-check: env-check ## Check every setting of ENV (secrets masked), then test every connection (read-only)
	$(PY_RUN) python scripts/gen_env.py check --env $(ENV)
	@$(COMPOSE) run --rm -T --no-deps --entrypoint bash awscli /work/scripts/config_check.sh; rc=$$?; \
	  $(PY_RUN) python scripts/gen_env.py policy --env $(ENV) data/serving-policy.json || rc=1; \
	  test $$rc = 0 && echo "[config] all connections OK" || { echo "[config] something failed (see ✗ above)"; exit 1; }

test-config: ## Tests for scripts/gen_env.py
	$(PY_RUN) python -m unittest scripts/test_gen_env.py

# Real AWS (docs/going-live.md). Terraform runs in a container with your AWS login and NO AWS_ENDPOINT_URL, so it
# reaches the real account. Every step that creates or deletes makes you type the account id first.
AWS_PROFILE ?= cta
TF_HYBRID_DIR := infra/terraform/envs/hybrid
TF_HYBRID := docker run --rm -v "$(CURDIR)":/work -w /work/$(TF_HYBRID_DIR) -v "$(HOME)/.aws":/root/.aws \
	-e AWS_PROFILE=$(AWS_PROFILE) -e TF_IN_AUTOMATION=1 hashicorp/terraform:1.12.2
AWS_CLI := docker run --rm -v "$(HOME)/.aws":/root/.aws -e AWS_PROFILE=$(AWS_PROFILE) amazon/aws-cli:2.22.0
TF_HYBRID_VARS := -var-file=terraform.tfvars -var-file=budget.secret.tfvars

aws-guard:
	@test -z "$$CI" || { echo "Refusing: real AWS never runs from CI."; exit 1; }
	@test -d "$(HOME)/.aws" || { echo "No ~/.aws: run aws configure sso --profile $(AWS_PROFILE) first (docs/going-live.md)."; exit 1; }
	@test -f $(TF_HYBRID_DIR)/budget.secret.tfvars || { echo "Missing $(TF_HYBRID_DIR)/budget.secret.tfvars (copy the .example, add your email)."; exit 1; }
	@$(AWS_CLI) sts get-caller-identity --query Account --output text >/dev/null 2>&1 || { echo "Not signed in: run aws sso login --profile $(AWS_PROFILE)"; exit 1; }

aws-data-plan: aws-guard ## Real AWS: show what would be created (creates nothing)
	$(TF_HYBRID) init -input=false
	$(TF_HYBRID) plan -input=false $(TF_HYBRID_VARS) -out=hybrid.tfplan
	@$(AWS_CLI) sts get-caller-identity --query Account --output text > $(TF_HYBRID_DIR)/hybrid.tfplan.account
	@echo "Saved as hybrid.tfplan. make aws-data-apply applies exactly this plan."

aws-data-apply: aws-guard ## Real AWS: create the planned resources (asks you to type the account id)
	@test -f $(TF_HYBRID_DIR)/hybrid.tfplan || { echo "Run make aws-data-plan first, and read it."; exit 1; }
	@acct=$$($(AWS_CLI) sts get-caller-identity --query Account --output text); \
	  test "$$acct" = "$$(cat $(TF_HYBRID_DIR)/hybrid.tfplan.account 2>/dev/null)" || { echo "The plan was made for another account: run make aws-data-plan again."; exit 1; }; \
	  echo "This creates REAL AWS resources that cost money in account $$acct (a budget alarm is created first)."; \
	  read -p "Type the account id to continue: " typed; \
	  test "$$typed" = "$$acct" || { echo "Didn't match: nothing created."; exit 1; }
	$(TF_HYBRID) apply -input=false hybrid.tfplan
	@rm -f $(TF_HYBRID_DIR)/hybrid.tfplan $(TF_HYBRID_DIR)/hybrid.tfplan.account
	@$(MAKE) --no-print-directory env-hybrid

env-hybrid: ## Write .env.hybrid from the hybrid Terraform outputs (after aws-data-apply)
	@mkdir -p data
	$(TF_HYBRID) output -json > data/tf-hybrid-outputs.json
	$(PY_RUN) python scripts/gen_env.py hybrid --tf-output data/tf-hybrid-outputs.json --profile $(AWS_PROFILE)

aws-destroy: aws-guard ## Real AWS: delete everything the hybrid Terraform made (asks for the account id)
	@acct=$$($(AWS_CLI) sts get-caller-identity --query Account --output text); \
	  echo "This DELETES every Second Opinion resource in account $$acct, including the data in its buckets."; \
	  read -p "Type the account id to continue: " typed; \
	  test "$$typed" = "$$acct" || { echo "Didn't match: nothing deleted."; exit 1; }
	$(TF_HYBRID) destroy -input=false -auto-approve $(TF_HYBRID_VARS)

# ── Safety ───────────────────────────────────────────────────────────────
hooks: ## Once per clone: refuse commits that contain secrets (runs scripts/check_secrets.sh)
	git config core.hooksPath .githooks
	@echo "✅ pre-commit secret check installed. Test it any time: scripts/check_secrets.sh --all"

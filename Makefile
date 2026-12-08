# Second Opinion: one entry point for everything. `make help` lists the targets.
# Terraform and the AWS CLI run in containers, so Docker is the only thing you need installed.

ENV ?= dev
ENV_FILE := .env.$(ENV)
COMPOSE := docker compose --progress quiet --env-file $(ENV_FILE)
TF_LOCAL := infra/terraform/envs/local

.DEFAULT_GOAL := help
.PHONY: help up down clean ps logs env-check local-guard wait-floci tf-local tf awsl bootstrap check fmt validate lint

help: ## Show this list
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN{FS=":.*?## "}{printf "  \033[36m%-12s\033[0m %s\n",$$1,$$2}'

env-check:
	@test -f $(ENV_FILE) || { echo "Missing $(ENV_FILE). Valid: ENV=dev (hybrid arrives in P7)."; exit 1; }

up: env-check ## Start the stack, create AWS resources in Floci, create lake namespaces
	$(COMPOSE) up -d --wait floci iceberg-rest trino
	@$(MAKE) --no-print-directory wait-floci tf-local bootstrap ENV=$(ENV)
	@echo "✅ up (ENV=$(ENV)). Try: make check"

down: env-check ## Stop the stack (data is kept)
	$(COMPOSE) down

clean: env-check ## Stop and DELETE all local data (Floci, catalog, Terraform state)
	$(COMPOSE) down -v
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

# Safety (CLAUDE.md): this target only ever builds the Floci stand-ins. Real AWS goes through
# envs/hybrid in P7, and only with Yousef's OK.
tf-local: env-check local-guard ## Create the stream, buckets and DynamoDB tables in Floci
	$(COMPOSE) run --rm -T terraform -chdir=$(TF_LOCAL) init -input=false -upgrade=false
	$(COMPOSE) run --rm -T terraform -chdir=$(TF_LOCAL) apply -input=false -auto-approve

tf: env-check local-guard ## Any terraform command on envs/local, e.g. make tf ARGS="plan"
	$(COMPOSE) run --rm terraform -chdir=$(TF_LOCAL) $(ARGS)

awsl: env-check ## Any AWS CLI command against this env, e.g. make awsl ARGS="s3 ls"
	$(COMPOSE) run --rm awscli $(ARGS)

bootstrap: env-check ## Create the Iceberg namespaces (raw, ref) through Trino
	$(COMPOSE) exec -T trino trino --file /opt/so/bootstrap.sql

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

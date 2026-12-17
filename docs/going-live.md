# Going live on AWS (hybrid mode)

**Hybrid** means the same three programs keep running in Docker on your laptop, but they talk to **real AWS**
(Kinesis, S3, DynamoDB, Glue, Athena) instead of Floci, the fake AWS. Nothing in the code changes: only the settings
file does (`.env.hybrid` instead of `.env.dev`).

Everything here is optional. The local (`dev`) setup is complete on its own, and nothing depends on AWS.

> **Cost:** a few dollars for a few days. The one thing that costs money just by existing is the Kinesis stream,
> about $0.015/hour (~$11/month). A budget alarm emails you at 80% of $20, and it's created before anything else.
> Run `make aws-destroy` when you're done and the cost goes back to zero.

---

## AWS in five ideas (the minimum to follow the steps)

| Idea | Plain English | Where you see it in the console |
|---|---|---|
| **Account** | Your own private copy of AWS, with its own bill. It has a 12-digit id. | Top-right menu → account id |
| **Region** | Which data centre (we use `us-east-2`, Ohio). Resources live in one region. | Region picker, top-right |
| **IAM user / SSO** | Who is allowed to do what. You sign in through **IAM Identity Center (SSO)**, which gives your laptop short-lived keys, instead of permanent keys that could leak. | IAM Identity Center |
| **Profile** | A named sign-in on your laptop (`cta`). Tools use it when `AWS_PROFILE=cta` is set. | (on your laptop: `~/.aws/config`) |
| **ARN** | The full "address" of a resource, e.g. `arn:aws:kinesis:us-east-2:123456789012:stream/cta-events`. | Each resource's detail page |

The services, each in one line:
- **Kinesis:** the conveyor belt between ingest and the processor (Floci stood in for it).
- **S3:** file storage: the lake (private) and the serving bucket (only `live/` and `stats/` are public).
- **DynamoDB:** small fast tables: each train's state and the pipeline's heartbeats.
- **Glue:** the list of lake tables (the Iceberg REST catalog's job in dev).
- **Athena:** runs SQL on the lake, pay-per-query (Trino's job in dev). Every query is capped at 1 GB scanned.
- **Budgets:** emails you before the bill surprises you.

---

## The steps

Do them one at a time. Each one says how to check it worked.

### 1. Create an AWS account and turn on SSO (console, once)
1. Sign up at aws.amazon.com. Use a strong password and turn on MFA for the **root** user (the account owner), then stop using root.
2. In **IAM Identity Center**, enable it, create a user for yourself, and give it the `AdministratorAccess` permission set for this account. (Fine for a personal sandbox. A company would scope it down.)
3. **Check:** you can sign in at the "AWS access portal" link Identity Center shows you.

### 2. Sign in from your laptop
```bash
aws configure sso --profile cta     # region us-east-2; follow the browser prompt
aws sso login --profile cta         # whenever the login expires (hours, not days)
```
(No AWS CLI on the Mac? Run it in Docker: `docker run --rm -it -v ~/.aws:/root/.aws amazon/aws-cli:2.22.0 configure sso --profile cta`.)
**Check:** `docker run --rm -v ~/.aws:/root/.aws -e AWS_PROFILE=cta amazon/aws-cli:2.22.0 sts get-caller-identity` prints your account id.

### 3. Your budget email (stays on your laptop)
```bash
cp infra/terraform/envs/hybrid/budget.secret.tfvars.example infra/terraform/envs/hybrid/budget.secret.tfvars
# edit it: budget_email = "you@..."
```

### 4. See what would be created (creates nothing)
```bash
make aws-data-plan
```
Read the list: one Kinesis stream, three buckets, two DynamoDB tables, five Glue databases, one Athena workgroup,
one budget. Each is tagged `project = second-opinion`. **Nothing is created by this step.**

### 5. Create it
```bash
make aws-data-apply      # asks you to type the account id, then applies exactly the plan from step 4
```
It finishes by writing `.env.hybrid` from Terraform's outputs (`make env-hybrid`).
**Check (console):** Kinesis → Data streams shows `cta-events`; S3 shows `so-lake-<account>` and friends; Budgets shows `second-opinion-monthly`.

### 6. Your CTA key for hybrid
```bash
printf 'CTA_API_KEY=<your key>\n' > .env.hybrid.local    # gitignored, like .env.dev.local
```

### 7. Prove the config and every connection
```bash
make config-check ENV=hybrid
```
It checks every setting (secrets masked), then that each AWS resource answers, that `live/` is publicly readable,
and that `model/` is **not**.

### 8. Run it
Stop the dev run first (two collectors would double the CTA calls):
```bash
make ingest-stop processor-stop airflow-stop
make ingest ENV=hybrid
make processor ENV=hybrid
make airflow ENV=hybrid
make web ENV=hybrid      # the dashboard, now reading the real serving bucket
```
**Check:** `curl localhost:8082/healthz`, then the dashboard's Health page. In the console, Kinesis → `cta-events` →
Monitoring shows incoming records.

### 9. When you're done: delete everything
```bash
make ingest-stop processor-stop airflow-stop ENV=hybrid
make aws-destroy         # asks for the account id again; deletes the buckets' contents too
```
**Check:** Billing → Bills shows no new charges the next day. Then restart the dev run (`make ingest processor airflow`).

---

## What's different in hybrid, exactly

| Setting | dev | hybrid |
|---|---|---|
| `AWS_ENDPOINT_URL` | `http://floci:4566` | *(empty = real AWS)* |
| AWS login | dummy `test`/`test` keys | `AWS_PROFILE=cta` (SSO) |
| `CATALOG_TYPE` / `QUERY_ENGINE` / `DBT_TARGET` | `rest` / `trino` / `dev` | `glue` / `athena` / `prod` |
| Bucket names | `so-lake-dev`, ... | `so-lake-<account id>`, ... (from Terraform) |

`scripts/gen_env.py check` refuses any mix of these that can't work (e.g. Athena with the dev dbt target, or a
hybrid file that still points at Floci).

## Not tested yet
Hybrid has never been applied to a real account. Everything up to `terraform validate` and `make config-check` in
dev is tested in CI. The first real run (steps 4–8) is where any surprises will show up. Most likely:
- **Athena writing our tables.** Before the full run, prove dbt can build on Athena:
  `make dbt ENV=hybrid ARGS="build --select +model_segment_times"` (docs/design.md C12: Iceberg timestamp types on Athena).
- **The SSO login inside the containers.** On a Mac (Docker Desktop) the containers can read and refresh
  `~/.aws`. On Linux/WSL2 they run as other users and may be refused; then run them with your user id
  (`docker compose run --user "$(id -u)"`) or `chmod` the SSO cache.
- **IAM permissions,** if you give yourself less than AdministratorAccess.

Hybrid is its own Compose project (`second-opinion-hybrid`), so `make down ENV=hybrid` never touches the dev
run's containers or data. It uses the same ports, which is why step 8 stops dev first.

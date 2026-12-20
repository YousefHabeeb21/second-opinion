# Second Opinion: design

The technical design, as built. Code comments point here by section (`docs/design.md C4` = the scoring method).
B = how the system is put together and configured; C = the technical plan: decisions, scoring, model, components,
data contracts, settings, tests. For the overview and results, see the [README](../README.md).

## B1. Which language does what, and why
**Rule:** Go runs the always-on service that talks to CTA. Python does everything that touches the data. SQL holds the business logic (including the model). TypeScript is the UI. Terraform is the infrastructure.

| Language | Where | Responsible for | Why this language |
|---|---|---|---|
| **Go** | `services/ingest/` | Polling CTA nonstop, sending events to Kinesis, retries, staying under the API limit, record and replay | Runs 24/7, and if it stops that data is gone for good. Go gives one small, low-memory program with strict error handling. |
| **Python** | `services/processor/` | Reading Kinesis, dedupe, detecting arrivals, model predictions, writing Iceberg, DynamoDB and the live JSON files | The data-lake libraries (pyiceberg, pyarrow) are Python-first |
| **Python** | `orchestration/airflow/` | Nightly jobs: GTFS load, dbt runs, publishing the model and scoreboard, table maintenance | Airflow is a Python tool |
| **SQL** | `transform/dbt/` | The model (travel times between stations), scoring, every metric, data tests | Easiest to read and test, and the same SQL runs locally and on AWS |
| **TypeScript** | `services/web/` | Dashboard: map, station boards, scoreboard, health | Typed browser code; no framework needed for 4 screens |
| **HCL** | `infra/terraform/` | Every AWS resource | Standard infrastructure as code |

**Why two backend languages:** each owns a different kind of work. The collector has to run 24/7 without missing data, so it's a small, strict Go program. Everything that touches the data is Python, because that's where the data-lake tools are.

## B2. What each platform is responsible for
| Platform | Its one job | Why it's needed | Dev (laptop) | AWS |
|---|---|---|---|---|
| **CTA Train Tracker API** | Train positions + CTA's predictions | It's the data, and CTA is the opponent | replay of recorded data, or live with your key | live |
| **Amazon Kinesis** | Holds every CTA event for 24 h between ingest and the processor | The processor can crash, restart or re-run without losing data; ingest never waits on it | Floci | Kinesis |
| **Amazon S3** | Stores the data lake **and** the small JSON files the dashboard reads | Cheap storage, and serving files needs no server | Floci | S3 |
| **Apache Iceberg** | Makes S3 files act like tables | Dedupe with `MERGE`, safe schema changes, compaction | same | same |
| **Glue Data Catalog** | The list of tables | Athena needs it to find tables | Iceberg REST (`:8181`) | AWS Glue |
| **Trino / Athena** | Runs SQL over the tables | Serverless; pay per query | Trino (`:8090`) | Athena |
| **DynamoDB** | Each train's current state + pipeline heartbeats | The processor needs to remember each train's last station across restarts and redeploys; trains that leave service expire automatically | Floci | DynamoDB |
| **dbt** | Builds the model and the scores with tested SQL | Version-controlled, tested logic | on Trino | on Athena |
| **Apache Airflow** | Runs the nightly jobs in order | Dependencies, retries, re-running past days safely | `:8080` | (stretch) MWAA |
| **Vite** | Turns the TypeScript into browser files + dev server | Browsers can't run TypeScript directly | `:3000` | build step only |
| **MapLibre GL / Chart.js** | Map / charts | Free, framework-free | ✓ | ✓ |
| **Terraform** | Creates all AWS resources from code | Repeatable; also builds the local stand-ins | builds in Floci | builds on AWS |
| **Docker Compose** | Runs everything locally with one command | | ✓ | — |
| **Floci** | Fake AWS on your laptop | Dev mode without an AWS account | `:4566` | — |
| **GitHub Actions** | Tests on every push + a full end-to-end test | Proves it all works | — | — |
| **SSM Parameter Store / AWS Budgets** | Stores the CTA key / emails you before spending passes a limit | Secrets out of code / cost safety | — | ✓ |

## B3. The config system (how transferability works)

### Three modes
| Mode | Code runs on | Data services | Cost | When |
|---|---|---|---|---|
| **`dev`** | Docker on your laptop | Docker on your laptop | $0 | Default: building, demos, the real-data run |
| **`hybrid`** | Docker on your laptop | **Real AWS** | small | To prove it works on real AWS |
| **`prod`** | AWS | AWS | highest | Stretch only |

**dev → hybrid is the config switch:** same containers, same code, different config file.

### The files
| File | On GitHub? | What's in it |
|---|---|---|
| `.env.example` | ✅ | Every setting, with a comment |
| `.env.dev` | ✅ | Local addresses, fake AWS keys (`test`/`test`) |
| `.env.dev.local` | ❌ | **Your** secrets for dev (`CTA_API_KEY`) |
| `.env.hybrid.local` | ❌ | **Your** secrets for hybrid (`CTA_API_KEY`); Compose reads `.env.<mode>.local` |
| `.env.hybrid` | ❌ | Real bucket names + your AWS profile (made by `make env-hybrid`) |
| `infra/terraform/envs/*/terraform.tfvars` | ✅ (no secrets) | Hybrid/prod: region, names, budget amount. `envs/local` takes its names from `.env.dev` (`TF_VAR_*`), so they're defined once |
| `infra/terraform/envs/*/budget.secret.tfvars` | ❌ | Personal values like `budget_email` |

**Rule:** secrets only go in gitignored files or AWS Parameter Store.

### What actually changes between dev and hybrid
```bash
# ───── .env.dev ─────                         # ───── .env.hybrid ─────
APP_ENV=dev                                    APP_ENV=hybrid
AWS_ENDPOINT_URL=http://floci:4566             # (not set → real AWS)
AWS_ACCESS_KEY_ID=test                         AWS_PROFILE=cta
AWS_SECRET_ACCESS_KEY=test
DATA_SOURCE=replay                             DATA_SOURCE=live
CATALOG_TYPE=rest                              CATALOG_TYPE=glue
QUERY_ENGINE=trino                             QUERY_ENGINE=athena
DBT_TARGET=dev                                 DBT_TARGET=prod
LAKE_BUCKET=so-lake-dev                        LAKE_BUCKET=so-lake-123456789012
SERVING_BUCKET=so-serving-dev                  SERVING_BUCKET=so-serving-123456789012
DATA_BASE_URL=http://floci:4566/so-serving-dev DATA_BASE_URL=https://so-serving-123456789012.s3.us-east-2.amazonaws.com
                                               ATHENA_WORKGROUP=second-opinion
                                               ATHENA_RESULTS_S3=s3://so-athena-results-123456789012/
```
Everything else (stream and table names, stations, ports, intervals) is identical.

### How a setting reaches the code
```
.env.<mode> ──(make up ENV=<mode>)──► Docker Compose passes it into every container
     Go ingest · Python processor · Airflow/dbt · Vite dev server
     └── every AWS SDK reads AWS_ENDPOINT_URL by itself:  set → Floci   ·   not set → real AWS
```
There's no "if dev…else" around AWS calls. **Only two settings change which code runs:** `CATALOG_TYPE` (REST vs Glue) and `QUERY_ENGINE` (Trino vs Athena; dbt follows `DBT_TARGET`).

| Tool | Reads config from |
|---|---|
| Go ingest | env vars → validated `Config` struct |
| Python processor | env vars → `pydantic-settings` class |
| Airflow | env vars (`AIRFLOW_VAR_*`, `AIRFLOW_CONN_*`) |
| dbt | `profiles.yml` via `env_var()` |
| Dashboard | `DATA_BASE_URL` (Vite forwards `/data/*` there) |
| Terraform | `envs/local`: `.env.dev` as `TF_VAR_*` · hybrid/prod: `terraform.tfvars` |

### Commands
```bash
make up ENV=dev            # start everything locally (default)
make up ENV=hybrid         # same containers, real AWS data services
make down
make config-check ENV=dev  # show resolved config (secrets hidden) + test every connection
make env-hybrid            # build .env.hybrid from Terraform outputs
```
Each service prints a startup line, e.g. `[ingest] APP_ENV=dev | source=replay | stream=cta-events @ http://floci:4566`

### Adding a setting
`.env.example` → `.env.dev` + `scripts/gen_env.py` → the service's config class → Terraform (if AWS needs it) → `make config-check`

## B4. Connecting each platform

### One-time setup
1. Docker Desktop (Mac, or Windows with WSL2) with **12 GB+ memory**
2. AWS CLI v2
3. Clone → `make up ENV=dev` → `make replay`

### Local addresses
| What | Address | Login |
|---|---|---|
| Dashboard | http://localhost:3000 | — |
| Live data files | http://localhost:3000/data/live/boards.json | — |
| Airflow | http://localhost:8085 (127.0.0.1 only) | no login locally |
| Trino | http://localhost:8090 | any username |
| Floci (fake AWS) | http://localhost:4566 | `test` / `test` |
| Iceberg catalog | http://localhost:8181 | — |
| Ingest / processor health | :8081/healthz · :8082/healthz | — |

### Platform by platform
- **CTA API:** apply for a key at the CTA Developer Center and accept the license. Dev: not needed (replay); for live data put `CTA_API_KEY=…` in `.env.dev.local` and set `DATA_SOURCE=live`. Check: `curl "https://lapi.transitchicago.com/api/1.0/ttpositions.aspx?rt=Red&key=$CTA_API_KEY&outputType=JSON"`
- **Floci:** starts with `make up`. Check: `aws --endpoint-url http://localhost:4566 kinesis list-streams`
- **Kinesis / S3 / DynamoDB:** created by Terraform (Floci in dev; `make aws-data-apply` for hybrid). Check with `aws kinesis describe-stream-summary --stream-name cta-events`, `aws s3 ls`, `aws dynamodb describe-table --table-name live_trains` (add `--endpoint-url http://localhost:4566` in dev)
- **Iceberg catalog:** dev `pyiceberg --uri http://localhost:8181 list` · AWS `aws glue get-databases`
- **Trino / Athena:** dev `docker compose exec trino trino` → `SELECT count(*) FROM iceberg.raw.train_positions;` · AWS: Athena console, workgroup `second-opinion`
- **dbt:** `dbt debug --target dev` (or `prod`), then `dbt build --target dev`
- **Airflow:** `make airflow`, then http://localhost:8085. DAGs start switched on; each run's logs are in the UI
- **Dashboard:** http://localhost:3000. Check the live files: `curl localhost:3000/data/live/trains.json`
- **AWS account (hybrid only):** see B5
- **GitHub Actions:** automatic, with no secrets needed (CI uses dev mode)

## B5. Going to real AWS (hybrid)
Step by step, with each AWS idea explained: [`docs/going-live.md`](going-live.md).

`aws configure sso --profile cta` → `make aws-data-plan` → `make aws-data-apply` (typed account id; ends with `make env-hybrid`) → CTA key in `.env.hybrid.local` → `make config-check ENV=hybrid` → stop dev, `make ingest/processor/airflow/web ENV=hybrid` → when done, `make aws-destroy`. Full steps: `docs/going-live.md` (P7).


## C0. Requirements
| # | Requirement |
|---|---|
| R1 | Code on GitHub; nothing has to be live on AWS |
| R2 | Built as if live: real AWS services (Kinesis, Athena, S3, DynamoDB, Glue) in the code |
| R3 | `dev` mode runs everything locally, $0, no AWS account |
| R4 | Going to AWS = config switch, not code changes |
| R7 | Config files handle transferability |
| R8 | Every language and technology must earn its place; two backend languages only with clear, separate jobs |
| R10 | **Lean:** cut anything that doesn't make the project faster, more reliable or better |

## C1. Technology decisions: why this, and why not something simpler

**Why this many services (in short):**
> "Each service does one job, which is how real data platforms are built. The pipeline has two speeds: a real-time path (collect → stream → process) and a nightly path (rebuild the model → score → publish). They need different tools. I used managed AWS services instead of running servers, so there's nothing to patch or keep alive. And I cut everything that didn't earn its place: no push server, no React, no Grafana, no Kafka cluster. The dashboard is just static files. At this data volume one Postgres database could do it, but the design shows how it scales, and I can explain what each piece buys."

**What gets built:** 3 programs (Go ingest, Python processor, TypeScript dashboard) + 1 Kinesis stream + S3/Iceberg + DynamoDB + dbt on Athena + Airflow + Terraform. Everything else is a local stand-in, a library or a stretch goal.

| Technology | Job | Why it earns its place | Simpler option and why it loses |
|---|---|---|---|
| **Kinesis** (1 stream) | Buffer between ingest and processor | Keeps 24 h of data, so the processor can crash, redeploy or re-process without losing anything, and ingest never waits on it | **SQS:** deletes messages once read, so no replay. **Direct calls:** data lost if the processor is down. **Kafka/MSK:** a base cost and more to run for one small stream. |
| **DynamoDB** | Per-train state + heartbeats + checkpoint | Arrival detection needs each train's last station to survive processor restarts; fast key lookups; pay per request; TTL expires trains | **Postgres/RDS:** always-on server. **In-memory only:** a restart loses state and breaks arrival detection. |
| **S3 + Iceberg** | Data lake | Cheap; real tables with `MERGE`, schema changes, compaction; Athena + Trino both read it | **Plain Parquet:** no merges or safe schema changes. **Postgres warehouse:** always-on, and a row store for scans of months of positions. |
| **Athena** (Trino locally) | SQL over the lake | Serverless, pay per query; Athena v3 *is* Trino, so local = AWS | **Redshift:** base cost, overkill |
| **dbt** | Model + scoring + tests | Versioned, tested SQL, lineage, incremental models | **Stored procs / pandas:** no testing or lineage |
| **Model in SQL** | Travel-time model | Transparent, testable, runs where the data is | **ML library:** another dependency and a model-serving problem before the simple baseline is even beaten |
| **Airflow** | Nightly ordering: GTFS → model → scoring → publish → maintenance | Dependencies, retries, date-based backfills | **cron:** none of those |
| **Static JSON on S3** (live + stats) | How the dashboard gets data | The data only changes every 15 s, so files are the cheapest, fastest, most cache-friendly option, with **no server to run** | **A push/API server:** only worth it for sub-second updates |
| **TypeScript + Vite** (no framework) | Dashboard | 4 screens; the map library is updated directly, so a framework adds nothing | **React/Next.js:** extra layers for no gain |
| **Terraform** | AWS resources | Repeatable; the same module builds local stand-ins | **Console clicking:** not repeatable |
| **Floci, Iceberg REST, Trino** | Local stand-ins | Required by R3 | **LocalStack:** now needs an account and token. **MinIO:** official images discontinued. |

**Cut (R10):** Go gateway + Server-Sent Events (static files do the job, since CTA data only changes every 15–60 s), the second Kinesis stream (its only reader was the gateway), Lambda (the processor is one long-running container in every mode, so there's one code path), Playwright browser tests (end-to-end checks read the JSON files instead), the `freshness_check` DAG (covered by dbt source freshness + the health panel), the GTFS-Realtime stretch source, Next.js, React, Vercel, Prometheus + Grafana, change-only publishing, headway/bunching marts.

## C2. Design principle: dev/prod parity
1. All AWS clients use the official SDKs and `AWS_ENDPOINT_URL`. No environment branches around AWS calls.
2. Only two config-driven branches, each behind an interface: `CATALOG_TYPE`, `QUERY_ENGINE`.
3. Every service validates its config at startup and prints a one-line banner.

## C3. Data sources and call budget
**Locations API:** `https://lapi.transitchicago.com/api/1.0/ttpositions.aspx?rt=Red,Blue,Brn,G,Org,P,Pink,Y&key=…&outputType=JSON`
- Per train: `rn`, `destSt`, `destNm`, `trDr`, `nextStaId`, `nextStpId`, `nextStaNm`, `prdt`, `arrT`, `isApp`, `isDly`, `lat`, `lon`, `heading`

**Arrivals API:** `ttarrivals.aspx?mapid=<station>&key=…&outputType=JSON`
- Per prediction: `staId`, `stpId`, `staNm`, `stpDe`, `rn`, `rt`, `destSt`, `destNm`, `trDr`, `prdt`, `arrT`, `isApp`, `isSch`, `isDly`, `isFlt`, `lat`, `lon`, `heading`
- CTA predicts up to **15 minutes** past a train's current position, only at boarding stops (no terminal arrivals)
- Up to **4 stations per call** (`mapid=a&mapid=b…`); ingest batches the scored stations

**GTFS static schedule:** stations, coordinates and **station order per line and direction**. Zip linked from the CTA Developer Center (verify the URL).

**Timestamps:** CTA uses Chicago local time with **no offset**. Convert to UTC in ingest and store UTC everywhere.

| Calls | Per day |
|---|---|
| Locations: all 8 lines in 1 call (API max 8 routes), every 15 s | 5,760 |
| Arrivals: 20 scored stations batched 4 per call (API max 4 `mapid`s) = 5 calls, every 60 s | 7,200 |
| **Total** | **12,960** (limit 100,000) |

**Scored stations (`SCORED_STATIONS`):** 20 station IDs in config, covering all 8 lines, including major transfer stations, excluding terminals. Picked from GTFS in P1 (`fixtures/synthetic/lines.json`), so ingest could poll them; P3 can revisit.

## C4. Scoring method (the heart of the project)
**Truth (`station_passages`):** a train has passed station S when the feed stops showing S as its next station. `passed_at` = midpoint between CTA's reading times (`prdt`) of the last reading still showing S and the first reading that doesn't; the half-gap is stored as `uncertainty_s` (synthetic replay: mean 7.5 s, max 12 s). Using CTA's reading time rather than our poll time keeps our own polling delay out of the truth. A passage whose two readings are more than 2 min apart (the train vanished from the feed; processor downtime doesn't cause this, because it re-reads the backlog from its checkpoint) is **skipped**, not guessed. A train pointing back at the station it just passed in the same direction is a feed glitch and is ignored; at a terminal the direction changes, so a turnaround still counts.

**Pairing (fair comparison):** for every CTA prediction (run, station, polled at time *t*), take Second Opinion's latest prediction for the same run + station made **at or before *t* and no more than 20 s earlier.** Both predictors are judged on what they said at the same moment, against the same truth. Unpaired predictions are counted and reported.

**Horizon buckets** (time from prediction to actual arrival): 0–2, 2–5, 5–10, 10–15 min

**Metrics per predictor:** mean absolute error (MAE), p90 absolute error, median bias (early/late), **% within ±1 min** (tests CTA's own claim)

**Head-to-head:** **win rate** = share of pairs where Second Opinion's absolute error is smaller (ties within 5 s count as ties)

**Bias correction (fairness):** CTA predicts *arrival*, while the truth is when the train *passes* the station, so dwell time can make CTA look consistently early. Each predictor's median bias per station is computed from the **previous 7 days only** and subtracted. The headline uses bias-corrected errors; raw errors are shown too.

**Excluded from the head-to-head:** CTA schedule-only predictions (`isSch=true`, the clock icon). These are reported separately, including "ghosts" that never match a real train within 30 min.

**Honesty rules:** show the number of pairs for every result; hide any cell with fewer than 200 pairs; never compare different horizons.

**As built, dbt `models/scoring/`:**
- **Truth** (`int_prediction_truth`): each passage plus its **platform** = the `next_stop_id` of the train's reading at `last_seen_at`. A CTA prediction's truth is the first passage of that run **on that platform** from 30 s before the poll to 30 min after (a round trip's two visits are different platforms, C5).
- **Pairs** (`fct_prediction_pairs`, one row per live CTA prediction, partitioned by Chicago `service_date`): ours = the latest for the same run and platform with `made_at` in (poll − 20 s, poll]. `horizon_s` = actual − poll (a train already at the platform, passed ≤ 30 s before, is 0). Buckets 0–2, 2–5, 5–10, 10–15 min; beyond 15 min = no bucket, not scored. Error = ETA − actual (+ = said later than it came). Only predictions polled ≥ `truth_wait_minutes` (30) ago are scored. Each build deletes and rebuilds the last `score_days` (2) service days (`--vars '{score_from: …}'` backfills); the first build does all history.
- **Bias** (`int_station_bias`): per service day and station, each predictor's median signed error over paired, scored rows from the `bias_days` (7) days **before** that day. Missing (no history yet) = 0, and the scoreboard counts how many pairs were actually corrected.
- **Scoreboard** (`fct_scoreboard_daily`): per (day, line, station, hour, horizon, model_version): pairs, `enough_pairs` (≥ `min_cell_pairs`), wins/losses/ties (bias-corrected, tie ≤ 5 s), MAE corrected and raw, p90, median bias, ±1-minute share (raw, as a rider sees it). Counts and sums are stored next to the rates so cells can be added up without averaging averages.
- **Coverage** (`fct_scoring_coverage`): per day and line, CTA predictions, paired, with truth, scored, beyond horizon.
- **Schedule-only** (`fct_schedule_only_predictions`): `isSch` countdowns with the matched passage (same run and station, from the poll to 30 min after CTA's time); none = ghost.
- **The processor predicts past the scoring horizon** (`PREDICTION_HORIZON_MAX_MIN` 30 vs `horizon_max_minutes` 15). Scoring buckets by the *actual* arrival; if the processor stopped at 15 min of its *own* ETA, a bad over-prediction (says 18, comes in 12) would have no row, so that CTA prediction would drop out unpaired and our worst errors would never count. `fct_scoring_coverage.unpaired_in_horizon` shows any gap left.
- Bias is applied only with ≥ `min_bias_pairs` (50) earlier pairs at that station.
- If builds stop for a while, `score_from` reaches back to the last day already scored, so no day is skipped.
- A singular test checks every scored prediction came from a model dated on or before its day.
- Settings are dbt vars in `dbt_project.yml` (`score_days`, `truth_wait_minutes`, `truth_early_seconds`, `truth_window_minutes`, `pairing_window_seconds`, `horizon_max_minutes`, `tie_seconds`, `bias_days`, `min_bias_pairs`, `min_cell_pairs`).
- Performance: staging dedupes on the columns `event_id` is a hash of (so time filters reach the scan), pairing joins on a 60 s time bucket, bias spreads each pair over the 7 days it serves (linear, not days × data).
- **Live and replay never mix:** `fct_prediction_pairs` and `fct_schedule_only_predictions` carry a `source` column; a build deletes and rebuilds only its own `DATA_SOURCE`'s days. Bias, scoreboard and coverage group by `source`. P5 publishes only `source = DATA_SOURCE`.
- `fct_schedule_only_predictions` is incremental like the pairs. The truth view exposes `last_seen_at` so a time bound reaches the positions scan (checked with EXPLAIN).
- The processor reloads a republished model with the same version (compares `published_at`), and refuses `PREDICTION_HORIZON_MAX_MIN` < 20.



## C5. The model
**v1 (SQL, built nightly by dbt):** historical travel time between consecutive stations
- `int_segment_traversals`: consecutive passages of the same run → (line, from_station, to_station, travel_s), kept only when the pair is a step in `dim_station_sequences` (drops missed stations, turnarounds and feed quirks: ~2–8% of pairs per line on live data, 2026-12-10)
- Valid segments = the steps in the **current** GTFS feed's `dim_station_sequences`. After a reroute, a removed segment's older history drops out of the 28-day window (the timetable is a schedule, not observed data, so this is no look-ahead).
- **A segment is keyed by its ordered station pair, not CTA's direction code** (decided 2026-12-10): live data shows `trDr` flips partway through Loop trips (Brn is 5 up to Merchandise Mart, 1 from Washington/Wells; Org and Pink flip on the way in), while the pair A→B already says which way the train goes. `direction_code` stays on passages for display only.
- `model_segment_times`: per (line, segment, day type [weekday/Sat/Sun], hour), over the **trailing 28 days**: p50, p80, n. Outliers removed (above p99 or over 30 min). Fallback when data is thin: hour → 3-hour block → day type → all.
- Each nightly build gets a `model_version` = `model_date` + git commit of the code (`git rev-parse --short=7 HEAD`, plus `-dirty` when `git status --porcelain -- transform/dbt orchestration/airflow services/processor` shows uncommitted or untracked changes; passed by `make dbt` as `DBT_GIT_SHA`), e.g. `2026-12-11-3f9c2ab`. A model trained on replay data gets `-replay` on the end, so it can never replace or be published as the live one. `model_date` defaults to today in Chicago; `--vars '{model_date: …}'` rebuilds a past day from the same window (with the current timetable, and any passages redriven since). Stored in `model.segment_times`, partitioned by `model_version`; a pre-hook deletes that version, then the new rows are appended, so a rebuild of the same day replaces its rows (and drops segments since removed from the timetable). `built_at` tells two builds of one label apart.
- **Details :** the window is `[model_date − 28 d, model_date)`, so never the build day itself. Day type and hour come from the Chicago calendar date and hour the train left the first station (holidays are not special-cased in v1). "Enough data" = at least `min_segment_samples` (dbt var, 20) traversals; the fallback ends at **the timetable's time** (`fallback_level = schedule`, p80 null, n 0) for segments with no data (e.g. Yellow). Settings are dbt vars in `dbt_project.yml`: `model_window_days` 28, `min_segment_samples` 20, `max_segment_seconds` 1800.

**Prediction (processor):** for a train that passed station S₀ at time *p*, now at time *t*, with target station Sₖ ahead within `PREDICTION_HORIZON_MAX_MIN` (30; scoring judges 15, C4):
`ETA = t + max(p50(S₀→S₁) − (t − p), 15 s) + Σ p50(S₁→…→Sₖ)`

**Path to the target (P4):** the processor finds the pattern holding S₀ → S₁ and walks forward by `seq` to Sₖ. If several patterns hold it (full trip vs short turn), prefer the one whose `last_station_id` is the train's destination station (`destination_stop_id` → station via `dim_stops`; CTA sends `0` when unknown), then the one whose platform at S₁ is the train's reported `next_stop_id`, then the highest `trip_count`. Brown/Orange/Pink/Purple trains to the Loop report the far terminal (e.g. Kimball) as destination, which is the round-trip pattern's last station.

**Two visits of one station:** round trips pass some stations twice (Brown: Merchandise Mart inbound on platform 30091, outbound on 30090, ~15 min apart), and CTA predicts **each visit separately**, keyed by platform. Pairing on (run, station) alone matched our first-visit ETA with CTA's second-visit ETA (gaps of 30–50 min). So every prediction carries the **platform (`stop_id`)** of its visit, and pairing and truth must match on the platform too (P4 step 4: a passage's platform = the `next_stop_id` of the train's readings while that station was next). All live platform IDs (positions, CTA predictions) exist in GTFS.

**When predictions are made:** on every positions poll of every train of `DATA_SOURCE` that has a known last passage, including a repeat of the same CTA reading (so there is an answer at every poll to pair with CTA's, C4); never for a reading older than the train's latest. `made_at` = the poll time that brought the reading; ETAs are computed from the CTA reading time. Stretches use the Chicago day type and hour the train starts them. Counted when not possible: `no_last_passage`, `no_path`, `no_time`, `model_newer_than_reading` (both sources: a model dated after the reading's Chicago day learned from that day, so it isn't used. Live: a backlog after downtime over midnight. Replay keeps the recording's dates, so **a replay demo must build its model with `--vars '{model_date: <recording's first day>}'`**, which honestly falls back to the timetable where there is no earlier history; `make demo` does this). The next station's platform is the train's own `next_stop_id` when reported. The horizon is measured from `made_at`. A malformed model file is refused whole (the previous model stays); a failed model check retries after 1 min. After a restart, the train's latest reading polled again is current, not stale. **For step 4:** `stg_model_predictions` dedupes by `event_id` keeping the latest `written_at` (a backlog re-read after a model change gives the same id with a newer model). ~600 rows/min live. The processor refuses a model file of the other source, dated after today, or a preview (second check after the publisher); without a model it keeps running and predicts nothing.

**Which version is live (P5 `publish`):** the version with the greatest `model_date` ≤ today (Chicago); ties broken by the latest `built_at`. dbt refuses a future `model_date` (only a preview with `allow_future_model_date: true`, never published). In P5 the `nightly_build` task must pass the git commit as `DBT_GIT_SHA` (otherwise versions end in `-nogit`).

**Model file:** `processor.publish_model` (`make model-publish`; the P5 `publish` DAG runs the same command) picks the live version (rule above, plus: only versions of the current `DATA_SOURCE`; never a preview, i.e. a version built before its own Chicago date; for live data only builds from committed SQL, skipping `-dirty`/`nogit` unless `--allow-dirty`; only the last 14 days are scanned, read at one snapshot), reads it plus `dim_station_sequences` with pyiceberg (no new library), checks it (every segment has 3 day types × 24 hours, no null p50, patterns have no seq gaps), and writes `s3://SERVING_BUCKET/model/<model_version>.json` then the pointer `model/current-<DATA_SOURCE>.json` (one per source, so a replay publish can't re-point the live processor) (last, so it never names a half-written file). The `model/` prefix is private. Format: `{format_version: 1, model_version, model_date, built_at, published_at, day_types, segments: {route: {"from>to": {weekday|saturday|sunday: [24 p50 s]}}}, patterns: [{route, pattern_id, trip_count, last_station_id, stations, stops}], stop_stations: {platform: station}}` (~170 KB; `stop_stations` from `dim_stops`).

**No look-ahead leakage:** the model is built only from data before the day it's used. Every prediction records its `model_version`.

**v2 (stretch):** blend p50 with the live median of the last 30 min per segment, to capture current conditions the way CTA does. The scoreboard compares versions.

**Expectation:** CTA claims ±1 min on average, so v1 may lose overall. That's fine: *where and when* each wins is the finding.

## C6. Components

### C6.1 `services/ingest` (Go): CTA → Kinesis `cta-events`
- `internal/config`: env → validated `Config`; startup banner
- `internal/cta`: Locations + Arrivals clients; `errCd` handling; 10 s timeouts; reused connections
- `internal/source`: `Source` interface → `LiveSource` (two tickers: 15 s positions, 60 s arrivals; rate limiter; **budget guard** that refuses to start above 90% of the daily limit) / `ReplaySource` (`.jsonl.gz` recordings at `REPLAY_SPEED`)
- `internal/model`: `TrainPosition` v1 + `CtaPrediction` v1 events; UTC conversion; deterministic `event_id`
- `internal/publish`: `KinesisPublisher`. One `PutRecords` per poll (≤500 records), partition key `route:run_number`, **retries only the failed records** with exponential backoff and jitter (5 attempts), then a local dead-letter file.
- `internal/heartbeat`: `pipeline_status{component: ingest}` every 60 s
- `cmd/ingest` (`-redrive` re-sends dead letters), `cmd/synth` (synthetic recordings from GTFS station order); recording is built into live mode (`RECORD_PATH`) instead of a separate `cmd/record`; graceful shutdown with a 15 s drain cap; `/healthz :8081`
- Positions and arrivals poll on separate goroutines, so a slow arrivals call never delays a positions poll (C4 resolution)
- Tests: table-driven on recorded responses, partial-failure retries, budget math, `-race`

### C6.2 `services/processor` (Python): `cta-events` → Iceberg, DynamoDB, live JSON
**One long-running container in every mode** (dev, hybrid, prod-stretch on ECS): one code path.
- `core.py`: `process_batch(records, state, model) -> BatchResult`. **Pure logic with no AWS calls; most tests target this.**
  1. Validate events; invalid ones go to quarantine with a reason
  2. Drop duplicates (`event_id`) and stale snapshots (older `predicted_at` than the stored state)
  3. **Passage detection** → `station_passage` events
  4. **Predict** *(P4)*: for every train with a known last passage, compute Second Opinion ETAs for scored stations ahead within 30 min (scoring judges 15)
  5. *(P4)* Update **station boards** in memory: latest CTA ETA and latest Second Opinion ETA per (station, run)
  6. Return rows for Iceberg, state updates and quarantined records
- `model.py` *(P4)*: loads the model JSON published by Airflow (`model/current-<DATA_SOURCE>.json`); checks for a new version every `MODEL_REFRESH_MINUTES`; `modelfile.py` holds the file contract shared with the publisher
- `state.py`: in-memory train state; the trains that changed are **saved to DynamoDB `live_trains` at every flush** (`BatchWriteItem`, no conditions: there is only one processor, so nothing else can write a newer row). On startup it reloads from DynamoDB, so a restart doesn't break arrival detection.
- **Flush order** (every `ICEBERG_COMMIT_SECONDS`): 1. Iceberg commit → 2. train state → 3. Kinesis checkpoint + heartbeat in `pipeline_status`. A crash between steps re-reads from the previous checkpoint: rows may repeat (dbt removes them by `event_id`) but none are lost, and the saved state always matches its checkpoint. The checkpoint stores the stream's creation time; if the stream was recreated, old sequence numbers are discarded and reading restarts from the oldest record. **One instance only** (about $8/month on AWS); a second instance would need conditional writes and shard leases.
- `sinks.py` (`IcebergSink`): about 60 s of data per commit (fewer, larger files)
- `live.py` + `sinks.LiveSnapshotSink` *(P4)*: every 15 s writes `live/trains.json`, `live/boards.json` and `live/health.json` to the serving bucket (short cache headers). That's 3 small `PutObject`s per 15 s.
- `sinks.py` (`QuarantineSink`): one JSON-lines file per flush under `s3://<lake>/quarantine/dt=…/`
- `kinesis_reader.py`, `status.py` (checkpoint + heartbeat), `health.py`, `tables.py` (raw table schemas, partitioned by day + route)
- `catalog.py`: REST/Glue from `CATALOG_TYPE`. pyiceberg's S3 layer doesn't read `AWS_ENDPOINT_URL` itself, so the factory passes that same setting through as `s3.endpoint` (unset on AWS).
- `main.py`: Kinesis reader (`GetRecords` every 1 s; checkpoint in `pipeline_status`); heartbeat; `/healthz :8082`
- Delivery: at-least-once; duplicates removed by `event_id` in dbt

### C6.3 `services/web` (TypeScript + Vite, no framework)
- Reads **only JSON files**: `/data/live/*.json` every 15 s, `/data/stats/*.json` on page load. Vite forwards `/data/*` to `DATA_BASE_URL`.
- **Live:** MapLibre map of all trains (free tile source; verify the terms)
- **Station board:** pick a scored station → upcoming trains with **CTA ETA vs Second Opinion ETA** side by side, plus who has been more accurate at this station lately
- **Scoreboard:** win rate overall / by line / hour / horizon; the ±1-minute claim check (Chart.js)
- **Health:** last poll, calls today vs budget, processor lag, last nightly build
- `fetch` + ~30-line hash router; Vitest for data shaping
- **As built (P6, 2026-12-16):** `services/web` (Vite 8, TS 6, MapLibre 6, Chart.js 4; Node 24 in Docker). `make web` (:3000, `--no-deps`), `make test-web` (tsc, eslint, vitest, build; CI job `web`). Settings `DATA_BASE_URL`, `MAP_STYLE_URL`, `LIVE_SNAPSHOT_SECONDS`, `MODEL_REFRESH_MINUTES`, validated with a banner. The dev proxy forwards only `^/data/(live|stats)/<name>.json$`. Countdowns use `as_of` + the file's server-side age (HTTP `Date` − `generated_at`) + local elapsed time. Footer: "Data provided by CTA · not affiliated with CTA" (C12). Health shows live vs built model ("pick-up pending" for `MODEL_REFRESH_MINUTES` + 10 after a build), closing the P5 leftover. Map tiles: OpenFreeMap positron.
- Prod (stretch): built files hosted on S3 + CloudFront, same `/data` paths

### C6.4 Iceberg tables
| Table | Partitioning | Writer |
|---|---|---|
| `raw.train_positions` | `day(polled_at)`, `route` | processor |
| `raw.cta_predictions` | `day(polled_at)`, `route` | processor |
| `raw.station_passages` | `day(passed_at)`, `route` | processor |
| `raw.model_predictions` | `day(made_at)`, `route` | processor |
| `ref.gtfs_*` | `feed_version` | GTFS loader `processor.gtfs` (in the processor image): `make gtfs` now, the `gtfs_static_refresh` DAG in P5 |
| `model.segment_times` | `model_version` | dbt |
| `marts.*` | per model | dbt |

Daily compaction + snapshot expiry through `QueryEngine` (Trino `ALTER TABLE … EXECUTE optimize` / Athena `OPTIMIZE … REWRITE DATA USING BIN_PACK` + `VACUUM`).

### C6.5 dbt
- Adapters `dbt-trino` (dev) / `dbt-athena` (hybrid/prod); target-aware `sources.yml`; `adapter.dispatch` for engine differences
- **Current GTFS feed:** the version in `ref.gtfs_feeds` with the latest `first_loaded_at` (a `--force` reload keeps it, so reloading an old zip never makes it current). `feed_version` = hash of the timetable files' contents, so a re-zipped identical timetable is not a new version. `service_start_date`/`service_end_date` record the dates it covers.
- **staging:** `stg_train_positions`, `stg_cta_predictions`, `stg_station_passages`, `stg_model_predictions` (dedupe on `event_id`; ours keeps the newest `written_at`), `stg_gtfs_*`
- **dims:** `dim_stations`, `dim_stops` (platform → station, P4), `dim_lines`, `dim_station_sequences` (one row per stop of each distinct GTFS station pattern, incl. Loop round trips and short turns, with `trip_count`; no `trDr`, see C5)
- **model:** `int_segment_traversals` → `model_segment_times` (incremental, one version per night)
- **Schemas:** every schema name comes from the env file (`STAGING_NAMESPACE`, `MARTS_NAMESPACE`, `MODEL_NAMESPACE`, since P4; `raw`/`ref` already did), because the Python model publisher reads dbt's tables too. On AWS these are Glue databases; a prefix (e.g. `so_marts`) is now just an env value, decide in P7.
- **Prod table data** goes to `s3://LAKE_BUCKET/warehouse/` (`s3_data_dir` in profiles.yml), not the athena-results bucket, whose lifecycle rule would expire it.
- **scoring** (schema `MARTS_NAMESPACE`): `int_prediction_truth` → `fct_prediction_pairs` (pairing, horizon, raw errors; incremental by service day) → `int_station_bias` → `fct_scoreboard_daily` (bias-corrected + raw, winner) · `fct_scoring_coverage` · `fct_schedule_only_predictions` (ghosts). Details in C4 "As built".
- **Tests:** keys, accepted route codes, relationships to `dim_stations`, **source freshness** (replaces a separate freshness DAG), pairing window ≤ 20 s, horizon ≤ 15 min, bias uses only the previous 7 days, cells under 200 pairs flagged

### C6.6 Airflow 3.x (4 DAGs)
| DAG | Schedule (Chicago) | Job |
|---|---|---|
| `gtfs_static_refresh` | 04:00 | Run `processor.gtfs` (processor image): download, content hash, validate, load `ref.*` |
| `nightly_build` | 04:30 | `dbt build`: model for tonight + scoring for yesterday + freshness tests |
| `publish` | after `nightly_build` | Write the model JSON (new `model_version` + pointer) and `stats/*.json` (scoreboard, station list) to S3 serving |
| `iceberg_maintenance` | 06:00 | Compaction + snapshot expiry |

`QueryEngine` → `TrinoEngine` / `AthenaEngine`. All DAGs take a service date (safe backfills).

**As built:**
- **One container**, `airflow` (Airflow 3, Python 3.13), running `airflow standalone` with the LocalExecutor and SQLite: enough for four DAGs that run one after another, about 1 GB, capped at 2 GB so it can't squeeze the stack. `make airflow`, `make test-airflow` (also in CI); UI on `http://localhost:8085`.
- **Tasks run the same commands as the Makefile** (BashOperator), in two virtualenvs (dbt, and the processor's libraries) so their pins never clash with Airflow's.
- **The code is baked into the image, not mounted:** the DAGs, the dbt project and the processor code at one commit, stamped as `DBT_GIT_SHA` (`-dirty` if any of it had uncommitted changes). Every nightly `model_version` names the code that built it, and a half-written DAG can't go live by itself.
- **Settings:** the shared env files minus `CTA_API_KEY` (least privilege), validated at startup (`QUERY_ENGINE` must match `DBT_TARGET`).
- **Schedules:** `CronTriggerTimetable` in Chicago time, `catchup=False`, `max_active_runs=1`, 2 retries. Missed nights are picked up by the next run (dbt reaches back to the last day scored) or a deliberate backfill.
- **Ordered by data, not by clock** (Airflow Assets):
  - `gtfs_static_refresh` ends with a `done` task that marks `so://ref/gtfs` whatever happened, since an old timetable still makes a good model.
  - `nightly_build` (on that Asset): `check_service_date` → `dbt_build` (+ `dbt source freshness` beside it, which can turn the run red but never blocks the model) → `signal` marks `so://marts/nightly` **only for tonight's run**, carrying the `model_version` this run just tested. Backfills never re-point the live model.
  - `publish` (on `so://marts/nightly`): `publish_model --version <tested version>` and `publish_stats`. **Why `--version`:** dbt writes `model.segment_times` *before* its tests run, so a version that failed its tests stays in the table; "newest version" alone could publish it later.
- **Outcome rows:** `processor.mark_run` writes `pipeline_status{component, state, service_date, finished_at, model_version}` conditionally (`service_date <=` the new one), so a backfill never makes health.json report an older build.
- **Backfills** (`service_date` param): `{model_date: D, score_from: D−1}`, excluding the `stats_*` models (they describe "as of yesterday"). Re-running one gives identical rows (pairs = distinct `(source, cta_event_id)`; the model for D replaced, not doubled).
- **Stats files:** dbt computes every number (`int_scored_pairs` is the single definition of a scored pair; the `scoreboard_metrics()` macro the single set of formulas). `models/stats/` rolls them up by grouping sets over period × scope, for the current `DATA_SOURCE` and complete days only, so p90s and medians are real, not averaged averages. `processor.publish_stats` only reads those small tables. A cell under `min_cell_pairs` keeps its counts, but its rates are written as `null`.
- **Publishing refuses:** a model or stats built from uncommitted code (live), a model older than yesterday with `--version` (can't move the live model back in time), stats that include today, and tables from different builds.
- **`iceberg_maintenance`** (06:00): `processor.maintain` compacts then expires snapshots on every Iceberg table (raw, ref, staging, marts, model), through `QueryEngine`:
  - **Trino:** its HTTP API directly (no client library): `optimize`, `expire_snapshots`, `remove_orphan_files`.
  - **Athena:** boto3: `OPTIMIZE … BIN_PACK`, then `VACUUM` with the same retention.
  - Only partitions with new files are rewritten, so the daily cost is about one day of data. First run: `raw.train_positions` 9,668 files → 24 in 19 s, identical rows (checked with time travel and `EXCEPT ALL`).
  - Commit conflicts with the processor are retried; lasting errors (e.g. access denied) fail at once. One failing table doesn't stop the rest.
  - **One writer at a time:** an Airflow pool (1 slot) holds the GTFS load, `dbt build` and maintenance, so a late build and the morning compaction take turns.
- **Service date:** the `service_date` param, or else the run's `run_after` in Chicago time. A future date is refused. Tested around Chicago midnight and on both DST days.

### C6.7 Terraform
```
infra/terraform/
├── modules/data/     # Kinesis cta-events (1 shard), S3 (lake, serving with public read on live/* + stats/* only,
│                     # athena-results + lifecycle), DynamoDB (live_trains w/ TTL, pipeline_status), Glue DBs,
│                     # Athena workgroup (v3, per-query scan limit), Budget
├── modules/compute/  # (stretch) ECR, ECS (ingest, processor), MWAA, S3 + CloudFront for web, IAM, SSM, CloudWatch alarms
└── envs/local | hybrid | prod
```
`make up ENV=dev` applies `envs/local` to Floci, so the Terraform is tested without AWS.

### C6.8 Observability (lean)
JSON logs everywhere · `/healthz` per service · heartbeats in `pipeline_status` → processor writes `live/health.json` → dashboard health panel · CloudWatch alarms in prod (stretch)

## C7. Data contracts
**Kinesis envelope:** `type`, `schema_version`, `event_id`, `emitted_at`, optional `source` (`live` | `replay`: lets the processor and dbt keep replayed/synthetic data out of the real-data run)
- **`TrainPosition` v1:** `polled_at`, `route`, `run_number`, `direction_code`, `destination_stop_id`, `destination_name`, `next_station_id`, `next_stop_id`, `next_station_name`, `predicted_at`, `arrival_at`, `is_approaching`, `is_delayed`, `lat`, `lon`, `heading` · `event_id = sha256(route|run|predicted_at)`
- **`CtaPrediction` v1:** `polled_at`, `station_id`, `stop_id`, `route`, `run_number`, `direction_code`, `destination_name`, `predicted_at`, `arrival_at`, `is_approaching`, `is_scheduled`, `is_delayed`, `is_fault` · `event_id = sha256(station|run|predicted_at|arrival_at)`

**Iceberg `raw.model_predictions` row:** `event_id` (sha of source|route|run|stop_id|made_at), `source`, `made_at`, `reading_at`, `route`, `run_number`, `direction_code`, `station_id`, `stop_id` (platform = which visit), `eta`, `model_version`, `from_station_id`, `from_passed_at`, `written_at`

**Live JSON (serving bucket):**
- `live/trains.json`: `{generated_at, as_of, trains: [{route, run, lat, lon, heading, next_station, next_station_name, destination, is_delayed, reading_at}]}` (trains heard from in the last 5 min)
- `live/boards.json`: `{generated_at, as_of, stations: {<id>: [{route, run, stop_id, destination, cta_eta, so_eta, cta_is_scheduled, cta_is_delayed}]}}`: one row per train **visit** (platform), soonest first. An ETA is null when stale (CTA's > 3 min old, ours > 1 min); a row goes once both are stale, 1 min after every ETA has passed, or when the train passes that station (clearing only the visit due within 5 min of the passage, not a round trip's second visit).
- `live/health.json`: `{generated_at, ingest_last_poll, ingest_state, calls_today, budget, processor_lag_s, model_version, model_built_at, last_nightly_build, last_gtfs_refresh}` (ingest values from its `pipeline_status` row; `last_nightly_build` = `{state: ok|failed, service_date, finished_at, model_version}` and `last_gtfs_refresh` = `{state, service_date, finished_at}` from the rows written by Airflow, or null before the first run)
- All three: `Cache-Control: public, max-age=5`, rewritten every `LIVE_SNAPSHOT_SECONDS` (15). Only trains of `DATA_SOURCE`. Times are UTC ISO-8601 (`Z`). A failed write is logged and retried next time; it never stops processing. `as_of` = the "now" used for freshness, and the time the dashboard should count down from: the wall clock for live (during a backlog old ETAs vanish rather than freeze), the newest poll seen for replay (a recording keeps its original times, so against the wall clock everything would be stale). A CTA poll just after a train passed can't bring that visit back (ghost row guard). **Cost on AWS:** 3 PUTs per 15 s ≈ 520k PUTs/month ≈ $2.60/month, plus the dashboard's GETs; one DynamoDB GetItem per snapshot (negligible).
- `stats/scoreboard.json` (`processor.publish_stats`, nightly; `max-age=300`):
  - Top level: `{format_version: 1, generated_at, source, as_of (last complete service day), model_version, code_version, built_at, thresholds, periods, daily, coverage}`
  - **Provenance** (both files, from dbt's one-row `stats_meta`): `source` (live/replay), `as_of`, `model_version`, `code_version` (git sha), `built_at`. `publish_stats` refuses to write when `source` ≠ `DATA_SOURCE`, when the code is `-dirty`/`nogit` (live, unless `--allow-dirty`), when it isn't the model Airflow just tested (`--version`), or when the `stats_*` tables come from different builds.
  - `thresholds`: `{min_cell_pairs, tie_seconds, leader_tie_seconds, horizon_max_minutes, pairing_window_seconds, truth_wait_minutes, bias_days, min_bias_pairs}`, so the UI's footnotes never hard-code them.
  - `periods`: `{last_7_days|all_time: {window: {from, to}, from, to, overall, by_line: {route: M}, by_horizon: {"0-2": M}, by_line_horizon: {route: {bucket: M}}, by_station: {station_id: M}, by_model_version: {version: M}, by_hour: {"0".."23": M}}}` (`by_hour` added in P6: the Chicago hour CTA's countdown was read; older files lack it). `window` is the range asked for (all time: `from` null); `from`/`to` are the first and last days that had pairs.
  - `daily`: `[{service_date, route ("all" or a line), ...M}]`
  - `coverage`: `{all, by_line: {route: {cta_predictions, paired, scored, unpaired_in_horizon, beyond_horizon, answered_share, schedule_only, ghosts}}}`. `answered_share` is null under `min_cell_pairs` judged countdowns.
  - **M** (one cell):
    - Counts, always shown: `{pairs, enough_pairs, bias_corrected_pairs, so_wins, cta_wins, ties}`
    - **Null unless `enough_pairs`:** `so_win_rate, cta_win_rate, so_mae_s, cta_mae_s` (bias-corrected), `so_mae_raw_s, cta_mae_raw_s, so_p90_s, cta_p90_s, so_median_bias_s, cta_median_bias_s, so_within_1min_rate, cta_within_1min_rate`
- `stats/stations.json`: `{format_version: 1, generated_at, ...provenance, lines: [{route, name, color, text_color}] (from GTFS, so the UI never hard-codes CTA colours), stations: [{station_id, name, lines: [route], lat, lon, accessible, platforms: [{stop_id, label}], last_7_days: {pairs, enough_pairs, so_win_rate, cta_win_rate, so_mae_s, cta_mae_s, leader: so|cta|tie|null}}]}`. Sorted by name. The leader is the lower bias-corrected MAE, a tie within `leader_tie_seconds`; the win rates sit beside it, because a station can lead on one and not the other. Platform labels are unique within a station (tested). `SCORED_STATIONS` is checked in dbt (4xxxx, not empty) and every scored station must appear (tested).

**DynamoDB:** `live_trains` (PK `route`, SK `run_number`; position, `last_passed_station_id`, `last_passed_at`, `last_predicted_at`, `source`; SK is `run_number` for live and `run_number@<source>` otherwise; TTL 24 h = Kinesis retention) · `pipeline_status` (PK `component`)

Schema changes: optional fields only; a breaking change bumps `schema_version`, and both versions are accepted during a migration.

## C8. Environment variables
| Variable | Dev | Hybrid |
|---|---|---|
| `APP_ENV` | `dev` | `hybrid` |
| `AWS_REGION` | `us-east-2` | `us-east-2` |
| `AWS_ENDPOINT_URL` | `http://floci:4566` | *(unset)* |
| `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY` | `test` / `test` | *(unset)* |
| `AWS_PROFILE` | *(unset)* | `cta` |
| `DATA_SOURCE` | `replay` | `live` |
| `CTA_API_KEY` | `.env.dev.local` if live | `.env.hybrid.local` (SSM only in prod) |
| `CTA_API_BASE_URL` | `https://lapi.transitchicago.com/api/1.0` | same |
| `CTA_ROUTES` | `Red,Blue,Brn,G,Org,P,Pink,Y` | same |
| `POSITIONS_POLL_SECONDS` / `ARRIVALS_POLL_SECONDS` | `15` / `60` | same |
| `SCORED_STATIONS` | 20 station IDs (set in P1 from GTFS; see `.env.dev`) | same |
| `CTA_DAILY_CALL_LIMIT` | `100000` | same |
| `REPLAY_PATH` / `REPLAY_SPEED` | `fixtures/recordings` / `10` | — |
| `RECORD_PATH` | empty (off); `data/recordings` for the real-data run | — |
| `DEAD_LETTER_PATH` | `data/deadletter` | same |
| `HEALTH_PORT` | ingest `8081` · processor `8082` | same |
| `CTA_EVENTS_STREAM` | `cta-events` | same |
| `LAKE_BUCKET` / `SERVING_BUCKET` | `so-lake-dev` / `so-serving-dev` | `so-lake-<acct>` / `so-serving-<acct>` |
| `LIVE_TABLE_NAME` / `STATUS_TABLE_NAME` | `live_trains` / `pipeline_status` | same |
| `LIVE_SNAPSHOT_SECONDS` | `15` | same |
| `PREDICTION_HORIZON_MAX_MIN` | `30` (how far ahead the processor predicts; must stay well past scoring's 15 min, C4) | same |
| `MODEL_REFRESH_MINUTES` | `60` | same |
| `CATALOG_TYPE` / `CATALOG_URI` | `rest` / `http://iceberg-rest:8181` | `glue` / — |
| `ICEBERG_NAMESPACE` / `ICEBERG_COMMIT_SECONDS` | `raw` / `60` | same |
| `ICEBERG_SNAPSHOT_RETENTION_DAYS` | `7` | same |
| `REF_NAMESPACE` | `ref` (GTFS tables, P3) | same |
| `STAGING_NAMESPACE` / `MARTS_NAMESPACE` / `MODEL_NAMESPACE` | `staging` / `marts` / `model` (dbt's schemas; dbt and the model publisher both read them, P4) | same |
| `GTFS_STATIC_URL` | `https://www.transitchicago.com/downloads/sch_data/google_transit.zip` | same |
| `QUERY_ENGINE` | `trino` | `athena` |
| `TRINO_HOST` / `TRINO_PORT` | `trino` / `8080` | — |
| `TRINO_CATALOG` | `iceberg` (dbt dev target) | — |
| `ATHENA_WORKGROUP` / `ATHENA_RESULTS_S3` | — | `second-opinion` / `s3://so-athena-results-<acct>/` |
| `DBT_TARGET` | `dev` | `prod` |
| `DATA_BASE_URL` | `http://floci:4566/so-serving-dev` | `https://so-serving-<acct>.s3.us-east-2.amazonaws.com` |
| `MAP_STYLE_URL` | `https://tiles.openfreemap.org/styles/positron` | same (P6: map look + tiles; free, no key) |

## C9. Repo layout
```
second-opinion-cta/
├── services/
│   ├── ingest/       # Go
│   ├── processor/    # Python
│   └── web/          # TypeScript + Vite
├── orchestration/airflow/   # Dockerfile, dags/ (4), include/ (settings, tasks), tests/. QueryEngine is processor/query_engine.py
├── transform/dbt/           # models/{staging,dims,model,scoring}, macros/, tests/, profiles.yml
├── infra/terraform/         # modules/{data,compute}, envs/{local,hybrid,prod}
├── schemas/                 # train_position.v1.json, cta_prediction.v1.json, live_*.json
├── fixtures/recordings/     # replay data (see C12 on CTA terms)
├── scripts/gen_env.py
├── docs/                    # design.md (this file), going-live.md
├── docker-compose.yml       # profiles: (none) = the stack, app = the programs, tools = one-shot containers
├── Makefile
├── README.md
├── .env.example  .env.dev   # .env.dev.local / .env.hybrid gitignored
└── .github/workflows/       # ci.yml, e2e.yml
```

## C10. Testing and CI
**`ci.yml`** (every push): Go fmt/vet/golangci-lint/`test -race` · Python ruff/mypy/pytest · web eslint/tsc/vitest/`vite build` · `dbt parse` both targets · Terraform fmt/validate/tflint

**`e2e.yml`** (pull requests, or by hand): runs `make demo` (stack up + config check → two synthetic days, dated 2 days ago and yesterday → day 1 replayed → a model dated day 2 built from day 1 only → published → day 2 replayed and predicted → scored by `dbt build`, every test → stats published → dashboard), then checks: raw rows, passages, model predictions, head-to-head pairs on day 2, no duplicate pairs, no model dated after the day it predicted, no predictions on day 1, `stats/scoreboard.json` covers day 2, live files under 2 min old. Then `make clean`.

## C11. Build phases

Built in this order, a thin end-to-end slice first, each phase reviewed and tested before the next:

| Phase | What |
|---|---|
| P0 Foundations | Repo, Docker Compose stack (Floci, Iceberg REST, Trino), Terraform `modules/data` applied to Floci, config system, CI |
| P1 Ingest | Go collector: CTA → Kinesis, budget guard, replay, synthetic generator, dead letters |
| P2 Processor | Python: Kinesis → Iceberg + DynamoDB + live JSON, passage detection |
| P3 dbt | Staging, dims, GTFS timetable, scoring (C4) |
| P4 Model | Segment-time model (C5), published as JSON, predictions in the processor |
| P5 Airflow | Nightly build, publish, timetable refresh, Iceberg maintenance |
| P6 Dashboard | TypeScript + Vite: live map, station boards, scoreboard, health |
| P7 Hybrid-ready | Config checker, hybrid Terraform, `docs/going-live.md`, end-to-end CI |
| P8 Results | README, results, `make demo` |

## C12. Risks and things to verify
| Item | Action |
|---|---|
| CTA license terms on storing data, publishing derived stats and committing recordings | **Read 2026-12-08.** Caching is allowed (III.2); no implied CTA affiliation (III.1); public redistribution of raw responses isn't addressed, so **decided: commit a synthetic replay generator; real recordings stay local (gitignored).** Dashboard shows "Data provided by CTA · not affiliated with CTA". |
| Local data must survive 3–4 weeks of collection | **Tested in P1.** S3 + DynamoDB in Floci `wal` mode and the catalog's SQLite file on a volume all survive `docker kill`. Kinesis stays in memory, because Floci's persisted Kinesis slows as the stream grows (80-record put: 30 ms empty → 2.9 s at 26k records), which would stall the run. Soak-tested: 1.5M records in memory, puts stayed flat (~275 ms incl. CLI start), memory ~0.8 KB/record (~1 GB for a day; Floci expires records past 24 h retention). A Floci restart loses the 24 h buffer and the stream; `make up` recreates it and `make redrive` re-sends dead letters. Fallback: run collection in hybrid mode (real Kinesis ≈ $11/month). |
| Dashboard reading the serving bucket | Dev: confirm Floci serves the `live/` and `stats/` files to the Vite forwarder. Hybrid: public read on those two prefixes only (the data is public anyway); everything else stays private. Fallback for dev: the processor also writes the files to a shared Docker volume. |
| Multi-route Locations requests | Test with the real key; fall back to 1 call per line (46,080/day; the total stays under 100K) |
| Multi-station Arrivals (`mapid` repeated) and CTA timestamp format | **Confirmed live 2026-12-09:** 4 repeated `mapid`s return all 4 stations; timestamps are `2006-01-02T15:04:05` (Chicago, no offset). Parser still accepts both formats. |
| CTA resets the daily count at Chicago midnight | Assumed (the docs say "midnight"); the budget guard rolls over then. Unverified. |
| Passage timing resolution (±7.5 s) and dwell bias | Documented in C4; bias correction from the previous 7 days |
| CTA is a strong baseline (claims ±1 min) | Fine: report where each wins; v2 is the upgrade path |
| Floci is young | Pin a version; fallback `kinesis-mock` + `amazon/dynamodb-local` + Chainguard MinIO (no code changes) |
| Trino vs Athena SQL differences | Shared SQL; `adapter.dispatch`; `dbt parse` both targets in CI. Parsing never runs SQL, so **in P7 run a real `dbt build --target prod --select +model_segment_times`**: unverified whether Athena v3 can write `timestamp(6) with time zone` (`built_at`) into an Iceberg table and handle `at time zone` on the raw timestamptz columns. Fallback: `built_at` as `timestamp(6)` in UTC. |
| Docker memory | 12 GB+. **Trino's heap is fixed at 5 GB** (`infra/local/trino/etc/jvm.config`): the image default (80% of visible RAM) got Trino killed mid-build on 2026-12-10, and a 3 GB heap (in an 8 GB Docker) ran out once the lake held several full days. With a fixed heap, a too-big query fails with an error instead. |
| GTFS URL, map tile terms | **GTFS verified 2026-12-09** (51 MB zip; rail `route_id`s = Train Tracker codes; all 129 live station IDs seen so far exist in GTFS). **Map tiles verified 2026-12-16:** OpenFreeMap public instance, free (commercial use too), no registration/key, no view or request limits; attribution (OpenFreeMap, © OpenMapTiles, Data from OpenStreetMap) is added automatically by MapLibre. Service is as-is and may end without notice: `MAP_STYLE_URL` swaps it |

# Second Opinion

**A live head-to-head between my own train arrival model and the CTA's Train Tracker countdown, both scored
against when Chicago's L trains actually arrived.**

![Live map: every L train, refreshed every 15 seconds](docs/img/live.gif)

A Go collector reads every L train's position every 15 seconds, and the CTA's countdowns at 20 stations every minute. A
Python processor works out from the positions when each train *actually* passed each station, and makes its
own prediction at the same moment the CTA makes one. Each night, SQL (dbt) pairs the two predictions with the real
arrival, decides who was closer, and rebuilds the model from past days only. A small TypeScript dashboard
shows the live map, both countdowns side by side, and the running score.

## First results (real data, one evening)

The real-data run started on Dec 9, 2026. Collection then stopped from Dec 11 to 16 (Docker was off), so those days
were never recorded, and the first scored day is the evening of **Dec 10 (5–11 pm)**: **23,128 head-to-head pairs** at
19 of the 20 stations, on 7 lines (Yellow had no pairs).

| | Second Opinion | CTA |
|---|---|---|
| Closer to the real arrival | **44.6%** of pairs | **45.3%** (ties 10.1%) |
| Average error | 54 s | 53 s |
| Within ±1 minute | 67.9% | 69.0% |
| Typical lean (median) | predicts 7 s too late | predicts 10 s too late |

**Dead even overall, but not line by line.** A model that knows only how long each stretch of track usually
takes, by hour and day type, wins clearly on three lines and loses on the other four:

| Line | Pairs | We were closer | CTA closer | Avg error (ours / CTA) |
|---|---|---|---|---|
| Pink | 1,756 | **62.6%** | 28.1% | 32 s / 54 s |
| Green | 2,845 | **55.1%** | 35.5% | 53 s / 67 s |
| Orange | 2,393 | **54.2%** | 33.2% | 41 s / 56 s |
| Blue | 4,063 | 42.5% | **48.5%** | 63 s / 54 s |
| Red | 8,049 | 39.3% | **50.2%** | 55 s / 48 s |
| Purple | 1,031 | 39.2% | **50.6%** | 75 s / 66 s |
| Brown | 2,991 | 35.2% | **55.1%** | 56 s / 46 s |

On Pink and Orange the CTA's typical countdown said 35–40 s later than the train came; ours was within about 12 s. By horizon,
we're slightly ahead up to 10 minutes out and behind at 10–15 minutes, where the CTA knows things about the
line ahead that a timetable-of-averages can't.

**Honest caveats.** One evening is one evening. Only 19% of the CTA's countdowns within 15 minutes could be scored:
the rest had no prediction of ours from the same moment, so the comparison is on
that subset (the share is published with the scores). Bias correction (calibrating each station from its last 7 days) had
no history to use yet. The CTA's claim that its countdowns are right "within ±1 minute on average" held
(53 s average error). The numbers refresh every night on the dashboard's scoreboard as the run continues.

![Scoreboard](docs/img/scoreboard.png)

## Try it (about 15 minutes, Docker only)

No CTA key, no AWS account. It replays two synthetic days through the real pipeline:

```bash
git clone https://github.com/YousefHabeeb21/second-opinion && cd second-opinion
make demo
```

Then open http://localhost:3000/#/scoreboard. What `make demo` does:
1. Starts the stack (Docker Compose) and checks every setting and connection.
2. Generates two synthetic days.
3. Replays day 1 into the stream; the processor writes it to the lake.
4. Loads the CTA's timetable and builds a model **dated day 2 from day 1 only**.
5. Replays day 2; the processor predicts with that model.
6. Scores day 2 and publishes the dashboard's files.

The same command runs in CI on every pull request, followed by checks: pairs exist, no duplicates, no look-ahead.

To collect real data, put a [CTA API key](https://www.transitchicago.com/developers/) in `.env.dev.local`
(`CTA_API_KEY=…`, `DATA_SOURCE=live`) and run `make up ingest processor airflow web`. `make help` lists every target.

## How it works

```mermaid
flowchart LR
  CTA[CTA Train Tracker API] -->|every 15 s| ING[ingest · Go]
  ING --> K[(Kinesis)]
  K --> PROC[processor · Python]
  PROC --> LAKE[(Iceberg lake)]
  PROC --> DDB[(DynamoDB<br/>train state)]
  PROC -->|live/*.json| SB[(serving bucket)]
  AF[Airflow · nightly] --> DBT[dbt · SQL]
  DBT <--> LAKE
  AF -->|model + stats/*.json| SB
  SB -->|model file| PROC
  SB --> WEB[dashboard · TypeScript]
```

| Part | Language | Job |
|---|---|---|
| `services/ingest` | Go | The always-on collector. Polls the CTA within a hard daily call budget, puts every response on a Kinesis stream, keeps a dead-letter file it can re-send. |
| `services/processor` | Python | Reads the stream; writes raw tables to Iceberg; tracks each train in DynamoDB; detects station passages (the "truth"); makes our predictions; writes the live JSON every 15 s. |
| `transform/dbt` | SQL | All business logic: the model (segment travel times by hour and day type), pairing, scoring, bias correction, every number on the scoreboard. Tested by dbt tests and unit tests. |
| `orchestration/airflow` | Python | Four nightly jobs: timetable refresh → dbt build → publish model + stats, plus Iceberg maintenance. Chained by data, not by clock. |
| `services/web` | TypeScript | Vite, no framework. Reads static JSON files only: no API server. |
| `infra/terraform` | HCL | Every AWS resource: applied to Floci locally, and ready to apply to a real account (hybrid mode). |

**The same code runs locally and on AWS.** Locally, Floci (an AWS emulator) stands in for AWS,
with an Iceberg REST catalog and Trino. On AWS, it uses Glue and Athena. Only the settings file differs, and the
code branches in just two places (the catalog and query-engine factories). `make config-check` proves a settings file before
anything runs, and [`docs/going-live.md`](docs/going-live.md) is the step-by-step move to a real account.

## What makes the scoring fair

- **Same moment, same question.** Our prediction is paired with the CTA's only if it was made at or before the
  CTA's poll, and at most 20 s earlier.
- **One truth for both.** The truth is when the train passed the station, detected from positions, not either
  predictor's claim.
- **No look-ahead.** A model dated day D learns only from days before D. The processor refuses a newer model, and
  a dbt test fails the build if any scored prediction used one.
- **Fixed rules.** Horizons are 0–15 minutes in four buckets; a ±5 s difference is a tie; a cell needs 200 pairs before
  it shows a winner; bias correction uses only the 7 days before.
- **Nothing hidden.** Coverage is published too: what share of the CTA's predictions could be paired, and how many
  "ghost" predictions were for trains that never came.

Full method: [`docs/design.md` C4](docs/design.md#c4-scoring-method-the-heart-of-the-project). The model:
[C5](docs/design.md#c5-the-model). Why each technology, and the simpler option it beat:
[C1](docs/design.md#c1-technology-decisions-why-this-and-why-not-something-simpler).

## Engineering notes

- **Safe to kill at any moment.** The processor commits Kinesis checkpoints only after Iceberg and DynamoDB have the
  data. After the Dec 11–16 stop, `make up && make redrive` re-sent all 837 records that had been in flight; none were lost.
- **The CTA's limit is enforced in code.** The budget guard plans the day's calls and refuses to start above 90% of the
  daily limit.
- **Tests at every layer.** Go (race detector), Python (pytest, mypy strict), dbt (data and unit tests), Airflow DAG
  tests, Vitest, Terraform validate + tflint, a config checker, a secrets scan, and the end-to-end `make demo` in
  CI.
- **Lean.** Three programs, no API server, no frontend framework. The dashboard reads static files, so it can be
  hosted from a bucket.

## Repo map

```
services/ingest      Go collector (+ replay, synthetic generator)
services/processor   Python stream processor, model/stats publishers
services/web         TypeScript dashboard
transform/dbt        SQL: model, scoring, stats
orchestration/airflow  nightly DAGs
infra/terraform      modules/data; envs/local (Floci), envs/hybrid (real AWS)
docs/                design.md, going-live.md
```

---

Data provided by the Chicago Transit Authority. This project is not affiliated with or endorsed by the CTA.
Map © OpenMapTiles, data from OpenStreetMap.

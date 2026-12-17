# envs/hybrid

The data services (Kinesis, S3, DynamoDB, Glue, Athena, a cost alarm) in a **real AWS account**. The three
programs keep running in Docker on your laptop. Full steps: `docs/going-live.md`.

```
cp budget.secret.tfvars.example budget.secret.tfvars   # your email for the cost alarm
make aws-data-plan       # what would be created (creates nothing)
make aws-data-apply      # creates it, after you type the account id
make env-hybrid          # writes .env.hybrid from the outputs
make aws-destroy         # removes everything (type the account id again)
```

Nothing in CI or in any other make target applies this.

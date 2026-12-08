# envs/local

Builds the `modules/data` resources inside Floci. Values come from `.env.dev` as `TF_VAR_*`, so names live in one place.
State is kept in this folder (gitignored) and is wiped by `make clean` together with Floci's data.

```bash
make tf-local          # init + apply against Floci
make tf ARGS="plan"    # any terraform command, run in the container
```

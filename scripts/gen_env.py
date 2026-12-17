#!/usr/bin/env python3
"""Second Opinion's config tool (docs/design.md B3). Standard library only, so it runs anywhere Python 3.11+ does.

Two jobs:

  check     Read .env.<env> (+ .env.<env>.local, which wins, as in Docker Compose) and refuse anything wrong:
            a missing or unknown setting, a value of the wrong kind, settings that contradict each other
            (e.g. QUERY_ENGINE=athena with DBT_TARGET=dev), or a secret in a committed file. Prints the
            resolved config with secrets masked. `make config-check` runs this, then tests each connection.

  hybrid    Write .env.hybrid from Terraform's outputs (`terraform output -json`) plus .env.dev for everything
            that's the same in both modes. `make env-hybrid` runs this after `make aws-data-apply`.

.env.example is the list of every setting. A new setting goes there first (B3 "Adding a setting"); this tool then
refuses any env file that lacks it, so nothing gets forgotten when going to AWS.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SECRETS = {"CTA_API_KEY", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"}
COMMITTED = {"example", "dev"}  # .env.example and .env.dev are on GitHub: no secrets in them, ever


# ── Reading env files ───────────────────────────────────────────────────────────────────────────────────────
def parse(text: str) -> dict[str, str]:
    """KEY=value lines. A '#' after whitespace starts a comment; blank lines and full-line comments are skipped."""
    out: dict[str, str] = {}
    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        m = re.match(r"^([A-Z][A-Z0-9_]*)=(.*)$", line)
        if not m:
            raise ValueError(f"line {n}: not KEY=value: {raw!r}")
        rest = m.group(2).strip()
        quoted = re.match(r"""^(["'])(.*?)\1(\s+#.*)?$""", rest)  # "x # y" keeps its '#'
        if quoted:
            out[m.group(1)] = quoted.group(2)
        else:  # "KEY=   # note" is an empty value; "KEY=a # note" is "a"; "#" inside a URL stays
            out[m.group(1)] = "" if rest.startswith("#") else re.split(r"\s+#", rest, maxsplit=1)[0].strip()
    return out


def read(path: Path) -> dict[str, str]:
    return parse(path.read_text()) if path.exists() else {}


# ── Checking ────────────────────────────────────────────────────────────────────────────────────────────────
ENUMS = {
    "APP_ENV": {"dev", "hybrid", "prod"},
    "DATA_SOURCE": {"live", "replay"},
    "CATALOG_TYPE": {"rest", "glue"},
    "QUERY_ENGINE": {"trino", "athena"},
    "DBT_TARGET": {"dev", "prod"},
}
# whole numbers: (min, max)
INTS = {
    "POSITIONS_POLL_SECONDS": (5, 300),
    "ARRIVALS_POLL_SECONDS": (15, 600),
    "CTA_DAILY_CALL_LIMIT": (1, 1_000_000),
    "REPLAY_SPEED": (1, 1000),
    "HEALTH_PORT": (1, 65535),
    "LIVE_SNAPSHOT_SECONDS": (5, 300),
    "PREDICTION_HORIZON_MAX_MIN": (20, 120),  # must stay past scoring's 15 min (see .env.example)
    "MODEL_REFRESH_MINUTES": (1, 1440),
    "ICEBERG_COMMIT_SECONDS": (5, 3600),
    "ICEBERG_SNAPSHOT_RETENTION_DAYS": (7, 90),  # Trino refuses under 7
    "TRINO_PORT": (1, 65535),
}
URLS = {"CTA_API_BASE_URL", "GTFS_STATIC_URL", "DATA_BASE_URL", "MAP_STYLE_URL"}
NAMES = {  # AWS / Iceberg names: lowercase-ish, no spaces
    "CTA_EVENTS_STREAM": r"[A-Za-z0-9_.-]{1,128}",
    "LAKE_BUCKET": r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]",
    "SERVING_BUCKET": r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]",
    "LIVE_TABLE_NAME": r"[A-Za-z0-9_.-]{3,255}",
    "STATUS_TABLE_NAME": r"[A-Za-z0-9_.-]{3,255}",
    "ICEBERG_NAMESPACE": r"[a-z_][a-z0-9_]*",
    "REF_NAMESPACE": r"[a-z_][a-z0-9_]*",
    "STAGING_NAMESPACE": r"[a-z_][a-z0-9_]*",
    "MARTS_NAMESPACE": r"[a-z_][a-z0-9_]*",
    "MODEL_NAMESPACE": r"[a-z_][a-z0-9_]*",
}


def check(env: str, values: dict[str, str], example: dict[str, str], committed: dict[str, dict[str, str]]) -> list[str]:
    """Every problem with this env's resolved settings, as plain sentences. Empty = good."""
    errors: list[str] = []
    v = values

    missing = [k for k, ex in example.items() if k not in v and ex != ""]
    if missing:
        errors.append(f"missing (add to .env.{env}): {', '.join(missing)}")
    unknown = sorted(set(v) - set(example))
    if unknown:
        errors.append(f"not in .env.example (add it there first, docs/design.md B3): {', '.join(unknown)}")

    for name, files in committed.items():
        for key in SECRETS:
            # Floci's dummy credentials ("test") are the one allowed value: they open nothing real.
            if files.get(key) and not (key.startswith("AWS_") and files[key] == "test"):
                errors.append(f"{key} has a value in committed file .env.{name}: move it to .env.<env>.local")

    for key, allowed in ENUMS.items():
        if v.get(key) not in allowed:
            errors.append(f"{key} must be one of {sorted(allowed)}, got {v.get(key)!r}")
    if v.get("APP_ENV") in ENUMS["APP_ENV"] and v.get("APP_ENV") != env:
        errors.append(f"APP_ENV is {v.get('APP_ENV')!r} in the {env} files")

    for key, (lo, hi) in INTS.items():
        raw = v.get(key, "")
        if not re.fullmatch(r"\d+", raw) or not lo <= int(raw) <= hi:
            errors.append(f"{key} must be a whole number from {lo} to {hi}, got {raw!r}")
    for key in URLS:
        if not re.fullmatch(r"https?://\S+", v.get(key, "")):
            errors.append(f"{key} must be an http(s) URL, got {v.get(key)!r}")
    for key, pattern in NAMES.items():
        if not re.fullmatch(pattern, v.get(key, "")):
            errors.append(f"{key} is not a valid name: {v.get(key)!r}")

    stations = [s.strip() for s in v.get("SCORED_STATIONS", "").split(",") if s.strip()]
    if not stations or any(not re.fullmatch(r"4\d{4}", s) for s in stations):
        errors.append("SCORED_STATIONS must be a comma-separated list of CTA station ids (4xxxx)")
    elif len(set(stations)) != len(stations):
        errors.append("SCORED_STATIONS lists a station twice")
    if not re.fullmatch(r"[A-Za-z]+(,[A-Za-z]+)*", v.get("CTA_ROUTES", "")):
        errors.append("CTA_ROUTES must be a comma-separated list like Red,Blue,Brn")

    # The two code switches must agree with each other and with dbt (docs/design.md B3).
    engine, catalog, target = v.get("QUERY_ENGINE"), v.get("CATALOG_TYPE"), v.get("DBT_TARGET")
    if (engine, target) not in {("trino", "dev"), ("athena", "prod")}:
        errors.append(f"QUERY_ENGINE={engine} needs DBT_TARGET={'dev' if engine == 'trino' else 'prod'} (got {target})")
    if (catalog, engine) not in {("rest", "trino"), ("glue", "athena")}:
        errors.append(f"CATALOG_TYPE={catalog} doesn't go with QUERY_ENGINE={engine} (rest+trino locally, glue+athena on AWS)")
    if catalog == "rest" and not re.fullmatch(r"https?://\S+", v.get("CATALOG_URI", "")):
        errors.append("CATALOG_TYPE=rest needs CATALOG_URI (the Iceberg REST catalog's address)")
    if engine == "athena":
        if not v.get("ATHENA_WORKGROUP"):
            errors.append("QUERY_ENGINE=athena needs ATHENA_WORKGROUP")
        if not v.get("ATHENA_RESULTS_S3", "").startswith("s3://"):
            errors.append("QUERY_ENGINE=athena needs ATHENA_RESULTS_S3=s3://...")

    # Where AWS calls go. dev must point at Floci; anything else must NOT (an endpoint means "not real AWS").
    endpoint = v.get("AWS_ENDPOINT_URL", "")
    if env == "dev":
        if not endpoint:
            errors.append("dev needs AWS_ENDPOINT_URL (Floci); empty would mean real AWS")
    else:
        if endpoint:
            errors.append(f"{env} must not set AWS_ENDPOINT_URL (that redirects AWS calls away from real AWS)")
        if v.get("AWS_ACCESS_KEY_ID") or v.get("AWS_SECRET_ACCESS_KEY"):
            errors.append(f"{env} must not hold AWS keys: sign in with AWS_PROFILE (aws sso login) instead")
        if env == "hybrid" and not v.get("AWS_PROFILE"):
            errors.append("hybrid needs AWS_PROFILE (your SSO profile, e.g. cta)")

    if v.get("DATA_SOURCE") == "live" and not v.get("CTA_API_KEY"):
        errors.append(f"DATA_SOURCE=live needs CTA_API_KEY in .env.{env}.local")
    return errors


def mask(key: str, value: str) -> str:
    if key in SECRETS and value:
        return value[:2] + "***" + (value[-2:] if len(value) > 6 else "")
    return value


def load(env: str, root: Path = ROOT) -> tuple[dict[str, str], dict[str, str], dict[str, dict[str, str]]]:
    example = read(root / ".env.example")
    values = {**read(root / f".env.{env}"), **read(root / f".env.{env}.local")}
    committed = {name: read(root / f".env.{name}") for name in COMMITTED}
    return values, example, committed


def cmd_check(args: argparse.Namespace) -> int:
    path = ROOT / f".env.{args.env}"
    if not path.exists():
        print(f"[config] .env.{args.env} doesn't exist" + (" (make env-hybrid writes it)" if args.env == "hybrid" else ""))
        return 2
    values, example, committed = load(args.env)
    errors = check(args.env, values, example, committed)
    if not args.quiet:
        width = max(map(len, values)) if values else 0
        for key in sorted(values):
            print(f"  {key:<{width}} = {mask(key, values[key])}")
    if errors:
        print(f"[config] .env.{args.env}: {len(errors)} problem(s):")
        for e in errors:
            print(f"  ✗ {e}")
        return 1
    print(f"[config] .env.{args.env}: {len(values)} settings OK (secrets masked)")
    return 0


# ── The serving bucket's privacy rule ───────────────────────────────────────────────────────────────────────
def public_reads(policy: dict, bucket: str) -> list[str]:
    """Problems with the serving bucket's policy: anonymous users may GetObject on exactly live/* and stats/*."""
    def as_list(x: object) -> list:
        return x if isinstance(x, list) else [x]

    public = [
        s for s in policy.get("Statement", [])
        if s.get("Effect") == "Allow" and s.get("Principal") in ("*", {"AWS": "*"}, {"AWS": ["*"]})
    ]  # fmt: skip
    if not public:
        return ["no public read at all: the dashboard can't load live/ or stats/"]
    actions = sorted({a for s in public for a in as_list(s.get("Action", []))})
    resources = sorted(r for s in public for r in as_list(s.get("Resource", [])))
    want = sorted(f"arn:aws:s3:::{bucket}/{p}*" for p in ("live/", "stats/"))
    problems = []
    if actions != ["s3:GetObject"]:
        problems.append(f"anonymous users may {actions} (only s3:GetObject is allowed)")
    if resources != want:
        problems.append(f"public resources are {resources} (want exactly {want})")
    return problems


def cmd_policy(args: argparse.Namespace) -> int:
    values, _, _ = load(args.env)
    bucket = values.get("SERVING_BUCKET", "")
    try:
        policy = json.loads(Path(args.file).read_text() or "{}")
    except (OSError, json.JSONDecodeError) as e:
        print(f"  ✗ can't read the serving bucket policy ({e})")
        return 1
    problems = public_reads(policy, bucket)
    for p in problems:
        print(f"  ✗ serving bucket {bucket}: {p}")
    if not problems:
        print(f"  ✓ serving bucket {bucket}: public read on live/ and stats/ only")
    return 1 if problems else 0


# ── Generating .env.hybrid ──────────────────────────────────────────────────────────────────────────────────
def hybrid_values(dev: dict[str, str], outputs: dict[str, str], profile: str) -> dict[str, str]:
    """Hybrid = dev's settings, with what B3's table says changes. Names come from Terraform, never typed by hand."""
    v = dict(dev)
    v.update(
        {
            "APP_ENV": "hybrid",
            "AWS_REGION": outputs["region"],
            "AWS_ENDPOINT_URL": "",  # unset = real AWS: the SDKs need no other change
            "AWS_ACCESS_KEY_ID": "",
            "AWS_SECRET_ACCESS_KEY": "",
            "AWS_PROFILE": profile,
            "DATA_SOURCE": "live",
            "CATALOG_TYPE": "glue",
            "CATALOG_URI": "",
            "QUERY_ENGINE": "athena",
            "DBT_TARGET": "prod",
            "CTA_EVENTS_STREAM": outputs["stream_name"],
            "LAKE_BUCKET": outputs["lake_bucket"],
            "SERVING_BUCKET": outputs["serving_bucket"],
            "LIVE_TABLE_NAME": outputs["live_table_name"],
            "STATUS_TABLE_NAME": outputs["status_table_name"],
            "ATHENA_WORKGROUP": outputs["athena_workgroup"],
            "ATHENA_RESULTS_S3": outputs["athena_results_s3"],
            "DATA_BASE_URL": outputs["serving_base_url"],
        }
    )
    v.pop("CTA_API_KEY", None)  # secrets go in .env.hybrid.local, never in a generated file
    return v


def cmd_hybrid(args: argparse.Namespace) -> int:
    raw = json.loads(Path(args.tf_output).read_text())
    outputs = {k: o["value"] for k, o in raw.items() if isinstance(o, dict) and "value" in o}
    needed = ["region", "stream_name", "lake_bucket", "serving_bucket", "live_table_name", "status_table_name",
              "athena_workgroup", "athena_results_s3", "serving_base_url"]  # fmt: skip
    missing = [k for k in needed if not outputs.get(k)]
    if missing:
        print(f"[config] Terraform outputs missing {missing}: has `make aws-data-apply` run?")
        return 1
    example = read(ROOT / ".env.example")
    values = hybrid_values(read(ROOT / ".env.dev"), outputs, args.profile)
    stamp = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    lines = [
        f"# Generated by scripts/gen_env.py (make env-hybrid) from Terraform outputs, {stamp}.",
        "# Don't edit: re-run make env-hybrid. Your CTA key goes in .env.hybrid.local (gitignored).",
    ]
    # Empty AWS_* settings are left out, not written as "KEY=": unset is what tells every SDK "real AWS".
    unset = {"AWS_ENDPOINT_URL", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"}
    lines += [f"{k}={values[k]}" for k in example if k in values and not (k in unset and values[k] == "")]  # .env.example order
    (ROOT / ".env.hybrid").write_text("\n".join(lines) + "\n")
    print(f"[config] wrote .env.hybrid ({len(values)} settings). Next: make config-check ENV=hybrid")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check", help="validate .env.<env> (+ .local)")
    c.add_argument("--env", default="dev", choices=sorted(ENUMS["APP_ENV"]))
    c.add_argument("--quiet", action="store_true", help="only print problems")
    c.set_defaults(func=cmd_check)
    h = sub.add_parser("hybrid", help="write .env.hybrid from `terraform output -json`")
    h.add_argument("--tf-output", required=True, help="file holding `terraform output -json` of envs/hybrid")
    h.add_argument("--profile", required=True, help="your AWS SSO profile (AWS_PROFILE)")
    h.set_defaults(func=cmd_hybrid)
    pol = sub.add_parser("policy", help="check a saved serving-bucket policy (make config-check)")
    pol.add_argument("--env", default="dev", choices=sorted(ENUMS["APP_ENV"]))
    pol.add_argument("file", help="the policy JSON (aws s3api get-bucket-policy --query Policy --output text)")
    pol.set_defaults(func=cmd_policy)
    args = p.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())

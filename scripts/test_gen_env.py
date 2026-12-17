"""Tests for scripts/gen_env.py (standard library only: python -m unittest scripts/test_gen_env.py)."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import gen_env  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
EXAMPLE = gen_env.read(ROOT / ".env.example")
DEV = gen_env.read(ROOT / ".env.dev")
OUTPUTS = {
    "region": "us-east-2",
    "stream_name": "cta-events",
    "lake_bucket": "so-lake-111122223333",
    "serving_bucket": "so-serving-111122223333",
    "live_table_name": "live_trains",
    "status_table_name": "pipeline_status",
    "athena_workgroup": "second-opinion",
    "athena_results_s3": "s3://so-athena-results-111122223333/",
    "serving_base_url": "https://so-serving-111122223333.s3.us-east-2.amazonaws.com",
}
CLEAN = {"example": {}, "dev": {}}


def errors(env: str, values: dict[str, str]) -> list[str]:
    return gen_env.check(env, values, EXAMPLE, CLEAN)


class Parse(unittest.TestCase):
    def test_comments_quotes_and_empty_values(self) -> None:
        got = gen_env.parse('# top\nA=1   # note\nB=\nC="x # y"\nD=http://h/#frag\nE=    # only a note\n')
        self.assertEqual(got, {"A": "1", "B": "", "C": "x # y", "D": "http://h/#frag", "E": ""})

    def test_rejects_junk(self) -> None:
        with self.assertRaises(ValueError):
            gen_env.parse("not a setting\n")


class CheckDev(unittest.TestCase):
    def test_committed_dev_file_is_valid(self) -> None:
        self.assertEqual(errors("dev", DEV), [])

    def test_missing_and_unknown_settings(self) -> None:
        v = {k: x for k, x in DEV.items() if k != "LAKE_BUCKET"} | {"NEW_THING": "1"}
        e = " | ".join(errors("dev", v))
        self.assertIn("missing (add to .env.dev): LAKE_BUCKET", e)
        self.assertIn("not in .env.example", e)

    def test_dev_must_point_at_floci(self) -> None:
        self.assertTrue(any("AWS_ENDPOINT_URL" in e for e in errors("dev", DEV | {"AWS_ENDPOINT_URL": ""})))

    def test_switches_must_agree(self) -> None:
        e = " | ".join(errors("dev", DEV | {"QUERY_ENGINE": "athena"}))
        self.assertIn("DBT_TARGET=prod", e)
        self.assertIn("CATALOG_TYPE=rest doesn't go with QUERY_ENGINE=athena", e)
        self.assertIn("ATHENA_WORKGROUP", e)

    def test_ranges(self) -> None:
        e = " | ".join(errors("dev", DEV | {"PREDICTION_HORIZON_MAX_MIN": "15", "ICEBERG_SNAPSHOT_RETENTION_DAYS": "3"}))
        self.assertIn("PREDICTION_HORIZON_MAX_MIN", e)
        self.assertIn("ICEBERG_SNAPSHOT_RETENTION_DAYS", e)

    def test_stations(self) -> None:
        self.assertTrue(any("SCORED_STATIONS" in e for e in errors("dev", DEV | {"SCORED_STATIONS": "40380,123"})))
        self.assertTrue(any("twice" in e for e in errors("dev", DEV | {"SCORED_STATIONS": "40380,40380"})))

    def test_live_needs_a_key(self) -> None:
        self.assertTrue(any("CTA_API_KEY" in e for e in errors("dev", DEV | {"DATA_SOURCE": "live"})))
        self.assertEqual(errors("dev", DEV | {"DATA_SOURCE": "live", "CTA_API_KEY": "k" * 20}), [])

    def test_secret_in_a_committed_file(self) -> None:
        e = gen_env.check("dev", DEV, EXAMPLE, {"example": {}, "dev": {"CTA_API_KEY": "abc"}})
        self.assertTrue(any("committed file .env.dev" in x for x in e))
        # Floci's dummy AWS key is allowed
        self.assertEqual(gen_env.check("dev", DEV, EXAMPLE, {"example": {}, "dev": {"AWS_SECRET_ACCESS_KEY": "test"}}), [])

    def test_mask(self) -> None:
        self.assertEqual(gen_env.mask("CTA_API_KEY", "abcdef123456"), "ab***56")
        self.assertEqual(gen_env.mask("LAKE_BUCKET", "so-lake-dev"), "so-lake-dev")


class Privacy(unittest.TestCase):
    B = "so-serving-dev"

    def stmt(self, resources: list[str], action: object = "s3:GetObject", principal: object = "*") -> dict:
        return {"Statement": [{"Effect": "Allow", "Principal": principal, "Action": action, "Resource": resources}]}

    def test_exactly_live_and_stats(self) -> None:
        good = self.stmt([f"arn:aws:s3:::{self.B}/stats/*", f"arn:aws:s3:::{self.B}/live/*"])
        self.assertEqual(gen_env.public_reads(good, self.B), [])

    def test_too_open_or_wrong_action_or_none(self) -> None:
        whole = self.stmt([f"arn:aws:s3:::{self.B}/*"])
        self.assertTrue(gen_env.public_reads(whole, self.B))
        listing = self.stmt([f"arn:aws:s3:::{self.B}/live/*", f"arn:aws:s3:::{self.B}/stats/*"], ["s3:GetObject", "s3:ListBucket"])
        self.assertTrue(any("only s3:GetObject" in p for p in gen_env.public_reads(listing, self.B)))
        self.assertTrue(gen_env.public_reads({}, self.B))


class Hybrid(unittest.TestCase):
    def test_generated_hybrid_is_valid_once_the_key_is_added(self) -> None:
        v = gen_env.hybrid_values(DEV | {"CTA_API_KEY": "secret"}, OUTPUTS, "cta")
        self.assertNotIn("CTA_API_KEY", v)  # never written to the generated file
        self.assertEqual(errors("hybrid", v | {"CTA_API_KEY": "k" * 20}), [])
        self.assertEqual(v["AWS_ENDPOINT_URL"], "")
        self.assertEqual((v["QUERY_ENGINE"], v["CATALOG_TYPE"], v["DBT_TARGET"]), ("athena", "glue", "prod"))
        self.assertEqual(v["SCORED_STATIONS"], DEV["SCORED_STATIONS"])  # unchanged between modes

    def test_hybrid_refuses_floci_and_static_keys(self) -> None:
        v = gen_env.hybrid_values(DEV, OUTPUTS, "cta") | {"CTA_API_KEY": "k" * 20}
        e = " | ".join(errors("hybrid", v | {"AWS_ENDPOINT_URL": "http://floci:4566", "AWS_ACCESS_KEY_ID": "AKIA..."}))
        self.assertIn("must not set AWS_ENDPOINT_URL", e)
        self.assertIn("must not hold AWS keys", e)

    def test_cli_writes_the_file_in_example_order(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / ".env.example").write_text((ROOT / ".env.example").read_text())
            (root / ".env.dev").write_text((ROOT / ".env.dev").read_text())
            tf = root / "out.json"
            tf.write_text(json.dumps({k: {"value": x, "sensitive": False} for k, x in OUTPUTS.items()}))
            old = gen_env.ROOT
            gen_env.ROOT = root
            try:
                self.assertEqual(gen_env.main(["hybrid", "--tf-output", str(tf), "--profile", "cta"]), 0)
            finally:
                gen_env.ROOT = old
            written = gen_env.read(root / ".env.hybrid")
            self.assertEqual(written["LAKE_BUCKET"], "so-lake-111122223333")
            self.assertNotIn("AWS_ENDPOINT_URL", written)  # unset, not empty: that's what means real AWS
            self.assertEqual(list(written), [k for k in EXAMPLE if k in written])


if __name__ == "__main__":
    unittest.main()

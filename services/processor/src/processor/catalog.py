"""Catalog factory: one of the two places where config picks which code runs (CLAUDE.md, PLAN.md C2).

CATALOG_TYPE=rest -> the Iceberg REST catalog (dev). CATALOG_TYPE=glue -> AWS Glue (hybrid/prod).
"""

from __future__ import annotations

import contextlib
from typing import Any

from pyiceberg.catalog import Catalog, load_catalog
from pyiceberg.exceptions import NamespaceAlreadyExistsError
from pyiceberg.table import Table

from processor.config import Settings
from processor.tables import ALL


def file_io_properties(s: Settings) -> dict[str, str]:
    """Settings for pyiceberg's S3 file layer (pyarrow). Unlike boto3 and the Go SDK, it doesn't read
    AWS_ENDPOINT_URL by itself, so pass the same setting through. Unset = real S3. Without this, dev
    writes would go to real AWS with the dummy test keys (and be refused)."""
    props = {"s3.region": s.aws_region}
    if s.aws_endpoint_url:
        props["s3.endpoint"] = s.aws_endpoint_url
    return props


def make_catalog(s: Settings) -> Catalog:
    props: dict[str, Any] = file_io_properties(s)
    if s.catalog_type == "rest":
        props.update(type="rest", uri=s.catalog_uri)
    else:
        props.update({"type": "glue", "glue.region": s.aws_region})
    return load_catalog("second_opinion", **props)


def ensure_tables(catalog: Catalog, namespace: str) -> dict[str, Table]:
    """Create the namespace and raw tables if they don't exist yet; return them by name."""
    with contextlib.suppress(NamespaceAlreadyExistsError):
        catalog.create_namespace(namespace)
    tables = {}
    for t in ALL:
        tables[t.name] = catalog.create_table_if_not_exists(
            f"{namespace}.{t.name}", schema=t.schema, partition_spec=t.spec
        )
    return tables

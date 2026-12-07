"""Ingest validator: S3 ObjectCreated (_manifest.json) -> validate -> start Step Functions.

Landing convention (producers write data files first, the manifest LAST):

    s3://<raw-bucket>/landing/<source>/ingest_date=YYYY-MM-DD/<batch_id>/part-*.csv
    s3://<raw-bucket>/landing/<source>/ingest_date=YYYY-MM-DD/<batch_id>/_manifest.json

Manifest example:
    {"source": "loan_payments", "batch_id": "b20260930-01", "ingest_date": "2026-09-30",
     "schema_version": "1.0", "columns": [...], "record_count": 4123,
     "files": [{"key": "landing/.../part-0001.csv", "rows": 4123, "bytes": 351002}]}

Checks: path convention, source allow-list, schema version (major), exact column set,
file list sanity (same prefix, allowed extension, counts), object existence/size and SSE-KMS.
Valid -> StartExecution with a deterministic execution name (idempotent: S3 can deliver an
event more than once). Invalid -> SNS alert, no pipeline run.

Triggered by either an S3 bucket notification or an EventBridge "Object Created" event.
"""

from __future__ import annotations

import json
import logging
import os
import re
import urllib.parse
from typing import Any

import contracts

LOG = logging.getLogger()
LOG.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

KEY_PATTERN = re.compile(
    r"^landing/(?P<source>[a-z_]+)/ingest_date=(?P<ingest_date>\d{4}-\d{2}-\d{2})/(?P<batch_id>[A-Za-z0-9_-]{1,64})/_manifest\.json$"
)
_EXEC_NAME_BAD = re.compile(r"[^A-Za-z0-9_-]")

_clients: dict[str, Any] = {}


def client(name: str):
    """Lazily created boto3 clients (module-level cache reused across warm invocations)."""
    if name not in _clients:
        import boto3  # imported lazily so unit tests never need AWS credentials

        _clients[name] = boto3.client(name)
    return _clients[name]


# --------------------------------------------------------------------------------------
# Event parsing
# --------------------------------------------------------------------------------------
def parse_event(event: dict) -> list[tuple[str, str]]:
    """Return (bucket, key) pairs from an S3 notification or EventBridge event."""
    objs = []
    for rec in event.get("Records", []):
        if rec.get("eventSource") == "aws:s3" and rec.get("eventName", "").startswith("ObjectCreated"):
            objs.append((rec["s3"]["bucket"]["name"], urllib.parse.unquote_plus(rec["s3"]["object"]["key"])))
    if event.get("source") == "aws.s3" and event.get("detail-type") == "Object Created":
        d = event["detail"]
        objs.append((d["bucket"]["name"], d["object"]["key"]))
    return objs


# --------------------------------------------------------------------------------------
# Validation (pure functions - unit tested without AWS)
# --------------------------------------------------------------------------------------
def validate_manifest(manifest: dict, path: dict) -> list[str]:
    errors: list[str] = []
    for field in ("source", "batch_id", "ingest_date", "schema_version", "columns", "files", "record_count"):
        if field not in manifest:
            errors.append(f"missing field: {field}")
    if errors:
        return errors

    source = manifest["source"]
    if source != path["source"]:
        errors.append(f"source mismatch: manifest={source} path={path['source']}")
    if manifest["batch_id"] != path["batch_id"]:
        errors.append("batch_id mismatch between manifest and path")
    if manifest["ingest_date"] != path["ingest_date"]:
        errors.append("ingest_date mismatch between manifest and path")

    contract = contracts.SOURCES.get(source)
    if contract is None:
        errors.append(f"unknown source: {source}")
        return errors

    if str(manifest["schema_version"]).split(".")[0] != contract["version"].split(".")[0]:
        errors.append(f"incompatible schema_version {manifest['schema_version']} (contract {contract['version']})")

    cols = manifest["columns"]
    if not isinstance(cols, list):
        errors.append("columns must be a list")
    else:
        missing = sorted(set(contract["columns"]) - set(cols))
        extra = sorted(set(cols) - set(contract["columns"]))
        if missing:
            errors.append(f"missing columns: {missing}")
        if extra:
            errors.append(f"unexpected columns: {extra}")
        if len(cols) != len(set(cols)):
            errors.append("duplicate column names")

    files = manifest["files"]
    if not isinstance(files, list) or not files:
        errors.append("files must be a non-empty list")
        return errors
    if len(files) > contracts.MAX_FILES_PER_BATCH:
        errors.append(f"too many files ({len(files)} > {contracts.MAX_FILES_PER_BATCH})")
    prefix = f"landing/{path['source']}/ingest_date={path['ingest_date']}/{path['batch_id']}/"
    total_rows = 0
    for i, f in enumerate(files):
        key, rows, size = f.get("key"), f.get("rows"), f.get("bytes")
        if not isinstance(key, str) or not key.startswith(prefix):
            errors.append(f"files[{i}].key outside batch prefix")
        elif not key.endswith(contracts.ALLOWED_EXTENSIONS):
            errors.append(f"files[{i}].key has unsupported extension")
        if not isinstance(rows, int) or isinstance(rows, bool) or rows < 0:
            errors.append(f"files[{i}].rows must be a non-negative integer")
        else:
            total_rows += rows
        if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
            errors.append(f"files[{i}].bytes must be a positive integer")
    if isinstance(manifest["record_count"], int) and total_rows != manifest["record_count"]:
        errors.append(f"record_count {manifest['record_count']} != sum(files.rows) {total_rows}")
    if manifest["record_count"] == 0:
        errors.append("empty batch (record_count = 0)")
    return errors


def verify_objects(s3, bucket: str, files: list[dict], require_kms: bool = True) -> list[str]:
    from botocore.exceptions import ClientError

    errors = []
    for f in files:
        try:
            head = s3.head_object(Bucket=bucket, Key=f["key"])
        except ClientError as exc:
            errors.append(f"object not found: {f['key']} ({exc.response['Error'].get('Code')})")
            continue
        if head.get("ContentLength") != f["bytes"]:
            errors.append(f"size mismatch for {f['key']}: manifest={f['bytes']} s3={head.get('ContentLength')}")
        if require_kms and head.get("ServerSideEncryption") != "aws:kms":
            errors.append(f"object not SSE-KMS encrypted: {f['key']}")
    return errors


def execution_name(source: str, ingest_date: str, batch_id: str) -> str:
    return _EXEC_NAME_BAD.sub("-", f"{source}-{ingest_date}-{batch_id}")[:80]


# --------------------------------------------------------------------------------------
# Handler
# --------------------------------------------------------------------------------------
def _alert(subject: str, detail: dict) -> None:
    topic = os.environ.get("ALERT_TOPIC_ARN")
    if topic:
        client("sns").publish(TopicArn=topic, Subject=subject[:100], Message=json.dumps(detail, default=str))


def process_object(bucket: str, key: str) -> dict:
    from botocore.exceptions import ClientError

    m = KEY_PATTERN.match(key)
    if not m:
        return {"key": key, "status": "IGNORED", "reason": "not a manifest under landing/"}
    path = m.groupdict()
    s3 = client("s3")
    try:
        body = s3.get_object(Bucket=bucket, Key=key)["Body"].read()
        manifest = json.loads(body)
    except (ClientError, ValueError) as exc:
        detail = {"key": key, "status": "REJECTED", "errors": [f"manifest unreadable: {exc}"]}
        _alert(f"Ingest rejected: {path['source']}", detail)
        return detail

    errors = validate_manifest(manifest, path)
    if not errors:
        errors = verify_objects(s3, bucket, manifest["files"],
                                require_kms=os.environ.get("REQUIRE_SSE_KMS", "true") == "true")
    if errors:
        detail = {"key": key, "status": "REJECTED", "errors": errors}
        LOG.warning(json.dumps(detail))
        _alert(f"Ingest rejected: {path['source']} {path['batch_id']}", detail)
        return detail

    sfn_input = {
        "source": path["source"],
        "ingest_date": path["ingest_date"],
        "batch_id": path["batch_id"],
        "raw_bucket": bucket,
        "source_path": f"s3://{bucket}/landing/{path['source']}/ingest_date={path['ingest_date']}/{path['batch_id']}/",
        "record_count": manifest["record_count"],
        "schema_version": manifest["schema_version"],
        "run_mode": manifest.get("run_mode", "INCREMENTAL"),
    }
    name = execution_name(path["source"], path["ingest_date"], path["batch_id"])
    try:
        resp = client("stepfunctions").start_execution(
            stateMachineArn=os.environ["STATE_MACHINE_ARN"], name=name, input=json.dumps(sfn_input))
    except ClientError as exc:
        if exc.response["Error"].get("Code") == "ExecutionAlreadyExists":
            return {"key": key, "status": "DUPLICATE", "execution_name": name}
        raise
    LOG.info(json.dumps({"key": key, "status": "STARTED", "executionArn": resp["executionArn"]}))
    return {"key": key, "status": "STARTED", "executionArn": resp["executionArn"], "execution_name": name}


def lambda_handler(event: dict, context: Any = None) -> dict:
    results = [process_object(b, k) for b, k in parse_event(event)]
    return {"results": results}

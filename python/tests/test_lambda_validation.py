"""Unit tests for lambda/ingest_validator/handler.py. All AWS calls are mocked (no network)."""

import io
import json
from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError

import contracts
import handler
from lending_core import rules

BUCKET = "example-raw-bucket"
PREFIX = "landing/loan_payments/ingest_date=2026-09-30/b20260930-01/"
KEY = PREFIX + "_manifest.json"


def manifest(**over):
    m = {
        "source": "loan_payments", "batch_id": "b20260930-01", "ingest_date": "2026-09-30",
        "schema_version": "1.0", "columns": list(contracts.SOURCES["loan_payments"]["columns"]),
        "record_count": 150,
        "files": [{"key": PREFIX + "part-0001.csv", "rows": 100, "bytes": 9000},
                  {"key": PREFIX + "part-0002.csv", "rows": 50, "bytes": 4500}],
    }
    m.update(over)
    return m


def s3_event(key=KEY):
    return {"Records": [{"eventSource": "aws:s3", "eventName": "ObjectCreated:Put",
                         "s3": {"bucket": {"name": BUCKET}, "object": {"key": key}}}]}


@pytest.fixture
def aws(monkeypatch):
    s3, sfn, sns = MagicMock(), MagicMock(), MagicMock()
    monkeypatch.setattr(handler, "_clients", {"s3": s3, "stepfunctions": sfn, "sns": sns})
    monkeypatch.setenv("STATE_MACHINE_ARN", "arn:aws:states:us-east-1:000000000000:stateMachine:test")
    monkeypatch.setenv("ALERT_TOPIC_ARN", "arn:aws:sns:us-east-1:000000000000:alerts")
    sizes = {PREFIX + "part-0001.csv": 9000, PREFIX + "part-0002.csv": 4500}

    def put_manifest(m):
        s3.get_object.return_value = {"Body": io.BytesIO(json.dumps(m).encode())}

    s3.head_object.side_effect = lambda Bucket, Key: {"ContentLength": sizes[Key], "ServerSideEncryption": "aws:kms"}
    sfn.start_execution.return_value = {"executionArn": "arn:aws:states:::execution:test:x"}
    put_manifest(manifest())
    return {"s3": s3, "sfn": sfn, "sns": sns, "put_manifest": put_manifest}


def test_valid_manifest_starts_state_machine(aws):
    out = handler.lambda_handler(s3_event())["results"][0]
    assert out["status"] == "STARTED"
    kwargs = aws["sfn"].start_execution.call_args.kwargs
    assert kwargs["name"] == "loan_payments-2026-09-30-b20260930-01"
    payload = json.loads(kwargs["input"])
    assert payload["source_path"] == f"s3://{BUCKET}/{PREFIX}"
    assert payload["record_count"] == 150 and payload["run_mode"] == "INCREMENTAL"
    aws["sns"].publish.assert_not_called()


def test_missing_column_rejected_and_alerted(aws):
    cols = [c for c in contracts.SOURCES["loan_payments"]["columns"] if c != "days_past_due"]
    aws["put_manifest"](manifest(columns=cols))
    out = handler.lambda_handler(s3_event())["results"][0]
    assert out["status"] == "REJECTED"
    assert any("missing columns" in e and "days_past_due" in e for e in out["errors"])
    aws["sfn"].start_execution.assert_not_called()
    aws["sns"].publish.assert_called_once()


def test_record_count_mismatch(aws):
    aws["put_manifest"](manifest(record_count=999))
    out = handler.lambda_handler(s3_event())["results"][0]
    assert out["status"] == "REJECTED"
    assert any("record_count" in e for e in out["errors"])


def test_incompatible_schema_major_version(aws):
    aws["put_manifest"](manifest(schema_version="2.0"))
    assert handler.lambda_handler(s3_event())["results"][0]["status"] == "REJECTED"


def test_file_outside_batch_prefix(aws):
    m = manifest()
    m["files"][1]["key"] = "landing/loan_payments/ingest_date=2026-09-29/other/part-0002.csv"
    aws["put_manifest"](m)
    out = handler.lambda_handler(s3_event())["results"][0]
    assert any("outside batch prefix" in e for e in out["errors"])


def test_size_mismatch_and_unencrypted_object(aws):
    aws["s3"].head_object.side_effect = lambda Bucket, Key: {"ContentLength": 1, "ServerSideEncryption": "AES256"}
    out = handler.lambda_handler(s3_event())["results"][0]
    assert out["status"] == "REJECTED"
    assert any("size mismatch" in e for e in out["errors"])
    assert any("SSE-KMS" in e for e in out["errors"])


def test_missing_object(aws):
    err = ClientError({"Error": {"Code": "404", "Message": "Not Found"}}, "HeadObject")
    aws["s3"].head_object.side_effect = err
    out = handler.lambda_handler(s3_event())["results"][0]
    assert out["status"] == "REJECTED" and any("object not found" in e for e in out["errors"])


def test_duplicate_event_is_idempotent(aws):
    aws["sfn"].start_execution.side_effect = ClientError(
        {"Error": {"Code": "ExecutionAlreadyExists", "Message": "exists"}}, "StartExecution")
    assert handler.lambda_handler(s3_event())["results"][0]["status"] == "DUPLICATE"


def test_non_manifest_objects_are_ignored(aws):
    out = handler.lambda_handler(s3_event(PREFIX + "part-0001.csv"))["results"][0]
    assert out["status"] == "IGNORED"
    aws["s3"].get_object.assert_not_called()


def test_unreadable_manifest(aws):
    aws["s3"].get_object.return_value = {"Body": io.BytesIO(b"{not json")}
    out = handler.lambda_handler(s3_event())["results"][0]
    assert out["status"] == "REJECTED"
    aws["sns"].publish.assert_called_once()


def test_eventbridge_and_url_encoded_keys():
    eb = {"source": "aws.s3", "detail-type": "Object Created",
          "detail": {"bucket": {"name": BUCKET}, "object": {"key": KEY}}}
    assert handler.parse_event(eb) == [(BUCKET, KEY)]
    enc = s3_event(KEY.replace("=", "%3D"))
    assert handler.parse_event(enc) == [(BUCKET, KEY)]


def test_execution_name_is_sanitised_and_bounded():
    n = handler.execution_name("loan_payments", "2026-09-30", "a" * 100)
    assert len(n) <= 80 and set(n) <= set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_")


def test_lambda_contracts_match_lending_core():
    """Drift guard: Lambda's bundled contracts must equal the Glue/pandas single source of truth."""
    for source, c in contracts.SOURCES.items():
        assert c["columns"] == rules.contract_columns(source), source
        assert c["version"] == rules.CONTRACTS[source]["version"], source

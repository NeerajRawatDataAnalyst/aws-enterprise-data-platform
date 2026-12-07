"""Structural checks on the Step Functions definition (rendered like Terraform templatefile)."""

from __future__ import annotations

import json
import os
import re

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
ASL = os.path.join(ROOT, "stepfunctions", "lakehouse_pipeline.asl.json")
TF = os.path.join(ROOT, "infra", "terraform", "orchestration.tf")


def _render() -> tuple[dict, set[str]]:
    raw = open(ASL, encoding="utf-8").read()
    placeholders = set(re.findall(r"\$\{([a-z_]+)\}", raw))
    rendered = re.sub(r"\$\{([a-z_]+)\}", lambda m: f"test-{m.group(1)}", raw)
    return json.loads(rendered), placeholders


def test_asl_is_valid_json_and_all_transitions_resolve():
    sm, _ = _render()
    states = sm["States"]
    assert sm["StartAt"] in states
    for name, st in states.items():
        targets = [st.get("Next"), st.get("Default")]
        targets += [c["Next"] for c in st.get("Choices", [])]
        targets += [c["Next"] for c in st.get("Catch", [])]
        for t in filter(None, targets):
            assert t in states, f"{name} -> unknown state {t}"
        if st["Type"] not in ("Succeed", "Fail", "Choice"):
            assert "Next" in st or st.get("End"), f"{name} has no transition"


def test_every_work_task_retries_and_catches_to_sns():
    sm, _ = _render()
    states = sm["States"]
    for name, st in states.items():
        if st["Type"] != "Task" or name in ("NotifyFailure", "PublishSuccessEvent"):
            continue
        assert any(c["Next"] == "NotifyFailure" and "States.ALL" in c["ErrorEquals"] for c in st.get("Catch", [])), name
    assert states["NotifyFailure"]["Resource"] == "arn:aws:states:::sns:publish"
    assert states["NotifyFailure"]["Next"] == "Failed"
    for name in ("RawToCurated", "CuratedToAnalytics", "EmrServerlessBackfill", "RefreshRedshiftMarts"):
        assert states[name].get("Retry"), f"{name} has no Retry"


def test_terraform_supplies_every_template_variable():
    _, placeholders = _render()
    tf = open(TF, encoding="utf-8").read()
    block = tf[tf.index("templatefile("):tf.index("})", tf.index("templatefile("))]
    supplied = set(re.findall(r"^\s*([a-z_]+)\s*=", block, flags=re.M))
    assert placeholders <= supplied, f"missing in templatefile(): {placeholders - supplied}"

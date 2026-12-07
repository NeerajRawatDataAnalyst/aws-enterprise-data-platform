"""Static checks for the shared Spark module (pyspark is not installed locally).

Guards the Glue/EMR refactor: both runtimes must be thin wrappers over lending_core.spark_marts,
and every DuckDB mart in sql/marts/ must have a Spark twin written by run_curated_to_analytics.
"""

from __future__ import annotations

import ast
import glob
import os

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))


def _parse(rel: str) -> ast.Module:
    with open(os.path.join(ROOT, rel), encoding="utf-8") as fh:
        return ast.parse(fh.read(), filename=rel)


def _imports_spark_marts(tree: ast.Module) -> bool:
    return any(isinstance(n, ast.ImportFrom) and n.module == "lending_core"
               and any(a.name == "spark_marts" for a in n.names) for n in ast.walk(tree))


def test_all_spark_entry_points_parse():
    for rel in ["python/lending_core/spark_marts.py", "glue/jobs/raw_to_curated.py",
                "glue/jobs/curated_to_analytics.py", "emr/jobs/backfill_analytics.py"]:
        _parse(rel)


def test_glue_and_emr_share_the_same_module():
    for rel in ["glue/jobs/curated_to_analytics.py", "emr/jobs/backfill_analytics.py"]:
        tree = _parse(rel)
        assert _imports_spark_marts(tree), rel
        calls = {n.func.attr for n in ast.walk(tree)
                 if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}
        assert "run_curated_to_analytics" in calls, rel
        # no mart logic duplicated in the wrappers
        assert not any(isinstance(n, ast.FunctionDef) and n.name.startswith(("portfolio", "roll", "vintage"))
                       for n in ast.walk(tree)), rel


def test_every_sql_mart_has_a_spark_twin():
    src = open(os.path.join(ROOT, "python", "lending_core", "spark_marts.py"), encoding="utf-8").read()
    for f in glob.glob(os.path.join(ROOT, "sql", "marts", "*.sql")):
        mart = "mart_" + os.path.basename(f)[3:-4]
        assert f'{{ana}}.{mart}"' in src, f"{mart} not written by spark_marts.run_curated_to_analytics"


def test_lending_core_package_import_does_not_require_pyspark():
    import importlib
    pkg = importlib.import_module("lending_core")
    assert not hasattr(pkg, "spark_marts")
    importlib.import_module("lending_core.rules")
    importlib.import_module("lending_core.pii")

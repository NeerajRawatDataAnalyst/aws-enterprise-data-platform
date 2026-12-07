"""Shared fixtures: tiny hand-built loan-month frames with known answers."""

from __future__ import annotations

import pandas as pd
import pytest


def _row(loan, month, bucket, prev, beg, end, product="PL", dpd=0, co=0.0, status=None, mob=1,
         vintage="2025-01-01", interest=0.0, funding=0.0, branch="BR01"):
    return {
        "loan_id": loan, "snapshot_month": pd.Timestamp(month), "vintage_month": pd.Timestamp(vintage),
        "mob": mob, "product_code": product, "branch_id": branch, "dpd_bucket": bucket, "prev_dpd_bucket": prev,
        "beginning_balance": beg, "ending_balance": end, "days_past_due": dpd, "gross_charge_off": co,
        "account_status": status or ("CURRENT" if bucket == "CURRENT" else bucket), "interest_income": interest,
        "funding_cost": funding, "principal_paid": max(0.0, beg - end - co),
    }


@pytest.fixture
def toy_fact() -> pd.DataFrame:
    """Two months, four loans with known transitions.

    Month 2 transitions (weights = beginning balance):
      L1 CURRENT  -> CURRENT      1000
      L2 CURRENT  -> DPD_1_29     3000
      L3 DPD_30_59-> DPD_60_89     500
      L4 DPD_30_59-> CURRENT       500
    """
    rows = [
        _row("L1", "2025-02-01", "CURRENT", None, 1100, 1000, mob=1),
        _row("L2", "2025-02-01", "CURRENT", None, 3100, 3000, mob=1),
        _row("L3", "2025-02-01", "DPD_30_59", None, 500, 500, dpd=40, mob=1),
        _row("L4", "2025-02-01", "DPD_30_59", None, 500, 500, dpd=35, mob=1),
        _row("L1", "2025-03-01", "CURRENT", "CURRENT", 1000, 900, mob=2, interest=10, funding=4),
        _row("L2", "2025-03-01", "DPD_1_29", "CURRENT", 3000, 3000, dpd=15, mob=2),
        _row("L3", "2025-03-01", "DPD_60_89", "DPD_30_59", 500, 500, dpd=70, mob=2),
        _row("L4", "2025-03-01", "CURRENT", "DPD_30_59", 500, 400, mob=2, interest=5, funding=2),
    ]
    return pd.DataFrame(rows)

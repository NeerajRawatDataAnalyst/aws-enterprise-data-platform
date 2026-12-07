import hashlib
import re
from datetime import date

import duckdb
import pandas as pd
import pytest

from lending_core import pii, rules
from lending_core.transforms import curate_borrowers, enforce_schema

PEPPER = "unit-test-pepper"


def test_token_is_deterministic_and_normalised():
    a = pii.tokenize("Alex.Lee1@Example.com", PEPPER, "email")
    b = pii.tokenize("  alex.lee1@example.com ", PEPPER, "email")
    assert a == b
    assert re.fullmatch(r"[0-9a-f]{64}", a)


def test_token_depends_on_pepper():
    assert pii.tokenize("x@example.com", PEPPER, "email") != pii.tokenize("x@example.com", "other", "email")


def test_empty_pepper_rejected():
    with pytest.raises(ValueError):
        pii.tokenize("x@example.com", "", "email")


def test_null_and_blank_stay_null():
    assert pii.tokenize(None, PEPPER, "email") is None
    assert pii.tokenize("   ", PEPPER, "email") is None


def test_digit_normalisation_for_phone_and_national_id():
    assert pii.tokenize("+1-415-555-0123", PEPPER, "phone") == pii.tokenize("14155550123", PEPPER, "phone")
    assert pii.tokenize("900-00-1234", PEPPER, "national_id") == pii.tokenize("900001234", PEPPER, "national_id")


def test_formula_matches_spark_concat_ws_sha2():
    """Glue uses F.sha2(F.concat_ws('|', F.lit(pepper), col), 256). Verify the same formula in SQL."""
    expected = hashlib.sha256(f"{PEPPER}|alex@example.com".encode()).hexdigest()
    assert pii.tokenize("alex@example.com", PEPPER, "email") == expected
    sql_val = duckdb.connect().execute(f"SELECT sha256(concat_ws('|', '{PEPPER}', 'alex@example.com'))").fetchall()[0][0]
    assert sql_val == expected


def test_generalisation_helpers():
    assert pii.generalize_zip3("94107") == "941"
    assert pii.generalize_zip3("12") is None
    assert pii.generalize_year(date(1984, 5, 1)) == 1984
    assert pii.mask_email_for_display(" Alex@Example.com") == "a***@example.com"


def _raw_borrowers():
    return pd.DataFrame({
        "borrower_id": ["B1", "B2"], "first_name": ["Alex", "Sam"], "last_name": ["Lee", "Hill"],
        "email": ["ALEX@example.com ", ""], "phone": ["+1-212-555-0101", "+1-312-555-0102"],
        "national_id": ["900-00-0001", "901-00-0002"], "date_of_birth": ["1980-02-03", "1990-12-31"],
        "address_line1": ["1 Example Street", "2 Example Street"], "postal_code": ["10001", "60601"],
        "state_code": ["NY", "IL"], "annual_income": ["85000.00", "62000.00"],
        "employment_status": ["EMPLOYED", "RETIRED"], "customer_since": ["2016-01-01", "2019-06-01"],
    })


def test_curated_borrowers_contain_no_raw_pii():
    raw = _raw_borrowers()
    cur = curate_borrowers(enforce_schema(raw, "borrowers").clean, PEPPER)
    dropped = set(rules.PII_POLICY["borrowers"])
    assert dropped.isdisjoint(cur.columns)
    assert {"email_token", "phone_token", "national_id_token", "birth_year", "postal_zip3"} <= set(cur.columns)
    blob = cur.astype(str).to_csv()
    for col in dropped:
        for v in raw[col]:
            if v and col not in ("postal_code",):  # zip3 prefix is an intentional quasi-identifier
                assert str(v).strip() not in blob, f"raw {col} leaked"
    assert cur.loc[0, "email_domain"] == "example.com"
    assert pd.isna(cur.loc[1, "email_token"])  # blank email -> null token, not hash of ''
    assert cur["birth_year"].tolist() == [1980, 1990]
    assert cur["postal_zip3"].tolist() == ["100", "606"]

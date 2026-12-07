"""PII tokenization / masking rules (stdlib only, shared by Glue and the local runner).

Token = SHA-256( pepper || '|' || normalized_value ), hex encoded (64 chars).

* Deterministic: the same customer gets the same token across sources -> joinable.
* Keyed: without the pepper (held in AWS Secrets Manager, KMS-encrypted) dictionary
  attacks on low-entropy values (phone numbers, national IDs) are not feasible.
* Spark equivalent (used in glue/jobs/raw_to_curated.py):
      F.sha2(F.concat_ws("|", F.lit(pepper), <normalized col>), 256)
  `concat_ws` with a non-null pepper and value yields exactly pepper + "|" + value,
  so Python and Spark produce identical tokens (verified in tests via the formula).

Tokens are *pseudonymous*, not anonymous: curated data remains personal data under
privacy regulation and stays behind Lake Formation column-level controls.
"""

from __future__ import annotations

import hashlib
import re
from datetime import date
from typing import Optional

_NON_DIGIT = re.compile(r"\D+")


def normalize_email(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    v = value.strip().lower()
    return v or None


def normalize_digits(value: Optional[str]) -> Optional[str]:
    """Phone numbers / national IDs: keep digits only."""
    if value is None:
        return None
    v = _NON_DIGIT.sub("", value)
    return v or None


NORMALIZERS = {
    "email": normalize_email,
    "phone": normalize_digits,
    "national_id": normalize_digits,
}


def tokenize(value: Optional[str], pepper: str, kind: str = "email") -> Optional[str]:
    if not pepper:
        raise ValueError("pepper must be a non-empty secret")
    norm = NORMALIZERS[kind](value)
    if norm is None:
        return None
    return hashlib.sha256(f"{pepper}|{norm}".encode("utf-8")).hexdigest()


def mask_email_for_display(value: Optional[str]) -> Optional[str]:
    """Display-only mask (e.g., collections UI): j***@example.com."""
    v = normalize_email(value)
    if v is None or "@" not in v:
        return None
    local, domain = v.split("@", 1)
    return f"{local[:1]}***@{domain}"


def generalize_zip3(postal_code: Optional[str]) -> Optional[str]:
    if postal_code is None:
        return None
    digits = normalize_digits(postal_code)
    return digits[:3] if digits and len(digits) >= 3 else None


def generalize_year(d: Optional[date]) -> Optional[int]:
    return None if d is None else int(d.year)

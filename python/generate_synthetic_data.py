"""Deterministic synthetic data generator for the lending lakehouse demo.

Produces a *raw-zone shaped* extract in sample-data/ (CSV, one file per entity, the
servicing tape split by year to mirror date-partitioned landing):

    branches.csv, products.csv, funding_rates.csv, borrowers.csv (raw PII - synthetic),
    loans.csv, recoveries.csv, payments/loan_payments_<YYYY>.csv

Behavioural model (monthly, per loan):
  * Level-payment amortisation; installment-based (interest on arrears not capitalised).
  * Contractual delinquency state k = number of missed installments.
      current   -> miss (k=1) with hazard = grade x product x seasoning x vintage x calendar x frailty
      delinquent-> roll (k+1) | stay (pay 1) | partial cure (pay 2) | full cure (pay all arrears)
  * Month-end DPD = month_end - due date of the oldest unpaid installment.
  * Charge-off at product policy DPD (120; 180 for home equity), recoveries lagged by product.
  * Prepayment (single monthly mortality) and maturity close loans as PAID_OFF.

Planted signals (disclosed so the demo is honest about what analytics "discover"):
  * Vintages 2022-07..2023-06 were underwritten looser (higher hazard).
  * Calendar stress 2023-10..2024-06; tax-refund seasonality (Feb-Apr lower).
  * Branch BR07 has an operational collections disruption 2026-03..2026-05.
  * Data-quality defects: ~0.5% re-delivered payment rows (duplicates with later ingest_ts)
    and a handful of corrupt rows (unparseable DPD) that schema enforcement must quarantine.

All names, emails (@example.com), phone numbers (555-01xx) and national IDs (9xx-00-xxxx,
an invalid range) are fictitious.

Usage:  python python/generate_synthetic_data.py [--loans 6000] [--seed 42] [--out sample-data]
"""

from __future__ import annotations

import argparse
import calendar
import csv
import math
import os
import random
from datetime import date, datetime, timedelta, timezone

AS_OF = date(2026, 9, 30)  # last servicing month-end on the tape
ORIG_START = (2022, 1)
ORIG_END = (2025, 12)

PRODUCTS = {
    # code: name, secured, co_dpd, terms, amount (lognormal mu, sigma, lo, hi), base APR, hazard mult, SMM, recovery (p_any, frac_mu, lag range)
    "PL": dict(name="Unsecured Personal Loan", secured="N", co_dpd=120, terms=[36, 48, 60], amt=(9.4, 0.55, 3000, 40000),
               apr=0.105, haz=1.35, smm=0.016, rec=(0.55, 0.12, (2, 10)), mix=0.40),
    "AUTO": dict(name="Auto Loan", secured="Y", co_dpd=120, terms=[48, 60, 72], amt=(10.2, 0.40, 8000, 70000),
                 apr=0.062, haz=0.85, smm=0.018, rec=(0.90, 0.45, (2, 5)), mix=0.30),
    "SBL": dict(name="Small Business Term Loan", secured="N", co_dpd=120, terms=[36, 60], amt=(11.2, 0.55, 25000, 250000),
                apr=0.090, haz=1.00, smm=0.010, rec=(0.65, 0.25, (3, 12)), mix=0.12),
    "HEL": dict(name="Home Equity Loan", secured="Y", co_dpd=180, terms=[120, 180], amt=(11.0, 0.45, 25000, 200000),
                apr=0.072, haz=0.45, smm=0.011, rec=(0.85, 0.60, (4, 12)), mix=0.18),
}
GRADES = {  # monthly miss hazard at seasoning peak, APR spread, score range, mix
    "A": dict(haz=0.0045, spread=0.000, score=(760, 850), mix=0.22),
    "B": dict(haz=0.0090, spread=0.015, score=(700, 759), mix=0.30),
    "C": dict(haz=0.0170, spread=0.035, score=(660, 699), mix=0.25),
    "D": dict(haz=0.0300, spread=0.060, score=(620, 659), mix=0.15),
    "E": dict(haz=0.0480, spread=0.090, score=(580, 619), mix=0.08),
}
# delinquent-state transition probabilities by k: (roll, stay, partial_cure, full_cure)
DQ_TRANSITIONS = {1: (0.30, 0.15, 0.00, 0.55), 2: (0.40, 0.20, 0.13, 0.27),
                  3: (0.50, 0.20, 0.12, 0.18), 4: (0.62, 0.18, 0.08, 0.12)}
REGIONS = {"NE": ("NY", "MA", "PA"), "SE": ("GA", "FL", "NC"), "MW": ("IL", "OH", "MI"), "W": ("CA", "AZ", "WA")}
BRANCHES = [
    ("BR01", "Harbor Point", "NE", "NY"), ("BR02", "Mill Creek", "NE", "MA"), ("BR03", "Stonebridge", "NE", "PA"),
    ("BR04", "Palm Grove", "SE", "FL"), ("BR05", "Magnolia Square", "SE", "GA"), ("BR06", "Cedar Hills", "SE", "NC"),
    ("BR07", "Lakeshore", "MW", "IL"), ("BR08", "Prairie Gate", "MW", "OH"), ("BR09", "Northfield", "MW", "MI"),
    ("BR10", "Mesa Vista", "W", "AZ"), ("BR11", "Bayview", "W", "CA"), ("BR12", "Evergreen", "W", "WA"),
]
REGION_HAZ = {"NE": 0.95, "SE": 1.08, "MW": 1.02, "W": 0.95}
FIRST = ["Alex", "Jordan", "Taylor", "Morgan", "Casey", "Riley", "Jamie", "Avery", "Quinn", "Parker", "Reese",
         "Drew", "Skyler", "Rowan", "Emerson", "Finley", "Harper", "Kendall", "Logan", "Peyton"]
LAST = ["Smith", "Johnson", "Lee", "Brown", "Garcia", "Miller", "Davis", "Martinez", "Clark", "Lewis", "Walker",
        "Hall", "Young", "King", "Wright", "Lopez", "Hill", "Green", "Adams", "Baker", "Nelson", "Carter"]


def month_add(y: int, m: int, n: int) -> tuple[int, int]:
    t = y * 12 + (m - 1) + n
    return t // 12, t % 12 + 1


def month_end(y: int, m: int) -> date:
    return date(y, m, calendar.monthrange(y, m)[1])


def months_between(a: tuple[int, int], b: tuple[int, int]) -> int:
    return (b[0] - a[0]) * 12 + (b[1] - a[1])


def cost_of_funds(y: int, m: int) -> float:
    """Synthetic wholesale cost-of-funds curve: low 2022 -> peak 2023-24 -> easing 2025-26."""
    t = months_between((2022, 1), (y, m))
    if t <= 20:
        return round(0.006 + (0.052 - 0.006) * (t / 20), 6)
    if t <= 32:
        return 0.052
    return round(max(0.038, 0.052 - 0.0006 * (t - 32)), 6)


def seasoning(mob: int) -> float:
    if mob <= 9:
        return 0.35 + 0.85 * mob / 9
    if mob <= 18:
        return 1.2
    return max(0.7, 1.2 - 0.02 * (mob - 18))


def vintage_factor(y: int, m: int) -> float:
    v = (y, m)
    if (2022, 7) <= v <= (2023, 6):
        return 1.40
    if v >= (2024, 1):
        return 0.85
    return 1.0


def calendar_factor(y: int, m: int) -> float:
    f = 1.0
    if (2023, 10) <= (y, m) <= (2024, 6):
        f *= 1.18
    if m in (2, 3, 4):
        f *= 0.85
    elif m in (11, 12):
        f *= 1.10
    return f


def annuity(principal: float, apr: float, n: int) -> float:
    r = apr / 12
    return round(principal * r / (1 - (1 + r) ** -n), 2)


def weighted_choice(rng: random.Random, weights: dict) -> str:
    keys = list(weights)
    return rng.choices(keys, weights=[weights[k] for k in keys], k=1)[0]


def generate(n_loans: int, seed: int, out_dir: str) -> dict:
    rng = random.Random(seed)
    os.makedirs(os.path.join(out_dir, "payments"), exist_ok=True)

    # ---------------- reference data ----------------
    with open(os.path.join(out_dir, "products.csv"), "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["product_code", "product_name", "secured_flag", "charge_off_dpd", "min_term_months", "max_term_months"])
        for code, p in PRODUCTS.items():
            w.writerow([code, p["name"], p["secured"], p["co_dpd"], min(p["terms"]), max(p["terms"])])
    with open(os.path.join(out_dir, "branches.csv"), "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["branch_id", "branch_name", "region_code", "state_code", "opened_date"])
        for i, (bid, name, reg, st) in enumerate(BRANCHES):
            w.writerow([bid, f"{name} Branch", reg, st, date(2008 + i, 1 + i % 12, 1).isoformat()])
    with open(os.path.join(out_dir, "funding_rates.csv"), "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["month_start", "cost_of_funds_rate"])
        y, m = 2021, 12
        while (y, m) <= (AS_OF.year, AS_OF.month):
            w.writerow([date(y, m, 1).isoformat(), f"{cost_of_funds(y, m):.6f}"])
            y, m = month_add(y, m, 1)

    # ---------------- origination volume by month ----------------
    months = []
    y, m = ORIG_START
    while (y, m) <= ORIG_END:
        t = months_between(ORIG_START, (y, m))
        seasonal = 1.0 + 0.15 * math.sin(2 * math.pi * (m - 3) / 12)
        months.append(((y, m), (1.0 + 0.012 * t) * seasonal))
        y, m = month_add(y, m, 1)
    total_w = sum(w for _, w in months)
    counts = [int(round(n_loans * w / total_w)) for _, w in months]
    counts[-1] += n_loans - sum(counts)

    # ---------------- borrowers ----------------
    n_borrowers = int(n_loans * 0.9)
    borrowers = []
    for i in range(1, n_borrowers + 1):
        fn, ln = rng.choice(FIRST), rng.choice(LAST)
        email = f"{fn}.{ln}{i}@example.com"
        if rng.random() < 0.08:  # messy source casing / whitespace -> normalisation before hashing
            email = f"  {email.upper()} "
        reg = rng.choice(list(REGIONS))
        dob = date(1950, 1, 1) + timedelta(days=rng.randint(0, 365 * 52))
        borrowers.append(dict(
            borrower_id=f"B{i:06d}", first_name=fn, last_name=ln, email=email if rng.random() > 0.02 else "",
            phone=f"+1-{rng.randint(201, 989)}-555-01{rng.randint(0, 99):02d}",
            national_id=f"9{rng.randint(0, 99):02d}-00-{rng.randint(0, 9999):04d}",
            date_of_birth=dob.isoformat(), address_line1=f"{rng.randint(1, 9999)} Example Street",
            postal_code=f"{rng.randint(10000, 99999)}", state_code=rng.choice(REGIONS[reg]),
            annual_income=f"{round(rng.lognormvariate(11.1, 0.45), -2):.2f}",
            employment_status=weighted_choice(rng, {"EMPLOYED": 0.78, "SELF_EMPLOYED": 0.15, "RETIRED": 0.07}),
            customer_since=(date(2015, 1, 1) + timedelta(days=rng.randint(0, 3600))).isoformat(),
        ))

    # ---------------- loans + monthly servicing tape ----------------
    loans, payments, recoveries = [], [], []
    loan_seq = 0
    product_mix = {k: v["mix"] for k, v in PRODUCTS.items()}
    grade_mix = {k: v["mix"] for k, v in GRADES.items()}
    as_of_ym = (AS_OF.year, AS_OF.month)
    for ((oy, om), n) in zip([mm for mm, _ in months], counts):
        for _ in range(n):
            loan_seq += 1
            loan_id = f"L{loan_seq:07d}"
            prod = weighted_choice(rng, product_mix)
            P = PRODUCTS[prod]
            grade = weighted_choice(rng, grade_mix)
            G = GRADES[grade]
            # looser underwriting window shifts mix toward weaker grades
            if (2022, 7) <= (oy, om) <= (2023, 6) and grade in ("A", "B") and rng.random() < 0.25:
                grade = rng.choice(["C", "D"])
                G = GRADES[grade]
            bid, _, region, _ = rng.choice(BRANCHES)
            mu, sigma, lo, hi = P["amt"]
            principal = round(min(hi, max(lo, rng.lognormvariate(mu, sigma))), -2)
            term = rng.choice(P["terms"])
            cof = cost_of_funds(oy, om)
            spread_scale = 1.0 if P["secured"] == "N" else 0.5
            apr = round(P["apr"] + G["spread"] * spread_scale + 0.8 * max(0.0, cof - 0.01), 4)
            pmt = annuity(principal, apr, term)
            due_day = rng.randint(1, 25)
            orig_day = min(28, max(1, due_day + rng.randint(-3, 3)))
            orig_date = date(oy, om, orig_day)
            fy, fm = month_add(oy, om, 1)
            score = rng.randint(*G["score"])
            dti = round(min(0.6, max(0.05, rng.gauss(0.24 + 0.04 * "ABCDE".index(grade), 0.08))), 4)
            collateral = ""
            if prod == "AUTO":
                collateral = f"{round(principal * rng.uniform(1.05, 1.30), -2):.2f}"
            elif prod == "HEL":
                collateral = f"{round(principal * rng.uniform(2.5, 5.0), -3):.2f}"
            loans.append(dict(
                loan_id=loan_id, borrower_id=f"B{rng.randint(1, n_borrowers):06d}", branch_id=bid,
                product_code=prod, channel=weighted_choice(rng, {"BRANCH": 0.5, "ONLINE": 0.35, "BROKER": 0.15}),
                origination_date=orig_date.isoformat(), first_payment_date=date(fy, fm, due_day).isoformat(),
                original_principal=f"{principal:.2f}", apr=f"{apr:.4f}", term_months=term,
                scheduled_payment=f"{pmt:.2f}", payment_due_day=due_day, risk_grade=grade,
                credit_score=score, dti=f"{dti:.4f}", collateral_value=collateral,
            ))

            frailty = rng.lognormvariate(0, 0.6)  # unobserved borrower heterogeneity
            base_haz = G["haz"] * P["haz"] * REGION_HAZ[region] * vintage_factor(oy, om)
            bal, k, paid_inst = principal, 0, 0
            r = apr / 12
            y, m = fy, fm
            while (y, m) <= as_of_ym:
                mob = months_between((oy, om), (y, m))
                me = month_end(y, m)
                branch_shock = 3.5 if (bid == "BR07" and (2026, 3) <= (y, m) <= (2026, 5)) else 1.0
                status, amount, prin, intr, co_amt = "C", 0.0, 0.0, 0.0, 0.0
                n_pay = 0
                u = rng.random()
                if k == 0:
                    haz = min(0.6, base_haz * seasoning(mob) * calendar_factor(y, m) * frailty * branch_shock)
                    if mob >= 3 and u < P["smm"]:
                        intr = round(bal * r, 2)
                        prin = round(bal, 2)
                        amount = round(prin + intr, 2)
                        bal = 0.0
                        status = "PP"
                    elif u < P["smm"] + haz:
                        k = 1
                    else:
                        n_pay = 1
                else:
                    roll, stay, part, _full = DQ_TRANSITIONS[min(k, 4)]
                    shock = min(1.6, math.sqrt(frailty)) * (1.6 if branch_shock > 1 else 1.0)
                    roll = min(0.95, roll * shock)
                    rest = 1 - roll
                    scale = rest / (stay + part + _full)
                    stay, part = stay * scale, part * scale
                    if u < roll:
                        k += 1
                    elif u < roll + stay:
                        n_pay = 1
                    elif u < roll + stay + part:
                        n_pay = 2
                        k -= 1
                    else:
                        n_pay = k + 1
                        k = 0
                for _ in range(n_pay):
                    if bal <= 0.005:
                        break
                    i_amt = round(bal * r, 2)
                    p_amt = round(min(bal, pmt - i_amt), 2)
                    if paid_inst + 1 >= term:  # final installment clears residual rounding
                        p_amt = round(bal, 2)
                    bal = round(bal - p_amt, 2)
                    intr += i_amt
                    prin += p_amt
                    amount += i_amt + p_amt
                    paid_inst += 1
                if status != "PP" and bal <= 0.005:
                    bal, status, k = 0.0, "PO", 0
                dpd = 0
                if status not in ("PP", "PO") and k > 0:
                    oy2, om2 = month_add(y, m, -(k - 1))
                    dpd = (me - date(oy2, om2, due_day)).days
                    status = "D"
                    if dpd >= P["co_dpd"]:
                        co_amt = round(bal, 2)
                        bal, status = 0.0, "CO"
                        p_any, frac_mu, (lag_lo, lag_hi) = P["rec"]
                        if rng.random() < p_any:
                            ry, rm = month_add(y, m, rng.randint(lag_lo, lag_hi))
                            if (ry, rm) <= as_of_ym:
                                frac = min(0.95, max(0.02, rng.gauss(frac_mu, frac_mu * 0.35)))
                                recoveries.append(dict(
                                    recovery_id=f"R{len(recoveries) + 1:07d}", loan_id=loan_id,
                                    recovery_date=date(ry, rm, rng.randint(1, 28)).isoformat(),
                                    recovery_amount=f"{round(co_amt * frac, 2):.2f}",
                                    recovery_type={"AUTO": "COLLATERAL_SALE", "HEL": "COLLATERAL_SALE"}.get(prod, "COLLECTIONS"),
                                ))
                ingest = datetime(me.year, me.month, me.day, 3, 15, tzinfo=timezone.utc) + timedelta(days=2)
                payments.append([loan_id, me.isoformat(), f"{pmt:.2f}", f"{amount:.2f}", f"{prin:.2f}", f"{intr:.2f}",
                                 f"{bal:.2f}", dpd, status, f"{co_amt:.2f}", ingest.strftime("%Y-%m-%dT%H:%M:%SZ")])
                if status in ("CO", "PO", "PP"):
                    break
                y, m = month_add(y, m, 1)

    # ---------------- planted data-quality defects ----------------
    n_dupes = int(len(payments) * 0.005)
    dupes = []
    for row in rng.sample(payments, n_dupes):
        d = list(row)
        d[10] = (datetime.strptime(d[10], "%Y-%m-%dT%H:%M:%SZ") + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        dupes.append(d)
    corrupt = []
    for row in rng.sample(payments, 12):
        d = list(row)
        d[7] = "N/A"  # unparseable DPD from a legacy extract, earlier ingest_ts than the good row
        d[10] = (datetime.strptime(d[10], "%Y-%m-%dT%H:%M:%SZ") - timedelta(hours=6)).strftime("%Y-%m-%dT%H:%M:%SZ")
        corrupt.append(d)
    all_rows = payments + dupes + corrupt
    all_rows.sort(key=lambda r: (r[1], r[0], r[10]))

    header = ["loan_id", "as_of_date", "scheduled_payment", "amount_paid", "principal_paid", "interest_paid",
              "ending_balance", "days_past_due", "status_code", "charge_off_amount", "ingest_ts"]
    by_year: dict[str, list] = {}
    for r_ in all_rows:
        by_year.setdefault(r_[1][:4], []).append(r_)
    for yr, rows_ in by_year.items():
        with open(os.path.join(out_dir, "payments", f"loan_payments_{yr}.csv"), "w", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(header)
            w.writerows(rows_)

    def dump(name: str, rows_: list[dict]) -> None:
        with open(os.path.join(out_dir, name), "w", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=list(rows_[0]))
            w.writeheader()
            w.writerows(rows_)

    dump("borrowers.csv", borrowers)
    dump("loans.csv", loans)
    dump("recoveries.csv", recoveries)
    return {"loans": len(loans), "borrowers": len(borrowers), "payment_rows_clean": len(payments),
            "duplicate_rows_planted": len(dupes), "corrupt_rows_planted": len(corrupt),
            "recoveries": len(recoveries)}


def main() -> None:
    here = os.path.dirname(os.path.abspath(__file__))
    ap = argparse.ArgumentParser()
    ap.add_argument("--loans", type=int, default=6000)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--out", default=os.path.join(here, "..", "sample-data"))
    a = ap.parse_args()
    stats = generate(a.loans, a.seed, os.path.abspath(a.out))
    for k, v in stats.items():
        print(f"{k:>24}: {v:,}")


if __name__ == "__main__":
    main()

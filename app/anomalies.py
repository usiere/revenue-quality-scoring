"""
Anomaly detectors.

Each detector is a pure function that takes the classified rows (or the raw
rows where the classification is irrelevant) and returns an `AnomalyResult`.

The result carries three things on purpose:
  - `evidence`: the structured payload that goes into the JSON response. The
    brief requires evidence rather than a boolean.
  - `value`: the raw observed metric (a share, a ratio). The scorer turns
    this into a severity in [0, 1] using the trigger/saturation constants.
  - `rows`: the contributing source rows. The scorer uses this for the
    round-vs-repeat de-duplication (repeat takes precedence over round so
    the same money is never penalised twice).
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Iterable

from app.classify import BUCKET_COMMERCIAL, BUCKET_INTERCOMPANY, ClassifiedRow
from app.config import (
    EOM_RATIO_SATURATION,
    EOM_RATIO_TRIGGER,
    EOM_WINDOW_DAYS,
    IDENTICAL_REPEAT_MIN_COUNT,
    IDENTICAL_REPEAT_VALUE_TRIGGER,
    ROUND_NUMBER_MODULUS,
    ROUND_NUMBER_SHARE_TRIGGER,
)
from app.parsing import InflowRow


@dataclass(frozen=True)
class AnomalyResult:
    name: str
    flagged: bool
    value: float
    evidence: dict
    rows: tuple[InflowRow, ...] = field(default_factory=tuple)


def _row_dict(r: InflowRow) -> dict:
    """Compact row representation for evidence output."""
    return {
        "raw_index": r.raw_index,
        "date": r.date.isoformat(),
        "amount": round(r.amount, 2),
        "counterparty_raw": r.counterparty_raw,
        "description": r.description,
    }


# ---------------------------------------------------------------------------
# Round-number bias
# ---------------------------------------------------------------------------

def detect_round_number_bias(
    rows: Iterable[InflowRow], total_inflow: float
) -> AnomalyResult:
    rows = list(rows)
    round_rows = [r for r in rows if r.amount % ROUND_NUMBER_MODULUS == 0]
    round_value = sum(r.amount for r in round_rows)
    share = (round_value / total_inflow) if total_inflow > 0 else 0.0

    tier_10k = sum(1 for r in round_rows if r.amount % 10_000 == 0)
    tier_1k_only = len(round_rows) - tier_10k

    # Sample the biggest contributors so reviewers can eyeball them.
    sample = sorted(round_rows, key=lambda r: r.amount, reverse=True)[:10]

    evidence = {
        "rows_on_1k_multiple": len(round_rows),
        "tier_breakdown": {
            "multiple_of_10k": tier_10k,
            "multiple_of_1k_only": tier_1k_only,
        },
        "value_total": round(round_value, 2),
        "value_share": round(share, 4),
        "trigger": ROUND_NUMBER_SHARE_TRIGGER,
        "sample_top_10_by_amount": [_row_dict(r) for r in sample],
    }
    return AnomalyResult(
        name="round_number_bias",
        flagged=share >= ROUND_NUMBER_SHARE_TRIGGER,
        value=share,
        evidence=evidence,
        rows=tuple(round_rows),
    )


# ---------------------------------------------------------------------------
# Identical-amount repeats
# ---------------------------------------------------------------------------

def detect_identical_amount_repeats(
    rows: Iterable[InflowRow], total_inflow: float
) -> AnomalyResult:
    rows = list(rows)
    by_amount: dict[float, list[InflowRow]] = defaultdict(list)
    for r in rows:
        by_amount[r.amount].append(r)

    repeated_groups = {
        amt: group
        for amt, group in by_amount.items()
        if len(group) >= IDENTICAL_REPEAT_MIN_COUNT
    }
    repeat_rows = [r for group in repeated_groups.values() for r in group]
    repeat_value = sum(r.amount for r in repeat_rows)
    share = (repeat_value / total_inflow) if total_inflow > 0 else 0.0

    # Sort evidence groups by total value contributed (highest impact first).
    sorted_groups = sorted(
        repeated_groups.items(),
        key=lambda kv: kv[0] * len(kv[1]),
        reverse=True,
    )
    groups_payload = [
        {
            "amount": round(amt, 2),
            "count": len(group),
            "total": round(amt * len(group), 2),
            "sample_dates": sorted({r.date.isoformat() for r in group})[:6],
        }
        for amt, group in sorted_groups
    ]

    evidence = {
        "min_count": IDENTICAL_REPEAT_MIN_COUNT,
        "distinct_repeating_amounts": len(repeated_groups),
        "value_total": round(repeat_value, 2),
        "value_share": round(share, 4),
        "trigger": IDENTICAL_REPEAT_VALUE_TRIGGER,
        "groups": groups_payload,
    }
    return AnomalyResult(
        name="identical_amount_repeats",
        flagged=share >= IDENTICAL_REPEAT_VALUE_TRIGGER,
        value=share,
        evidence=evidence,
        rows=tuple(repeat_rows),
    )


# ---------------------------------------------------------------------------
# End-of-month spike
# ---------------------------------------------------------------------------

def _is_eom(d: date) -> bool:
    """True if `d` falls in the last EOM_WINDOW_DAYS of its month."""
    if d.month == 12:
        next_month_first = date(d.year + 1, 1, 1)
    else:
        next_month_first = date(d.year, d.month + 1, 1)
    last_day = (next_month_first - timedelta(days=1)).day
    return d.day > last_day - EOM_WINDOW_DAYS


def _date_range(start: date, end: date):
    cur = start
    while cur <= end:
        yield cur
        cur += timedelta(days=1)


def detect_end_of_month_spike(rows: Iterable[InflowRow]) -> AnomalyResult:
    rows = list(rows)
    if not rows:
        return AnomalyResult(
            name="end_of_month_spike",
            flagged=False,
            value=0.0,
            evidence={"reason": "no rows"},
        )

    dates = [r.date for r in rows]
    eom_total = sum(r.amount for r in rows if _is_eom(r.date))
    non_eom_total = sum(r.amount for r in rows if not _is_eom(r.date))

    # Use the data's actual date span as the denominator so partial months at
    # the ends do not artificially shrink either side.
    span_start, span_end = min(dates), max(dates)
    eom_days = sum(1 for d in _date_range(span_start, span_end) if _is_eom(d))
    non_eom_days = sum(1 for d in _date_range(span_start, span_end) if not _is_eom(d))

    eom_rate = (eom_total / eom_days) if eom_days else 0.0
    non_eom_rate = (non_eom_total / non_eom_days) if non_eom_days else 0.0
    # Edge case: no non-EOM activity in the span. A naive division-by-zero
    # would silently return ratio=0, which incorrectly reads as "no spike"
    # when in fact 100% of inflow is concentrated in EOM days. Treat this
    # as maximum concentration so severity will saturate in scoring.
    if non_eom_rate == 0:
        ratio = float(EOM_RATIO_SATURATION) if eom_rate > 0 else 0.0
    else:
        ratio = eom_rate / non_eom_rate

    # Per-month breakdown for evidence readability.
    by_month: dict[tuple[int, int], dict] = {}
    for r in rows:
        key = (r.date.year, r.date.month)
        bucket = by_month.setdefault(key, {"eom_total": 0.0, "non_eom_total": 0.0})
        if _is_eom(r.date):
            bucket["eom_total"] += r.amount
        else:
            bucket["non_eom_total"] += r.amount
    months_payload = [
        {
            "month": f"{y:04d}-{m:02d}",
            "eom_total": round(b["eom_total"], 2),
            "non_eom_total": round(b["non_eom_total"], 2),
            "eom_share": round(
                b["eom_total"] / (b["eom_total"] + b["non_eom_total"])
                if (b["eom_total"] + b["non_eom_total"]) > 0 else 0.0,
                4,
            ),
        }
        for (y, m), b in sorted(by_month.items())
    ]

    evidence = {
        "window_days": EOM_WINDOW_DAYS,
        "eom_total": round(eom_total, 2),
        "non_eom_total": round(non_eom_total, 2),
        "eom_days": eom_days,
        "non_eom_days": non_eom_days,
        "eom_daily_rate": round(eom_rate, 2),
        "non_eom_daily_rate": round(non_eom_rate, 2),
        "ratio_eom_to_baseline": round(ratio, 4),
        "trigger": EOM_RATIO_TRIGGER,
        "monthly_breakdown": months_payload,
    }
    return AnomalyResult(
        name="end_of_month_spike",
        flagged=ratio >= EOM_RATIO_TRIGGER,
        value=ratio,
        evidence=evidence,
    )


# ---------------------------------------------------------------------------
# Suspected intercompany or related party
# ---------------------------------------------------------------------------

def detect_intercompany(
    classified: Iterable[ClassifiedRow], total_inflow: float
) -> AnomalyResult:
    related = [c.row for c in classified if c.bucket == BUCKET_INTERCOMPANY]
    related_value = sum(r.amount for r in related)
    share = (related_value / total_inflow) if total_inflow > 0 else 0.0

    by_party = Counter()
    for r in related:
        by_party[r.counterparty_raw] += r.amount
    counterparties_payload = [
        {"counterparty_raw": cp, "total": round(v, 2), "row_count": sum(
            1 for r in related if r.counterparty_raw == cp
        )}
        for cp, v in by_party.most_common()
    ]
    sample = sorted(related, key=lambda r: r.amount, reverse=True)[:10]

    evidence = {
        "value_total": round(related_value, 2),
        "value_share": round(share, 4),
        "counterparties": counterparties_payload,
        "sample_top_10_by_amount": [_row_dict(r) for r in sample],
    }
    return AnomalyResult(
        name="suspected_intercompany_or_related_party",
        flagged=related_value > 0,
        value=share,
        evidence=evidence,
        rows=tuple(related),
    )


# ---------------------------------------------------------------------------
# Customer concentration: top single payer over COMMERCIAL inflow only.
# Concentration risk is reliance on a real customer, so the denominator is
# the commercial bucket; intercompany and unclassified noise are excluded.
# ---------------------------------------------------------------------------

def detect_customer_concentration(
    classified: Iterable[ClassifiedRow], commercial_total: float
) -> AnomalyResult:
    commercial_rows = [c.row for c in classified if c.bucket == BUCKET_COMMERCIAL]
    by_party: dict[str, float] = defaultdict(float)
    for r in commercial_rows:
        by_party[r.counterparty_raw] += r.amount
    if not by_party or commercial_total <= 0:
        return AnomalyResult(
            name="top_payer_concentration",
            flagged=False,
            value=0.0,
            evidence={"reason": "no commercial inflow"},
        )
    top_party, top_value = max(by_party.items(), key=lambda kv: kv[1])
    share = top_value / commercial_total

    top5 = sorted(by_party.items(), key=lambda kv: kv[1], reverse=True)[:5]
    evidence = {
        "denominator": "commercial_inflow",
        "commercial_total": round(commercial_total, 2),
        "top_payer": top_party,
        "top_payer_total": round(top_value, 2),
        "top_payer_share_of_commercial": round(share, 4),
        "top_5_commercial": [
            {"counterparty_raw": cp, "total": round(v, 2),
             "share_of_commercial": round(v / commercial_total, 4)}
            for cp, v in top5
        ],
    }
    return AnomalyResult(
        name="top_payer_concentration",
        flagged=share >= 0,  # not a binary flag; severity carries the signal
        value=share,
        evidence=evidence,
    )

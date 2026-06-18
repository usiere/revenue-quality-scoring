"""Anomaly detector tests on small synthetic row sets."""

from datetime import date

from app.anomalies import (
    detect_customer_concentration,
    detect_end_of_month_spike,
    detect_identical_amount_repeats,
    detect_intercompany,
    detect_round_number_bias,
)
from app.classify import classify_inflow
from app.normalisation import borrower_tokens
from app.parsing import InflowRow


def _row(i: int, amt: float, d: str = "2025-09-15", cp: str = "Customer X LLC") -> InflowRow:
    return InflowRow(
        raw_index=i,
        date=date.fromisoformat(d),
        description="",
        amount=amt,
        counterparty_raw=cp,
    )


def test_round_number_detector_flags_when_share_above_trigger():
    rows = [
        _row(1, 50000.0, cp="A LLC"),
        _row(2, 100000.0, cp="B LLC"),
        _row(3, 47350.5, cp="C LLC"),  # not on 1k multiple
    ]
    total = sum(r.amount for r in rows)
    res = detect_round_number_bias(rows, total)
    assert res.flagged
    assert res.evidence["rows_on_1k_multiple"] == 2
    assert res.value > 0.7


def test_round_number_detector_does_not_flag_clean_set():
    rows = [
        _row(1, 12345.50, cp="A LLC"),
        _row(2, 67891.25, cp="B LLC"),
        _row(3, 23456.99, cp="C LLC"),
    ]
    total = sum(r.amount for r in rows)
    res = detect_round_number_bias(rows, total)
    assert not res.flagged
    assert res.value == 0.0


def test_identical_repeats_groups_by_amount():
    rows = [_row(i, 50000.0, cp=f"P{i} LLC") for i in range(1, 5)] + [_row(5, 30000.0)]
    total = sum(r.amount for r in rows)
    res = detect_identical_amount_repeats(rows, total)
    assert res.flagged
    assert res.evidence["distinct_repeating_amounts"] == 1
    group = res.evidence["groups"][0]
    assert group["amount"] == 50000.0
    assert group["count"] == 4


def test_identical_repeats_ignores_under_min_count():
    rows = [_row(i, 1000.0) for i in range(1, 3)]  # only 2 repeats
    total = sum(r.amount for r in rows)
    res = detect_identical_amount_repeats(rows, total)
    assert not res.flagged
    assert res.evidence["distinct_repeating_amounts"] == 0


def test_end_of_month_spike_fires_when_value_concentrates_in_last_three_days():
    # 21-day span. Non-EOM days carry small amounts; EOM days (Sep 28, 29, 30)
    # carry the bulk. Ratio is huge.
    rows = [
        _row(1, 1000.0, "2025-09-10", cp="A LLC"),
        _row(2, 1000.0, "2025-09-15", cp="A LLC"),
        _row(3, 1000.0, "2025-09-20", cp="A LLC"),
        _row(4, 100000.0, "2025-09-28", cp="A LLC"),
        _row(5, 100000.0, "2025-09-29", cp="A LLC"),
        _row(6, 100000.0, "2025-09-30", cp="A LLC"),
    ]
    res = detect_end_of_month_spike(rows)
    assert res.flagged
    assert res.value > 2.0


def test_end_of_month_does_not_fire_on_balanced_data():
    # One identical row per day for the full span. EOM rate equals non-EOM rate.
    rows = []
    for i, day in enumerate(range(1, 31), start=1):
        rows.append(_row(i, 1000.0, f"2025-09-{day:02d}", cp="A LLC"))
    res = detect_end_of_month_spike(rows)
    assert not res.flagged
    assert abs(res.value - 1.0) < 0.01


def test_intercompany_detector_surfaces_total_for_borrower_token_payers():
    rows = [
        _row(1, 50000.0, cp="Hawk Logistics LLC"),
        _row(2, 25000.0, cp="Acme Trading LLC"),
    ]
    classification = classify_inflow(rows, borrower_tokens("Hawk Tech Services LLC"))
    total = sum(r.amount for r in rows)
    res = detect_intercompany(classification.classified, total)
    assert res.flagged
    assert res.evidence["counterparties"][0]["counterparty_raw"] == "Hawk Logistics LLC"
    assert res.value > 0.6


def test_concentration_top_payer_share_is_against_commercial_only():
    # Intercompany money is excluded from the concentration denominator
    # because concentration is reliance on a real customer. The big payer
    # below is intercompany, so it must not show up as the top commercial
    # payer; the commercial set has Big Customer LLC at 70% of commercial.
    # Each commercial payer has at least one non-round amount so the
    # classifier's "varied, non-round" gate accepts them as commercial.
    rows = [
        _row(1, 1_000_000.0, cp="Hawk Logistics LLC"),   # intercompany, excluded
        _row(2, 700_001.0, cp="Big Customer LLC"),        # commercial (non-round)
        _row(3, 100_001.0, cp="Small A LLC"),             # commercial (non-round)
        _row(4, 100_001.0, cp="Small B LLC"),             # commercial (non-round)
        _row(5, 100_001.0, cp="Small C LLC"),             # commercial (non-round)
    ]
    classification = classify_inflow(rows, borrower_tokens("Hawk Tech Services LLC"))
    commercial_total = sum(
        c.row.amount for c in classification.classified
        if c.bucket == "commercial_likely"
    )
    res = detect_customer_concentration(classification.classified, commercial_total)
    assert res.evidence["top_payer"] == "Big Customer LLC"
    assert res.evidence["denominator"] == "commercial_inflow"
    assert abs(res.value - 0.7) < 0.01

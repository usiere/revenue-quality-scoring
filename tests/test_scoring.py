"""Scorer tests on small synthetic datasets."""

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
from app.scoring import recommend, score_revenue_quality


def _row(i: int, amt: float, d: str, cp: str) -> InflowRow:
    return InflowRow(
        raw_index=i, date=date.fromisoformat(d), description="",
        amount=amt, counterparty_raw=cp,
    )


def _run(rows: list[InflowRow], borrower_name: str = "Hawk Tech Services LLC"):
    classification = classify_inflow(rows, borrower_tokens(borrower_name))
    total = sum(r.amount for r in rows)
    commercial_total = classification.breakdown["buckets"]["commercial_likely"]["total"]
    anomalies = [
        detect_round_number_bias(rows, total),
        detect_identical_amount_repeats(rows, total),
        detect_end_of_month_spike(rows),
        detect_intercompany(classification.classified, total),
        detect_customer_concentration(classification.classified, commercial_total),
    ]
    result = score_revenue_quality(anomalies, classification.breakdown, total)
    related_share = next(
        a.value for a in anomalies
        if a.name == "suspected_intercompany_or_related_party"
    )
    rec = recommend(result.score, related_share, classification.breakdown)
    return result, rec, classification


def test_clean_commercial_dataset_scores_high():
    rows = [
        _row(1, 15234.50, "2025-09-02", "Alpha Trading LLC"),
        _row(2, 28109.10, "2025-09-05", "Beta Co"),
        _row(3, 41872.75, "2025-09-08", "Gamma LLC"),
        _row(4, 19450.20, "2025-09-11", "Delta Trading"),
        _row(5, 33218.30, "2025-09-14", "Epsilon LLC"),
        _row(6, 22107.65, "2025-09-17", "Zeta LLC"),
        _row(7, 17859.40, "2025-09-20", "Eta LLC"),
        _row(8, 45390.85, "2025-09-23", "Theta LLC"),
        _row(9, 26183.95, "2025-09-26", "Iota LLC"),
        _row(10, 31044.05, "2025-09-27", "Kappa LLC"),
    ]
    result, rec, _ = _run(rows)
    assert result.score >= 80, f"clean set should score high, got {result.score}"
    assert rec.decision == "trust_reported_revenue"


def test_heavy_round_eom_and_related_party_set_scores_low():
    # Heavy round amounts on EOM, a quarter of inflow from a borrower-token payer.
    rows = [
        _row(1, 100000.0, "2025-09-28", "Cust A Trading LLC"),
        _row(2, 200000.0, "2025-09-29", "Cust B Co"),
        _row(3, 150000.0, "2025-09-30", "Cust C LLC"),
        _row(4, 250000.0, "2025-09-30", "Hawk Logistics LLC"),  # related
        _row(5, 2348.0, "2025-09-10", "Cust D Trading"),
        _row(6, 1934.0, "2025-09-11", "Cust E LLC"),
    ]
    result, rec, _ = _run(rows)
    assert result.score < 40, f"heavily contaminated set should score low, got {result.score}"
    assert rec.decision == "decline"


def test_scoring_dedup_repeats_take_precedence_over_round():
    # All 4 rows are identical 100k payments: they should be penalised under
    # repeats (15) but not also under round-number (which would otherwise add
    # another 20 to the deduction).
    rows = [
        _row(1, 100000.0, "2025-09-02", "Cust A LLC"),
        _row(2, 100000.0, "2025-09-05", "Cust B LLC"),
        _row(3, 100000.0, "2025-09-08", "Cust C LLC"),
        _row(4, 100000.0, "2025-09-11", "Cust D LLC"),
        _row(5, 12345.50, "2025-09-15", "Cust E LLC"),
    ]
    result, _, _ = _run(rows)
    by_signal = {d.signal: d for d in result.deductions}
    # The repeat severity is at saturation, round share for scoring is 0
    # (all round rows were attributed to repeats).
    assert by_signal["identical_repeat_share"].deduction > 0
    assert by_signal["round_number_share"].deduction == 0
    assert result.adjusted_round_share == 0


def test_hard_flag_related_party_caps_at_verify_even_with_decent_score():
    # Score might land above 40 if related-party share is just under 50%
    # depending on other signals, but the hard flag should pin to verify.
    rows = [
        _row(1, 50000.0, "2025-09-02", "Hawk Logistics LLC"),
        _row(2, 40123.0, "2025-09-05", "Hawk Logistics LLC"),
        _row(3, 30450.50, "2025-09-08", "Acme Trading LLC"),
        _row(4, 25178.0, "2025-09-11", "Beta Co"),
        _row(5, 32412.0, "2025-09-14", "Gamma LLC"),
    ]
    result, rec, _ = _run(rows)
    # Related-party share is ~50%, which trips the hard flag (40%).
    assert rec.decision in ("verify_with_vat_returns", "decline")
    assert rec.decision != "trust_reported_revenue"


def test_score_is_clamped_to_zero_when_deductions_exceed_100():
    # Saturate every signal independently. Total inflow ~ SAR 1.19M.
    #
    # The commercial bucket holds a single payer (Big Customer LLC) whose
    # share of commercial is 100%, so concentration saturates regardless of
    # the bucket's absolute size. Related = ~20% of total, personal = ~34%,
    # commercial = ~46%. The 100k repeat group is fed by 5 Big Customer rows
    # and 1 Owner Smith row (6 x 100k = 600k = 50.4% of total -> repeats
    # saturate). The remaining round rows (Hawk 240k, Owner 50k, Owner 250k)
    # sum to 540k = 45.4% of total -> round-after-dedup saturates. Big
    # Customer's single 50,001 non-round payment lets the commercial gate
    # pass. All Hawk and Big Customer rows are on EOM days, Owner rows are
    # on non-EOM, producing an EOM ratio of ~15.
    rows = [
        _row(1, 100000.0, "2025-09-28", "Big Customer LLC"),
        _row(2, 100000.0, "2025-09-28", "Big Customer LLC"),
        _row(3, 100000.0, "2025-09-29", "Big Customer LLC"),
        _row(4, 100000.0, "2025-09-29", "Big Customer LLC"),
        _row(5, 100000.0, "2025-09-30", "Big Customer LLC"),
        _row(6, 50001.0, "2025-09-30", "Big Customer LLC"),
        _row(7, 240000.0, "2025-09-30", "Hawk Co"),
        _row(8, 50000.0, "2025-09-05", "Owner Smith PERSONAL"),
        _row(9, 100000.0, "2025-09-10", "Owner Smith PERSONAL"),
        _row(10, 250000.0, "2025-09-15", "Owner Smith PERSONAL"),
    ]
    result, _, classification = _run(rows)
    pct = classification.breakdown["buckets"]
    # Sanity-check the fixture itself before asserting the score.
    assert pct["commercial_likely"]["percentage"] > 45
    assert pct["intercompany_or_related_party_likely"]["percentage"] > 20
    assert pct["personal_to_business_likely"]["percentage"] > 30
    assert result.score == 0, (
        f"expected clamp to 0, got {result.score}, "
        f"deductions={result.deductions}"
    )

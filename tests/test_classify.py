"""Classifier tests."""

from datetime import date

from app.classify import (
    BUCKET_COMMERCIAL,
    BUCKET_INTERCOMPANY,
    BUCKET_PERSONAL,
    BUCKET_UNCLASSIFIED,
    classify_inflow,
)
from app.normalisation import borrower_tokens
from app.parsing import InflowRow


def _row(i: int, cp: str, amt: float, d: str = "2025-09-15") -> InflowRow:
    return InflowRow(
        raw_index=i,
        date=date.fromisoformat(d),
        description="",
        amount=amt,
        counterparty_raw=cp,
    )


def test_borrower_token_counterparty_flags_intercompany():
    rows = [
        _row(1, "Hawk Logistics LLC", 50000.0),
        _row(2, "Acme Trading LLC", 45123.0),
    ]
    res = classify_inflow(rows, borrower_tokens("Hawk Tech Services LLC"))
    bucket_by_party = {c.row.counterparty_raw: c.bucket for c in res.classified}
    assert bucket_by_party["Hawk Logistics LLC"] == BUCKET_INTERCOMPANY
    assert bucket_by_party["Acme Trading LLC"] == BUCKET_COMMERCIAL


def test_three_owner_spellings_resolve_to_one_personal_entity():
    rows = [
        _row(1, "A AL HARBI PERSONAL", 10000.0),
        _row(2, "Abdullah AlHarbi", 12000.0),
        _row(3, "ABDULLAH AL HARBI", 15000.0),
    ]
    res = classify_inflow(rows, borrower_tokens("Hawk Tech Services LLC"))
    person_ids = {c.person_id for c in res.classified if c.bucket == BUCKET_PERSONAL}
    # All three personal rows must share one canonical id.
    assert len(person_ids) == 1, f"expected one canonical person, got {person_ids}"
    assert all(c.bucket == BUCKET_PERSONAL for c in res.classified)


def test_round_only_no_business_identity_is_unclassified():
    rows = [
        _row(1, "MOHAMMED", 50000.0),
        _row(2, "MOHAMMED", 50000.0),
    ]
    res = classify_inflow(rows, borrower_tokens("Hawk Tech Services LLC"))
    assert all(c.bucket == BUCKET_UNCLASSIFIED for c in res.classified)


def test_business_with_only_round_amounts_demotes_to_unclassified():
    # Brief says: do not inflate commercial_likely. Business identity but all-round
    # amounts is suspect and should land in unclassified.
    rows = [
        _row(1, "Acme Co", 50000.0),
        _row(2, "Acme Co", 30000.0),
    ]
    res = classify_inflow(rows, borrower_tokens("Hawk Tech Services LLC"))
    assert all(c.bucket == BUCKET_UNCLASSIFIED for c in res.classified)


def test_breakdown_percentages_sum_to_100():
    rows = [
        _row(1, "Acme Trading LLC", 40000.0),
        _row(2, "Acme Trading LLC", 12345.0),
        _row(3, "Hawk Logistics LLC", 50000.0),
        _row(4, "A AL HARBI PERSONAL", 8000.0),
    ]
    res = classify_inflow(rows, borrower_tokens("Hawk Tech Services LLC"))
    pct_sum = sum(b["percentage"] for b in res.breakdown["buckets"].values())
    assert abs(pct_sum - 100.0) < 0.01

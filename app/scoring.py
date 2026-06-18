"""
Revenue-quality scoring and recommendation.

The scorer takes the anomaly results and the classification breakdown and
computes:

  - an integer score in [0, 100], starting at 100 and deducting per signal,
  - a transparent breakdown showing which signal cost how many points,
  - a recommendation band (trust / verify / decline) with a short justification.

Round-vs-repeat de-duplication (important)
------------------------------------------
Identical-repeats and round-number-bias frequently overlap: an identical
repeat at SAR 50,000 also hits the round-1k pattern. If we summed the
penalties naively, the same money would be counted twice. To keep the
scoring honest while keeping both signals visible to reviewers, the scorer
attributes each row to at most one of the two penalties, with REPEAT
taking precedence (an identical repeat is the stronger manipulation
signal). The detectors still report both anomalies in full; only the
scoring inputs are de-duplicated. This is documented in the README too.

Severity model
--------------
Each signal has a trigger and saturation constant in config.py. Severity
is linear between them, capped at the saturation point and floored at the
trigger. Deduction is severity * weight. No sigmoids; nothing magical.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from app.anomalies import AnomalyResult
from app.classify import (
    BUCKET_COMMERCIAL,
    BUCKET_PERSONAL,
)
from app.config import (
    EOM_RATIO_SATURATION,
    EOM_RATIO_TRIGGER,
    HARD_FLAG_COMMERCIAL_SHARE_MIN,
    HARD_FLAG_RELATED_PARTY_SHARE,
    IDENTICAL_REPEAT_SATURATION,
    IDENTICAL_REPEAT_VALUE_TRIGGER,
    PERSONAL_TO_BUSINESS_SATURATION,
    RELATED_PARTY_SATURATION,
    ROUND_NUMBER_SATURATION,
    ROUND_NUMBER_SHARE_TRIGGER,
    SCORE_TRUST_MIN,
    SCORE_VERIFY_MIN,
    TOP_PAYER_SATURATION,
    TOP_PAYER_SHARE_TRIGGER,
    W_CONCENTRATION,
    W_EOM,
    W_PERSONAL_TO_BUSINESS,
    W_RELATED_PARTY,
    W_REPEAT,
    W_ROUND_NUMBER,
)
from app.parsing import InflowRow


@dataclass(frozen=True)
class Deduction:
    signal: str
    observed: float
    severity: float
    weight: int
    deduction: float


@dataclass(frozen=True)
class ScoreResult:
    score: int
    deductions: list[Deduction]
    # Adjusted values fed into the scorer after round-vs-repeat de-dup.
    # Kept around so the reviewer can see exactly what the scorer saw.
    adjusted_round_share: float
    adjusted_repeat_share: float


def _severity(observed: float, trigger: float, saturation: float) -> float:
    """Linear severity in [0, 1].

    Zero at and below trigger, one at and above saturation, linear between.
    """
    if saturation <= trigger:
        return 0.0
    if observed <= trigger:
        return 0.0
    if observed >= saturation:
        return 1.0
    return (observed - trigger) / (saturation - trigger)


def _severity_no_trigger(observed: float, saturation: float) -> float:
    """Linear severity for signals where any non-zero share already matters."""
    if saturation <= 0:
        return 0.0
    return max(0.0, min(1.0, observed / saturation))


def _share_excluding(
    rows: tuple[InflowRow, ...],
    exclude: set[int],
    total_inflow: float,
) -> float:
    if total_inflow <= 0:
        return 0.0
    value = sum(r.amount for r in rows if r.raw_index not in exclude)
    return value / total_inflow


def _personal_share(breakdown: dict) -> float:
    return breakdown["buckets"][BUCKET_PERSONAL]["percentage"] / 100.0


def score_revenue_quality(
    anomalies: Iterable[AnomalyResult],
    breakdown: dict,
    total_inflow: float,
) -> ScoreResult:
    by_name = {a.name: a for a in anomalies}

    # 1. Round-vs-repeat de-duplication on the scoring side only.
    repeat = by_name["identical_amount_repeats"]
    rnum = by_name["round_number_bias"]
    repeat_row_ids = {r.raw_index for r in repeat.rows}
    repeat_share_scoring = repeat.value  # unchanged: repeats take precedence
    round_share_scoring = _share_excluding(rnum.rows, repeat_row_ids, total_inflow)

    # 2. Other signal severities from raw values.
    related = by_name["suspected_intercompany_or_related_party"]
    eom = by_name["end_of_month_spike"]
    conc = by_name["top_payer_concentration"]
    personal_share = _personal_share(breakdown)

    deductions: list[Deduction] = []

    def add(signal: str, observed: float, severity: float, weight: int):
        d = severity * weight
        deductions.append(
            Deduction(
                signal=signal,
                observed=round(observed, 4),
                severity=round(severity, 4),
                weight=weight,
                deduction=round(d, 2),
            )
        )

    add(
        "related_party_share",
        related.value,
        _severity_no_trigger(related.value, RELATED_PARTY_SATURATION),
        W_RELATED_PARTY,
    )
    add(
        "round_number_share",
        round_share_scoring,
        _severity(round_share_scoring, ROUND_NUMBER_SHARE_TRIGGER, ROUND_NUMBER_SATURATION),
        W_ROUND_NUMBER,
    )
    add(
        "end_of_month_ratio",
        eom.value,
        _severity(eom.value, EOM_RATIO_TRIGGER, EOM_RATIO_SATURATION),
        W_EOM,
    )
    add(
        "identical_repeat_share",
        repeat_share_scoring,
        _severity(repeat_share_scoring, IDENTICAL_REPEAT_VALUE_TRIGGER, IDENTICAL_REPEAT_SATURATION),
        W_REPEAT,
    )
    add(
        "personal_to_business_share",
        personal_share,
        _severity_no_trigger(personal_share, PERSONAL_TO_BUSINESS_SATURATION),
        W_PERSONAL_TO_BUSINESS,
    )
    add(
        "top_payer_share",
        conc.value,
        _severity(conc.value, TOP_PAYER_SHARE_TRIGGER, TOP_PAYER_SATURATION),
        W_CONCENTRATION,
    )

    raw_score = 100.0 - sum(d.deduction for d in deductions)
    score = max(0, min(100, round(raw_score)))

    return ScoreResult(
        score=int(score),
        deductions=deductions,
        adjusted_round_share=round(round_share_scoring, 4),
        adjusted_repeat_share=round(repeat_share_scoring, 4),
    )


@dataclass(frozen=True)
class Recommendation:
    decision: str  # one of trust_reported_revenue / verify_with_vat_returns / decline
    justification: str


def _bucket_share(breakdown: dict, bucket: str) -> float:
    pct = breakdown["buckets"][bucket]["percentage"]
    return pct / 100.0


def recommend(
    score: int,
    related_party_share: float,
    breakdown: dict,
) -> Recommendation:
    """Map score and hard flags to a decision.

    Bands:
      - >= 75 and no hard flag         -> trust_reported_revenue
      - 40..74 OR hard flag active     -> verify_with_vat_returns
      - <  40                          -> decline

    Hard flags exist because the score alone can be misleading at the edges.
    If related-party share is large or the commercial bucket is thin, the
    revenue is structurally unsafe to underwrite no matter how the other
    signals net out, so we cap the outcome at "verify" rather than "trust".
    A score still below the verify floor remains a decline.
    """
    commercial_share = _bucket_share(breakdown, BUCKET_COMMERCIAL)
    hard_flag = (
        related_party_share >= HARD_FLAG_RELATED_PARTY_SHARE
        or commercial_share < HARD_FLAG_COMMERCIAL_SHARE_MIN
    )

    if score < SCORE_VERIFY_MIN:
        return Recommendation(
            decision="decline",
            justification=(
                f"Revenue-quality score {score} is below the decline threshold "
                f"({SCORE_VERIFY_MIN}); manipulation signals dominate the inflow picture."
            ),
        )
    if hard_flag or score < SCORE_TRUST_MIN:
        if hard_flag and related_party_share >= HARD_FLAG_RELATED_PARTY_SHARE:
            reason = (
                f"Related-party share {related_party_share:.1%} is above the hard-flag "
                f"threshold ({HARD_FLAG_RELATED_PARTY_SHARE:.0%}); reported revenue must "
                f"be reconciled to independent VAT filings before underwriting."
            )
        elif hard_flag:
            reason = (
                f"Commercial-likely share {commercial_share:.1%} is below the floor "
                f"({HARD_FLAG_COMMERCIAL_SHARE_MIN:.0%}); too little of the inflow can be "
                f"placed as genuine commercial revenue without external corroboration."
            )
        else:
            reason = (
                f"Score {score} sits in the verify band ({SCORE_VERIFY_MIN}..{SCORE_TRUST_MIN - 1}): "
                f"real commercial flow is present but contamination signals require VAT-return cross-check."
            )
        return Recommendation(decision="verify_with_vat_returns", justification=reason)
    return Recommendation(
        decision="trust_reported_revenue",
        justification=(
            f"Score {score} is at or above the trust threshold ({SCORE_TRUST_MIN}) and no hard flag "
            f"applies; revenue pattern looks like genuine commercial flow."
        ),
    )

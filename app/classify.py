"""
Inflow classification into four buckets.

Decision order per counterparty (highest precedence first):
  1. Shares a significant borrower token  -> intercompany / related-party
  2. Has a business-entity suffix or vendor marker -> commercial (if amounts
     are non-round) or unclassified (if amounts are all round)
  3. Is confidently a person (explicit PERSONAL marker, or part of a
     multi-spelling cluster of size >= 2) -> personal
  4. Anything else -> unclassified

Why business-identity precedes personal
---------------------------------------
A counterparty like "STC IT SUPPLIER" or "RIYADH BANK IT VENDOR PMT" or
"AL FANAR ENTERPRISES" contains tokens that could superficially look like
a name (multiple alphabetic words, no obvious marker), but the presence of
"SUPPLIER", "BANK", "ENTERPRISES" is a clearer signal of corporate identity
than 2-token-name shape. Routing through business first prevents the person
heuristic from sweeping real corporate customers into personal-to-business.

Why "personal" requires marker OR cluster >= 2
----------------------------------------------
The brief frames personal detection around "spelling variants of the same
human" plus explicit markers. A lone counterparty like "OMEGA NET" that has
no marker and no other spellings has no evidence of being a person; it
lands in unclassified rather than personal.

One bucket per counterparty (not per row): once we decide that "Hawk
Logistics LLC" is related-party, every row from that counterparty inherits
that bucket. Evidence stays coherent.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import Iterable

from app.config import ROUND_NUMBER_MODULUS
from app.normalisation import (
    PersonResolver,
    has_business_suffix,
    has_personal_marker,
    has_vendor_keyword,
    looks_like_person,
    shares_borrower_token,
)
from app.parsing import InflowRow

BUCKET_COMMERCIAL = "commercial_likely"
BUCKET_INTERCOMPANY = "intercompany_or_related_party_likely"
BUCKET_PERSONAL = "personal_to_business_likely"
BUCKET_UNCLASSIFIED = "unclassified"

ALL_BUCKETS = (
    BUCKET_COMMERCIAL,
    BUCKET_INTERCOMPANY,
    BUCKET_PERSONAL,
    BUCKET_UNCLASSIFIED,
)


@dataclass(frozen=True)
class ClassifiedRow:
    row: InflowRow
    bucket: str
    person_id: str | None = None


@dataclass(frozen=True)
class ClassificationResult:
    classified: list[ClassifiedRow]
    breakdown: dict
    resolver: PersonResolver


def _amounts_look_commercial(amounts: list[float]) -> bool:
    """At least one non-round amount in the counterparty's history.

    Real commercial flow carries VAT and fees. An entity that only ever pays
    clean 1k multiples is treated as suspect and demoted to unclassified
    rather than inflating the commercial bucket.
    """
    return any(a % ROUND_NUMBER_MODULUS != 0 for a in amounts)


def _build_confident_personal(
    person_candidates: list[str],
    resolver: PersonResolver,
) -> set[str]:
    """Subset of person-eligible counterparties we are willing to bucket as personal.

    Two ways in:
      - Explicit personal marker on the counterparty text.
      - Belongs to a cluster of size >= 2 (multiple spellings collapse), which
        is what the brief actually describes as the personal signal.

    A lone candidate with no marker is left out (it falls to unclassified).
    """
    component_sizes: Counter = Counter()
    for cp in person_candidates:
        canonical = resolver.canonical(cp) or cp
        component_sizes[canonical] += 1

    confident: set[str] = set()
    for cp in person_candidates:
        canonical = resolver.canonical(cp) or cp
        if has_personal_marker(cp) or component_sizes[canonical] >= 2:
            confident.add(cp)
    return confident


def _decide_bucket(
    counterparty: str,
    amounts: list[float],
    borrower_tokens_set: set[str],
    confident_personal: set[str],
) -> str:
    # 1. Borrower-token overlap dominates: highest-confidence signal.
    if shares_borrower_token(counterparty, borrower_tokens_set):
        return BUCKET_INTERCOMPANY
    # 2. Business identity takes precedence over person matching.
    if has_business_suffix(counterparty) or has_vendor_keyword(counterparty):
        if _amounts_look_commercial(amounts):
            return BUCKET_COMMERCIAL
        return BUCKET_UNCLASSIFIED
    # 3. Confidently personal (explicit marker or multi-spelling cluster).
    if counterparty in confident_personal:
        return BUCKET_PERSONAL
    # 4. Anything else (round-only payers with no identity, lone unmarked names).
    return BUCKET_UNCLASSIFIED


def classify_inflow(
    rows: Iterable[InflowRow],
    borrower_tokens_set: set[str],
) -> ClassificationResult:
    rows = list(rows)

    by_party: dict[str, list[float]] = defaultdict(list)
    for r in rows:
        by_party[r.counterparty_raw].append(r.amount)

    # Resolver is built over candidates that have no business identity AND
    # look name-shaped (so it does not waste union-find work on companies).
    person_candidates = [
        cp for cp in by_party
        if not has_business_suffix(cp)
        and not has_vendor_keyword(cp)
        and (has_personal_marker(cp) or looks_like_person(cp))
    ]
    resolver = PersonResolver(person_candidates)
    confident_personal = _build_confident_personal(person_candidates, resolver)

    bucket_per_party = {
        cp: _decide_bucket(cp, amts, borrower_tokens_set, confident_personal)
        for cp, amts in by_party.items()
    }

    classified: list[ClassifiedRow] = []
    for r in rows:
        bucket = bucket_per_party[r.counterparty_raw]
        pid = resolver.canonical(r.counterparty_raw) if bucket == BUCKET_PERSONAL else None
        classified.append(ClassifiedRow(row=r, bucket=bucket, person_id=pid))

    total = sum(r.amount for r in rows) or 0.0
    breakdown: dict = {"total_inflow": round(total, 2), "buckets": {}}
    for b in ALL_BUCKETS:
        bucket_total = sum(c.row.amount for c in classified if c.bucket == b)
        share = (bucket_total / total) if total > 0 else 0.0
        breakdown["buckets"][b] = {
            "total": round(bucket_total, 2),
            "percentage": round(share * 100, 2),
        }

    return ClassificationResult(
        classified=classified,
        breakdown=breakdown,
        resolver=resolver,
    )

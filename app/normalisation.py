"""
Token and person-name normalisation.

All functions in this module are pure. They are used by both classification
and anomaly evidence, so they live separately to avoid circular imports.

Design note on the person resolver
----------------------------------
The brief requires three spellings of one owner ("A AL HARBI PERSONAL",
"Abdullah AlHarbi", "ABDULLAH AL HARBI") to collapse to a single entity.
A naive whole-string SequenceMatcher will not do this: "A AL HARBI" vs
"ABDULLAH AL HARBI" has a ratio around 0.55 because "A" vs "ABDULLAH" is
a large delta, so any reasonable whole-string threshold would split them.

Instead the resolver extracts a set of "surname tokens" per candidate
(initials, particles, and personal markers stripped), and merges two
candidates if their token sets share any element (exactly or via
SequenceMatcher only between individual surname tokens, which is where
transliteration drift like Mohammad / Mohammed actually shows up).
"""

from __future__ import annotations

import re
from difflib import SequenceMatcher
from typing import Iterable

from app.config import (
    ARABIC_PARTICLES,
    BORROWER_TOKEN_MIN_LENGTH,
    BORROWER_TOKEN_STOPWORDS,
    BUSINESS_SUFFIX_TOKENS,
    NON_NAME_WORDS,
    PERSON_NAME_SIMILARITY_THRESHOLD,
    PERSONAL_MARKERS,
    VENDOR_KEYWORDS,
)


def _split_camelcase(s: str) -> str:
    # Insert a space at lowercase-to-uppercase transitions so "AlHarbi" -> "Al Harbi".
    return re.sub(r"(?<=[a-z])(?=[A-Z])", " ", s)


def _tokenize(s: str) -> list[str]:
    s = _split_camelcase(s)
    s = re.sub(r"[^A-Za-z0-9]+", " ", s)
    return [t.lower() for t in s.split() if t]


def borrower_tokens(borrower_name: str) -> set[str]:
    """Significant tokens that identify the borrower itself.

    Drops entity/industry suffixes and short tokens because those would match
    thousands of unrelated counterparties (every "Tech LLC" would otherwise
    flag as intercompany).
    """
    toks = _tokenize(borrower_name)
    return {
        t for t in toks
        if len(t) >= BORROWER_TOKEN_MIN_LENGTH
        and t not in BORROWER_TOKEN_STOPWORDS
    }


def shares_borrower_token(counterparty: str, borrower_tokens_set: set[str]) -> bool:
    if not borrower_tokens_set:
        return False
    return bool(set(_tokenize(counterparty)) & borrower_tokens_set)


def has_business_suffix(counterparty: str) -> bool:
    return bool(set(_tokenize(counterparty)) & BUSINESS_SUFFIX_TOKENS)


def has_vendor_keyword(counterparty: str) -> bool:
    return bool(set(_tokenize(counterparty)) & VENDOR_KEYWORDS)


def has_personal_marker(counterparty: str) -> bool:
    return bool(set(_tokenize(counterparty)) & PERSONAL_MARKERS)


def extract_surname_tokens(counterparty: str) -> set[str]:
    """Significant surname-equivalent tokens used to merge spelling variants.

    Steps:
      1. Split camelCase so "AlHarbi" -> "Al Harbi".
      2. Tokenize on non-alphanumeric, lowercase.
      3. Drop explicit personal markers.
      4. Drop single-letter initials.
      5. Drop Arabic name particles ("al", "el", "bin", ...).
      6. Drop generic non-name words ("cash", "deposit", ...).
      7. For a still-fused "alharbi"-style token, strip the leading "al"
         when at least 4 chars remain (so "Alex" -> "Alex", not "ex").
    """
    toks = _tokenize(counterparty)
    toks = [t for t in toks if t not in PERSONAL_MARKERS]
    toks = [t for t in toks if len(t) > 1]
    toks = [t for t in toks if t not in ARABIC_PARTICLES]
    toks = [t for t in toks if t not in NON_NAME_WORDS]
    cleaned = []
    for t in toks:
        if t.startswith("al") and len(t[2:]) >= 4:
            cleaned.append(t[2:])
        else:
            cleaned.append(t)
    return set(cleaned)


def looks_like_person(counterparty: str) -> bool:
    """Gate before invoking the resolver.

    Order matters:
      1. Explicit personal marker -> person.
      2. Business suffix or vendor keyword -> not a person.
      3. >= 2 surname tokens left after particle/non-name stripping -> person.
      4. Otherwise the caller should treat as unclassified.
    """
    if has_personal_marker(counterparty):
        return True
    if has_business_suffix(counterparty):
        return False
    if has_vendor_keyword(counterparty):
        return False
    return len(extract_surname_tokens(counterparty)) >= 2


class PersonResolver:
    """Collapses spelling variants of the same human into one canonical id.

    The canonical id is the candidate within a component that has the most
    surname tokens (tie-broken by length, then alphabetical). That picks the
    most informative spelling for evidence output.
    """

    def __init__(
        self,
        candidates: Iterable[str],
        similarity_threshold: float = PERSON_NAME_SIMILARITY_THRESHOLD,
    ) -> None:
        self._similarity = similarity_threshold
        self._canonical: dict[str, str] = {}
        unique = sorted({c for c in candidates if c})
        if not unique:
            return

        surnames = {c: extract_surname_tokens(c) for c in unique}
        parent = {c: c for c in unique}

        def find(x: str) -> str:
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        def union(a: str, b: str) -> None:
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[ra] = rb

        for i, a in enumerate(unique):
            for b in unique[i + 1:]:
                if surnames[a] and surnames[b] and (
                    surnames[a] & surnames[b]
                    or self._fuzzy_share(surnames[a], surnames[b])
                ):
                    union(a, b)

        components: dict[str, list[str]] = {}
        for c in unique:
            components.setdefault(find(c), []).append(c)
        for members in components.values():
            rep = max(members, key=lambda m: (len(surnames[m]), len(m), m))
            for m in members:
                self._canonical[m] = rep

    def _fuzzy_share(self, a: set[str], b: set[str]) -> bool:
        # Secondary signal: surname tokens that match by transliteration.
        for x in a:
            for y in b:
                if x == y:
                    continue
                if SequenceMatcher(None, x, y).ratio() >= self._similarity:
                    return True
        return False

    def canonical(self, raw: str) -> str | None:
        return self._canonical.get(raw)

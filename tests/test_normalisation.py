"""Tests for tokenisation and the person resolver.

The mandated case is at the top: the three real owner spellings must collapse
into a single canonical entity. The rest of the file exercises the helpers the
classifier relies on.
"""

from app.normalisation import (
    PersonResolver,
    borrower_tokens,
    extract_surname_tokens,
    has_business_suffix,
    has_personal_marker,
    looks_like_person,
    shares_borrower_token,
)


def test_owner_three_spellings_collapse_to_one_canonical_entity():
    candidates = [
        "A AL HARBI PERSONAL",
        "Abdullah AlHarbi",
        "ABDULLAH AL HARBI",
        "SARA ALOUD",  # different person, must not collapse with the Harbi family
    ]
    resolver = PersonResolver(candidates)

    a = resolver.canonical("A AL HARBI PERSONAL")
    b = resolver.canonical("Abdullah AlHarbi")
    c = resolver.canonical("ABDULLAH AL HARBI")
    d = resolver.canonical("SARA ALOUD")

    assert a is not None
    assert a == b == c, f"Harbi spellings did not collapse: {a!r} / {b!r} / {c!r}"
    assert d != a, "Unrelated person merged into Harbi component"


def test_surname_extraction_handles_initials_particles_and_camelcase():
    assert extract_surname_tokens("A AL HARBI PERSONAL") == {"harbi"}
    assert extract_surname_tokens("Abdullah AlHarbi") == {"abdullah", "harbi"}
    assert extract_surname_tokens("ABDULLAH AL HARBI") == {"abdullah", "harbi"}


def test_surname_extraction_does_not_mangle_short_al_prefix_names():
    # Real names like Alex/Alan must not be sliced by the article-stripper.
    assert "alex" in extract_surname_tokens("Alex Smith")
    assert "alan" in extract_surname_tokens("Alan Reilly")


def test_surname_extraction_drops_generic_non_name_words():
    # Otherwise "Cash deposit" looks like a 2-token personal name.
    assert extract_surname_tokens("Cash Deposit") == set()


def test_looks_like_person_decision_order():
    assert looks_like_person("Cash deposit PERSONAL")
    assert looks_like_person("Abdullah AlHarbi")
    assert not looks_like_person("Acme Trading LLC")
    assert not looks_like_person("Invoice 12345 from Vendor Co")
    assert not looks_like_person("Cash deposit")


def test_borrower_tokens_strip_generic_suffixes_and_short_tokens():
    assert borrower_tokens("Hawk Tech Services LLC") == {"hawk"}
    assert borrower_tokens("Falcon Holding Group") == {"falcon"}
    # "Co" is a stopword AND under min length, dropped twice over.
    assert borrower_tokens("RX Co") == set()


def test_shares_borrower_token():
    btoks = borrower_tokens("Hawk Tech Services LLC")
    assert shares_borrower_token("Hawk Logistics LLC", btoks)
    assert not shares_borrower_token("Falcon Trading Co", btoks)
    # Generic shared suffix alone must not trigger a match.
    assert not shares_borrower_token("Riyadh Tech LLC", btoks)


def test_has_business_suffix_and_personal_marker_are_independent():
    assert has_business_suffix("Acme LLC")
    assert not has_business_suffix("Abdullah AlHarbi")
    assert has_personal_marker("PERSONAL TRANSFER")
    assert not has_personal_marker("Acme LLC")

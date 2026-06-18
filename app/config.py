"""
All tunable thresholds and scoring weights live here.

Every constant is declared exactly once with a short justification. Changing
behaviour should be a one-line edit in this file, not a hunt through detectors.
"""

# ---------------------------------------------------------------------------
# Borrower-token matching (used to flag intercompany / related-party inflows)
# ---------------------------------------------------------------------------

# Tokens shorter than this are too generic ("IT", "MS", "Co") to drive a
# related-party match and would explode the false-positive rate.
BORROWER_TOKEN_MIN_LENGTH = 4

# Tokens that signal "this counterparty is a registered entity, not a person".
# Three sub-groups, all merged into a single set used by both the borrower-token
# match (where they act as stopwords) and the business-identity gate.
#
#  - Legal entity forms       (LLC, LTD, GmbH, ...)
#  - Industry / sector words  (BANK, FOODS, LOGISTICS, ...)
#  - Corporate role words     (HOLDINGS, BRANCH, GROUP, ...)
#
# The set deliberately overshoots: a token that is too generic to drive an
# intercompany match is exactly the token that signals corporate identity.
# Items added during diagnosis on the real CSV are tagged inline.
BUSINESS_SUFFIX_TOKENS = {
    # Legal entity forms
    "llc", "ltd", "inc", "co", "est", "corp", "sa", "sarl", "gmbh", "ag", "plc",
    "establishment", "establishments", "enterprise", "enterprises",
    "foundation",
    "fz", "fzc", "fzco",  # free-zone entity (UAE/GCC)
    "branch",
    # Corporate role / structure
    "group", "groups", "holding", "holdings", "hld", "hldg", "grp", "partners",
    # Industry / sector tokens that strongly signal a company
    "tech", "services", "trading", "general", "contracting", "company",
    "consultancy", "consultancies", "consulting", "advisory", "solutions",
    "bank", "foods", "logistics",
    "industries", "industrial", "international",
}

BORROWER_TOKEN_STOPWORDS = BUSINESS_SUFFIX_TOKENS

# Description / role words that corroborate a B2B commercial counterparty.
# Expanded after diagnosis: the original list was invoice-side only and missed
# the supply-side markers ("SUPPLIER", "VENDOR") that appear on legitimate
# corporate payers in this dataset.
VENDOR_KEYWORDS = {
    "invoice", "inv", "payment", "po", "contract", "subscription",
    "vendor", "supplier", "suppliers",
    "distributor", "contractor",
}

# ---------------------------------------------------------------------------
# Person resolution (personal-to-business)
# ---------------------------------------------------------------------------

# Explicit personal markers. "cash" and "atm" are deliberately excluded
# because they appear on legitimate retail revenue.
PERSONAL_MARKERS = {"personal", "private", "family", "self"}

# Arabic name particles. Stripped before surname comparison so "Al Harbi" and
# "AlHarbi" both reduce to {"harbi"}.
ARABIC_PARTICLES = {"al", "el", "bin", "ibn", "bint", "abu"}

# Alphabetic words that are never the name of a person. Without this set,
# "Cash deposit" would qualify as a 2-token personal name.
NON_NAME_WORDS = {
    "cash", "deposit", "withdrawal", "transfer", "payment", "credit", "debit",
    "from", "to", "via", "ref", "reference", "salary", "atm", "pos",
}

# SequenceMatcher ratio applied between individual surname tokens only.
# Catches transliteration drift like Mohammad / Mohammed / Muhammad
# (which sit in the 0.82 to 0.92 range) without merging genuinely different
# names. Whole-string matching at this threshold would NOT collapse
# "A AL HARBI" with "ABDULLAH AL HARBI", which is why resolution is
# surname-token based, not whole-string.
PERSON_NAME_SIMILARITY_THRESHOLD = 0.85

# ---------------------------------------------------------------------------
# Round-number anomaly
# ---------------------------------------------------------------------------

# Multiples of 1k cover the 10k case as well; the report tags each row's tier.
ROUND_NUMBER_MODULUS = 1000

# Recalibrated downward from the original 0.30 / 0.60 proposal. Real bank
# statements in the SAR retail/SME space have a high natural rate of round
# inflow values (cleared invoices often round to the nearest hundred), so
# 0.30 barely fired on the target dataset and produced a token deduction.
# 0.15 / 0.45 makes a heavily round statement yield real, defensible severity.
ROUND_NUMBER_SHARE_TRIGGER = 0.15
ROUND_NUMBER_SATURATION = 0.45

# ---------------------------------------------------------------------------
# Identical-amount-repeats
# ---------------------------------------------------------------------------

# Twice is noise (one subscription). Three times across eight months is
# structural and worth flagging.
IDENTICAL_REPEAT_MIN_COUNT = 3

# Anomaly fires when this share or more of inflow value comes from repeats.
IDENTICAL_REPEAT_VALUE_TRIGGER = 0.20
IDENTICAL_REPEAT_SATURATION = 0.50

# ---------------------------------------------------------------------------
# End-of-month spike
# ---------------------------------------------------------------------------

# Per the brief: last 3 calendar days of each month.
EOM_WINDOW_DAYS = 3

# Per-day inflow rate in the EOM window divided by per-day rate in the rest of
# the month. 2x is well above a normal sales-cycle bump.
EOM_RATIO_TRIGGER = 2.0
EOM_RATIO_SATURATION = 4.0

# ---------------------------------------------------------------------------
# Related-party and customer concentration (severity inputs)
# ---------------------------------------------------------------------------

# Related-party share that fully saturates the deduction. Tightened from
# the original 0.30 to 0.20 after diagnostic review: at a 10% related-party
# share the borrower still got only a third of the maximum deduction, which
# understates the underwriting weight of intra-group money in "revenue".
# Even a tenth of claimed revenue being related-party is material, so the
# severity curve has to bite earlier.
RELATED_PARTY_SATURATION = 0.20

# Personal-to-business saturation. Same shape as related-party: any non-zero
# share matters; full saturation at 30%. Personal money dressed as commercial
# revenue is a real revenue-quality signal even though it is less unambiguous
# than intra-group transfers, so the saturation point sits higher.
PERSONAL_TO_BUSINESS_SATURATION = 0.30

# A single counterparty above this share is a credit-quality concern and
# flagged for evidence.
TOP_PAYER_SHARE_TRIGGER = 0.40
TOP_PAYER_SATURATION = 0.70

# ---------------------------------------------------------------------------
# Scoring weights (maximum points deductible per signal). Sum is 100 so a
# worst-case borrower can be pushed to a floor of zero.
# ---------------------------------------------------------------------------

# Strongest fabrication signal: money moving from the borrower to itself
# dressed as revenue. Largest single lever.
W_RELATED_PARTY = 35

# Identical repeats sit above round-number bias because they are the
# stronger manipulation signal (the de-dup precedence in scoring.py says so
# explicitly). With the original W_REPEAT=15 / W_ROUND_NUMBER=20, when
# repeats absorbed round-eligible rows the captured penalty per row of
# contamination actually fell. Swapping the weights aligns the deduction
# magnitude with the precedence rule.
W_REPEAT = 20
W_ROUND_NUMBER = 15

# Real but weaker: lumpy invoicing exists in MSP contracts.
W_EOM = 15

# Personal money dressed as revenue is a real revenue-quality signal. The
# brief's four anomalies are a stated minimum, not a ceiling; classifier
# output that places non-trivial inflow in personal-to-business is
# information the score should reflect.
W_PERSONAL_TO_BUSINESS = 10

# Concentration is the weakest signal of the six: it is more credit-quality
# than fabrication. Reduced from 15 to 5 to make room for the personal
# signal while keeping the weight sum at 100.
W_CONCENTRATION = 5

# ---------------------------------------------------------------------------
# Recommendation bands
# ---------------------------------------------------------------------------

# Above this with no hard flag -> trust_reported_revenue.
SCORE_TRUST_MIN = 75

# Above this (and below SCORE_TRUST_MIN, or hit by a hard flag)
# -> verify_with_vat_returns. Below this -> decline.
SCORE_VERIFY_MIN = 40

# Hard-flag overrides: prevent the scorer ever returning "trust" when the
# underlying picture is structurally unsafe to underwrite.
HARD_FLAG_RELATED_PARTY_SHARE = 0.40
HARD_FLAG_COMMERCIAL_SHARE_MIN = 0.30
